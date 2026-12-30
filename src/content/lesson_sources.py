"""Ingest ordered source files and bind their original locations to native lessons."""

from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from src.content.document_parser import Figure, LessonSource, ParsedDocument, Section, parse_file
from src.content.watch import Cue, Reading, Source, Unit, transcript


def _captions(path):
    if path.suffix.lower() == ".json":
        return transcript(json.loads(path.read_text("utf-8-sig")))
    rows = []
    for block in re.split(r"\n\s*\n", path.read_text("utf-8-sig").strip()):
        if "-->" not in block:
            continue
        timing, text = block.split("-->", 1)
        end, _, body = text.strip().partition("\n")

        def seconds(stamp):
            parts = stamp.replace(",", ".").split(":")
            if len(parts) not in (2, 3):
                raise ValueError("字幕时间格式错误")
            return sum(float(x) * 60**i for i, x in enumerate(reversed(parts)))

        rows.append(
            Cue(
                start=seconds(timing.strip().splitlines()[-1]),
                end=seconds(end.split()[0]),
                text=re.sub(r"<[^>]+>", "", body).strip(),
            )
        )
    if not rows:
        raise ValueError("没有有效的字幕时间段")
    return sorted(rows, key=lambda c: c.start)


def ingest_sources(store, files, title, attachments=()):
    """files are (path, display name, optional HTTPS link), in teaching order."""
    if not files or any(i <= 0 or i >= len(files) for i in attachments):
        raise ValueError("附加教材前需先添加原课")
    h = hashlib.sha256(json.dumps([title, sorted(attachments)]).encode())
    for path, name, url in files:
        if url and (urlsplit(url).scheme != "https" or not urlsplit(url).hostname):
            raise ValueError("原课地址须使用 HTTPS")
        h.update(json.dumps([name, url, store.key_for_file(path)]).encode())
    key = "doc_" + h.hexdigest()[:20]
    root = Path(store.dir_for(key))
    root.mkdir(parents=True, exist_ok=True)
    doc = ParsedDocument(document_id=key, title=title or Path(files[0][1]).stem, raw_markdown="")
    for idx, (path, name, url) in enumerate(files):
        path = Path(path)
        src = LessonSource(title=Path(name).stem, url=url)
        doc.lesson_sources.append(src)
        assets = root / str(idx)
        assets.mkdir(exist_ok=True)

        def add(label, text, start=0, pages=None, figures=None):
            for offset in range(0, max(1, len(text)), 4000):
                sid = f"r{idx + 1}_{len(src.section_ids) + 1}"
                src.section_ids.append(sid)
                src.starts.append(start)
                doc.sections.append(
                    Section(
                        section_id=sid,
                        level=2,
                        heading=label,
                        content=text[offset : offset + 4000],
                        pages=pages or [],
                        figure_ids=(figures or []) if not offset else [],
                    )
                )

        ext = path.suffix.lower()
        if ext in (".vtt", ".srt", ".json"):
            cues = _captions(path)
            track = assets / "track.json"
            track.write_text(json.dumps([c.model_dump() for c in cues], ensure_ascii=False))
            src.track = str(track)
            lines = []
            start = cues[0].start
            for cue in cues:
                if lines and cue.start - start >= 60:
                    add(f"{int(start)} 秒", "\n".join(lines), start)
                    lines, start = [], cue.start
                lines.append(" ".join(filter(None, (cue.speaker, cue.text, cue.translation))))
            add(f"{int(start)} 秒", "\n".join(lines), start)
        elif ext == ".ipynb":
            for i, cell in enumerate(json.loads(path.read_text("utf-8-sig"))["cells"], 1):
                refs = []
                for output in cell.get("outputs", []):
                    png = output.get("data", {}).get("image/png")
                    if png:
                        fid = f"img_{len(doc.figures)}"
                        dest = assets / (fid + ".png")
                        data = base64.b64decode("".join(png))
                        if not data.startswith(b"\x89PNG\r\n\x1a\n"):
                            raise ValueError("Notebook 图像格式错误")
                        dest.write_bytes(data)
                        doc.figures.append(Figure(figure_id=fid, path=str(dest), page=i, caption=f"单元 {i}"))
                        refs.append(fid)
                add(f"单元 {i} · {cell['cell_type']}", "".join(cell["source"]), figures=refs)
        elif ext in (".pdf", ".md", ".markdown", ".txt", ".py"):
            if ext == ".py":
                lines = path.read_text().splitlines()
                for i in range(0, len(lines), 48):
                    add(f"L{i + 1}–{min(i + 48, len(lines))}", "\n".join(lines[i : i + 48]))
            else:
                parsed = parse_file(str(path), title=src.title, assets_dir=str(assets))
                if ext == ".pdf":
                    pdf = assets / "reading.pdf"
                    shutil.copyfile(path, pdf)
                    src.pdf = str(pdf)
                    doc.total_pages += parsed.total_pages
                for fig in parsed.figures:
                    doc.figures.append(fig.model_copy(update={"figure_id": f"{idx}_{fig.figure_id}"}))
                for sec in parsed.sections:
                    add(sec.heading, sec.content, pages=sec.pages, figures=[f"{idx}_{f}" for f in sec.figure_ids])
        else:
            raise ValueError(f"不支持的课程素材 {ext}")
        if not src.section_ids or not any(
            s.content.strip() for s in doc.sections if s.section_id in src.section_ids
        ):
            raise ValueError(f"{name} 没有可授课的文本，请补充转写或可提取正文")
        if idx in attachments:
            doc.lesson_sources.pop()
            target = doc.lesson_sources[-1]
            if not target.track or ext not in (".ipynb", ".py", ".txt", ".md", ".markdown") or url:
                raise ValueError("转写后可附上 Notebook、代码或文字讲义，原课链接填在转写行")
            target.supplements.extend(src.section_ids)
            for sec in doc.sections[-len(src.section_ids) :]:
                sec.heading = f"{src.title} · {sec.heading}"
    store.save(key, doc)
    return key, doc


def youtube_id(url):
    p = urlsplit(url)
    if p.hostname in ("youtube.com", "www.youtube.com", "m.youtube.com"):
        code = parse_qs(p.query).get("v", [""])[0] if p.path == "/watch" else p.path.split("/")[-1]
    elif p.hostname == "youtu.be":
        code = p.path.strip("/")
    else:
        return ""
    return code if re.fullmatch(r"[\w-]{11}", code, re.ASCII) else ""


def export_sources(doc, course, folder):
    sections = {s.section_id: s for s in doc.sections}
    sources = []
    folder = Path(folder)
    for i, (src, chapter) in enumerate(zip(doc.lesson_sources, course.chapters, strict=True)):
        units = []
        track = ""
        if src.track:
            track = f"track_{i}.json"
            shutil.copyfile(src.track, folder / track)
        if src.pdf:
            shutil.copyfile(src.pdf, folder / f"reading_{i + 1}.pdf")
        used_starts = set()
        for lesson in chapter.sessions:
            reading = []
            # Put supporting code and notebook outputs ahead of duplicate caption text.
            for ref in sorted(lesson.source_sections, key=lambda r: r not in src.supplements):
                sec = sections[ref]
                reading.append(Reading(title=sec.heading, text=sec.content))
                for fid in sec.figure_ids:
                    fig = doc.figure(fid)
                    image = base64.b64encode(Path(fig.path).read_bytes()).decode()
                    reading.append(
                        Reading(title=fig.caption or sec.heading, text="", image="data:image/png;base64," + image)
                    )
            anchor = lesson.source_sections[0]
            start = src.starts[src.section_ids.index(anchor)]
            units.append(
                Unit(
                    sid=lesson.session_id,
                    reading=reading,
                    start=start,
                    follow=start not in used_starts,
                    page=(sections[anchor].pages or [1])[0],
                )
            )
            used_starts.add(start)
        video = youtube_id(src.url)
        sources.append(
            Source(
                title=src.title,
                url=src.url,
                youtube=video,
                format=("video" if video else "audio") if track else "paper",
                credit=src.title,
                track=track,
                units=units,
                pdf=bool(src.pdf),
                pdf_index=i + 1 if src.pdf else 0,
            ).model_dump()
        )
    (folder / "watch.json").write_text(json.dumps({"sources": sources}, ensure_ascii=False))
