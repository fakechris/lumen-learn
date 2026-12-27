import json

from fastapi.testclient import TestClient

from src.content.study import study_path
from src.obs.db import DB

COURSE = "/api/v1/courses/course_demo"


def test_path_changes_with_independent_evidence():
    import server.app as server
    course = server.store.get_course("course_demo")
    events = [dict(session_id="sess_1", exercise_id=str(i), correct=True, assisted=False) for i in range(3)]
    assert study_path(course, events[:2])[0]["level"] == "standard"
    assert study_path(course, events)[0]["level"] == "fast"
    events[-1]["assisted"] = True
    assert study_path(course, events)[0]["level"] == "novice"


def test_study_notes_persist_across_courses(tmp_path):
    path = str(tmp_path / "notes.db")
    db = DB(path)
    for i in range(2):
        db.save_note("a", str(i), "s", "retelling", str(i), {"summary": str(i)})
    db = DB(path)
    assert {n["course_id"] for n in db.notes("a")} == {"0", "1"}
    assert not db.notes("b")


def test_mistake_drill(monkeypatch, tmp_path):
    import server.app as server

    class Model:
        async def complete(self, system, user, **kw):
            return json.dumps(dict(category="证据不足", reason="缺少过程", hint="先复习", stem="新题",
                                   options=["甲", "乙"], correct_index=0, explanation="解析"))

    monkeypatch.setattr(server, "OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setattr(server, "llm", Model())
    a, b = TestClient(server.app), TestClient(server.app)
    a.get(COURSE + "/study")
    a.post("/api/v1/grade", json=dict(course_id="course_demo", session_id="sess_1",
                                       exercise_id="ex_demo_1", answer_index=0))
    event = a.get(COURSE + "/recall").json()["cards"][0]["event_id"]
    url = f"/api/v1/mistakes/{event}"
    assert b.post(url + "/drill").status_code == 404
    note = a.post(url + "/drill").json()
    assert note["data"]["category"] == "证据不足"
    assert "correct_index" not in note["data"]
    assert a.get(COURSE + "/study").json()["history"] == [note]
    assert b.get(COURSE + "/study").json()["history"] == []
    assert b.post(url + "/check?choice=0").status_code == 404
    assert a.post(url + "/check?choice=0").json()["correct"]
