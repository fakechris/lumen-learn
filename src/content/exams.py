"""Extract numbered text questions and assemble practice from authored items."""
import random
import re

from src.content.recall import item_version, schedule
from datetime import date


def extract_paper(data):
    import pymupdf
    if not data.startswith(b"%PDF-"):
        raise ValueError("invalid PDF")
    with pymupdf.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass or not 1 <= len(doc) <= 60:
            raise ValueError("page limit")
        text = ""
        for page in doc:
            block = page.get_text(sort=True).strip()
            if not block:
                raise ValueError("no text layer")
            text += block + "\n"
            if len(text) > 120000:
                raise ValueError("too much text")
    parts = re.split(r"(?m)^[ \t]*(?=(?:第\s*\d{1,3}\s*题|\d{1,3}[、．)）]|\d{1,3}\.(?!\d)))", text)
    questions = [" ".join(q.split()) for q in parts[1:] if q.strip()]
    if not questions or len(questions) > 60:
        raise ValueError("question count")
    return questions


def assemble(course, store, events, scope, count):
    groups = {}
    for e in events:
        groups.setdefault((e["session_id"], e["exercise_id"]), []).append(e)
    pool = []
    for s in course.all_sessions():
        sid = s.session_id
        if scope and sid not in scope:
            continue
        session = store.get_session(course.course_id, sid)
        if not session:
            continue
        for ex in session.exercises:
            if ex.kind != "single_choice" or not ex.exercise_id:
                continue
            version = item_version(course.course_id, sid, ex)
            card = schedule(groups.get((sid, ex.exercise_id), []), version, date.today())
            priority = 0 if card and card["weak"] else 1 if card and card["ready"] else 2
            pool.append(dict(sid=sid, title=s.title, version=version, stem=ex.stem,
                             options=ex.options, reason=["薄弱题", "到期题", "范围内抽题"][priority],
                             priority=priority))
    random.shuffle(pool)
    return sorted(pool, key=lambda q: q["priority"])[:count]
