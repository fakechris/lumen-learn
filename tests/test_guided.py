import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import app as server
from src.content import guided, watch
from src.content.pipeline import ContentPipeline
from src.content.store import CourseStore
from src.tts.engine import SilentEngine


class Tutor:
    model = "test"

    async def complete_model(self, system, user, schema, **kwargs):
        args = json.loads(user)
        if schema is guided.Sequence:
            return schema(
                lessons=[
                    dict(title=args["chapter"], goal="验证", misconception="混淆", refs=list(args["material"]))
                ]
            )
        if schema is guided.Alignment:
            return schema(mapping={ref: 1 for ref in args["material"]})
        assert schema is guided.Lesson
        choice = dict(question="哪边重？", options=["左", "右", "相等"], correct_index=2, explanation="等重")
        return schema(
            beats=[
                dict(
                    board=f"推理 {n}",
                    speech=f"看这一行，比较两个托盘的质量，先记录两个读数，再说出它们的差值。{n}",
                )
                for n in range(5)
            ],
            prediction=choice,
            transfer={**choice, "question": "两边各加一克，哪边重？"},
            task="写下差值",
        )


def inputs(tmp_path):
    vtt = tmp_path / "sample.vtt"
    vtt.write_text(
        "WEBVTT\n\n00:00:07.000 --> 00:00:09.000\n左盘 5 克。\n\n00:01:09.000 --> 00:01:15.000\n右盘 5 克。"
    )
    nb = tmp_path / "book.ipynb"
    nb.write_text(json.dumps({"cells": [{"cell_type": "code", "source": ["print(5-5)"]}]}))
    text = tmp_path / "notes.md"
    text.write_text("## 对照\n交换两个托盘。")
    return [
        (str(vtt), vtt.name, "https://youtu.be/12345678901"),
        (str(nb), nb.name, ""),
        (str(text), text.name, ""),
    ]


def test_plan_build_and_reload(tmp_path):
    pipe = ContentPipeline(str(tmp_path), llm=Tutor(), tts=SilentEngine())
    files = inputs(tmp_path)
    key, _ = pipe.ingest_sources(files, "秤", [1])
    doc = pipe.docs.load(key)
    assert len(doc.lesson_sources) == 2
    assert key != pipe.ingest_sources(files, "秤")[0]
    plan = asyncio.run(pipe.plan(key, doc))
    directory = asyncio.run(pipe.build(doc, plan, qa=False))
    store = CourseStore([str(tmp_path)])
    course = store.get_course(plan.course_id)
    video, text = watch.load(directory, course)
    assert video["youtube"] == "12345678901"
    assert [c["start"] for c in video["cues"]] == [7, 69]
    (unit,) = video["units"]
    assert unit["start"] == 7 and unit["reading"][0]["text"] == "print(5-5)"
    assert text["units"][0]["reading"][0]["text"] == "交换两个托盘。"
    for session in course.all_sessions():
        compiled = store.get_session(plan.course_id, session.session_id)
        assert [k.beat for k in compiled.keypoints] == [b for _, b in guided.BEATS]
        assert len(compiled.exercises) == 1
        pre, task = [a for a in compiled.actions if a.type == "ask"]
        assert pre.prediction and task.mode == "open"
        assert pre.question != compiled.exercises[0].stem
    plan.all_sessions()[0].source_sections.pop()
    with pytest.raises(ValueError, match="覆盖"):
        asyncio.run(pipe.build(doc, plan))


def test_bad_alignment_and_missing_model_fail(tmp_path):
    files = inputs(tmp_path)
    pipe = ContentPipeline(str(tmp_path), tts=SilentEngine())
    key, doc = pipe.ingest_sources(files)
    with pytest.raises(ValueError, match="大模型"):
        asyncio.run(pipe.plan(key, doc))
    with pytest.raises(ValueError):
        pipe.ingest_sources(files, attachments=[0])
    with pytest.raises(ValueError):
        pipe.ingest_sources([(files[0][0], "empty.json", "http://example.org")])
    Path(files[0][0]).write_text("WEBVTT\n")
    with pytest.raises(ValueError, match="字幕"):
        pipe.ingest_sources(files)


def test_upload_pod_and_notebook(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setattr(server, "UPLOAD_DIR", str(tmp_path))
    pod = {
        "transcript": {
            "paragraphs": [{"sentences": [dict(id="x", text="open", words=[dict(start=3, end=9)])]}],
            "translations": {"zh": {"x": {"text": "打开"}}},
        }
    }
    nb = Path(inputs(tmp_path)[1][0])
    parts = [
        ("sources", ("pod.json", json.dumps(pod))),
        ("sources", (nb.name, nb.read_bytes())),
        ("links", (None, "https://example.org")),
        ("links", (None, "")),
        ("attachments", (None, "1")),
    ]
    client = TestClient(server.app)
    response = client.post("/api/v1/ingest", files=parts)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["locations"] == {"r1_1": "pod · 0:03", "r2_1": "配套教材"}
    doc = ContentPipeline(str(tmp_path)).docs.load(body["doc_key"])
    assert "打开" in doc.sections[0].content
    assert Path(doc.lesson_sources[0].track).is_file()
    monkeypatch.setenv("LUMEN_STUDENT_ONLY", "1")
    assert client.post("/api/v1/ingest", files=parts).status_code == 403


def test_reuse_requires_matching_goals(tmp_path):
    pipe = ContentPipeline(str(tmp_path), llm=Tutor(), tts=SilentEngine())
    key, doc = pipe.ingest_sources(inputs(tmp_path)[:1])
    plan = asyncio.run(pipe.plan(key, doc))
    asyncio.run(pipe.build(doc, plan, qa=False))
    calls = []
    original = pipe._script_for

    async def spy(*args, **kwargs):
        calls.append(1)
        return await original(*args, **kwargs)

    pipe._script_for = spy
    asyncio.run(pipe.build(doc, plan, qa=False))
    assert not calls
    plan.all_sessions()[0].learning_goal = "核对换算后的读数"
    asyncio.run(pipe.build(doc, plan, qa=False))
    assert len(calls) == 1


def test_incomplete_coverage_and_failed_review_do_not_publish(tmp_path):
    class Missing(Tutor):
        async def complete_model(self, system, user, schema, **kwargs):
            seq = await super().complete_model(system, user, schema, **kwargs)
            seq.lessons[0].refs.pop()
            return seq

    class BadAnswer(Tutor):
        async def complete_model(self, system, user, schema, **kwargs):
            if kwargs.get("purpose") == "qa":
                assert "左盘 5 克" in user and "两边各加一克" in user
                return schema(scores={"fidelity": 0, "form": 2, "pointing": 2, "media": 2, "gates": 2})
            return await super().complete_model(system, user, schema, **kwargs)

    pipe = ContentPipeline(str(tmp_path), llm=Missing(), tts=SilentEngine())
    key, doc = pipe.ingest_sources(inputs(tmp_path)[:1])
    with pytest.raises(ValueError, match="素材覆盖"):
        asyncio.run(pipe.plan(key, doc))
    pipe.llm = BadAnswer()
    plan = asyncio.run(pipe.plan(key, doc))
    with pytest.raises(ValueError, match="未通过"):
        asyncio.run(pipe.build(doc, plan))
    assert not CourseStore([str(tmp_path)]).get_course(plan.course_id)


def test_multiple_documents_and_timed_captions(tmp_path):
    fitz = pytest.importorskip("fitz")
    files = []
    for i in range(2):
        path = tmp_path / f"example{i}.pdf"
        with fitz.open() as pdf:
            pdf.new_page().insert_text((72, 72), f"Example paragraph {i}")
            pdf.save(path)
        files.append((str(path), path.name, ""))
    srt = tmp_path / "lesson.srt"
    srt.write_text("1\n00:00:13,230 --> 00:00:14,500\nObserve the balance.\n")
    files.append((str(srt), srt.name, ""))
    pipe = ContentPipeline(str(tmp_path), llm=Tutor(), tts=SilentEngine())
    key, doc = pipe.ingest_sources(files)
    plan = asyncio.run(pipe.plan(key, doc))
    root = Path(asyncio.run(pipe.build(doc, plan, qa=False)))
    a, b, timed = watch.load(root, plan)
    assert a["pdf_index"] == 1 and b["pdf_index"] == 2
    for i in [1, 2]:
        assert (root / f"reading_{i}.pdf").read_bytes() == Path(files[i - 1][0]).read_bytes()
    assert timed["units"][0]["start"] == 13.23
