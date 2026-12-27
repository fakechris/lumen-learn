import sqlite3

import pytest
from fastapi.testclient import TestClient

from src.obs.db import DB
from tools.study_db import snapshot


@pytest.fixture
def service(monkeypatch, tmp_path):
    import server.app as app
    monkeypatch.setattr(app, "OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setattr(app, "llm", None)
    monkeypatch.setenv("LUMEN_STUDENT_ONLY", "1")
    monkeypatch.delenv("LUMEN_GATEWAY_TOKEN", raising=False)
    return TestClient(app.app)


def test_student_routes(service):
    assert service.get("/healthz").status_code == 200
    assert service.get("/api/v1/capabilities").json()["student_only"]
    assert service.get("/api/v1/courses/course_demo/study").status_code == 200
    for path in ("/api/v1/settings", "/api/v1/settings/test", "/api/v1/ingest", "/api/v1/runs",
                 "/api/v1/courses/course_demo/revisions/1/publish", "/api/v1/courses/course_demo/scripts/sess_1",
                 "/examples/courses/course_demo/sessions/sess_1.json", "/live/other/test.wav"):
        assert service.get(path).status_code == 403
        assert service.post(path).status_code == 403


def test_proxy_identity(service, monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    monkeypatch.setenv("LUMEN_GATEWAY_TOKEN", "synthetic")
    assert service.get("/").status_code == 403
    assert service.get("/healthz").status_code == 200
    with pytest.raises(WebSocketDisconnect):
        with service.websocket_connect("/api/v1/whiteboard/ws"):
            pytest.fail("unauthenticated socket")
    service.headers.update({"x-lumen-gateway": "synthetic", "x-lumen-learner": "a"*32})
    service.cookies.set("lumen_learner", "b"*32)
    with service.websocket_connect("/api/v1/whiteboard/ws") as ws:
        assert ws.receive_json()["learner_id"] == "a"*32
    assert service.post("/api/v1/grade", json=dict(course_id="course_demo", session_id="sess_1",
                                                    exercise_id="ex_demo_1", answer_index=0)).status_code == 200
    url = "/api/v1/courses/course_demo/recall"
    assert service.get(url).json()["weak"] == 1
    service.headers["x-lumen-learner"] = "b"*32
    assert service.get(url).json()["weak"] == 0


def test_online_backup_and_restore(tmp_path):
    src, copy, restored = (tmp_path / name for name in ("live.db", "snapshot.db", "restored.db"))
    db = DB(str(src))
    db.save_note("student", "course", "lesson", "retelling", "1", {"text": "hello"})
    snapshot(src, copy)
    db.save_note("student", "course", "lesson", "retelling", "1", {"text": "changed"})
    snapshot(copy, restored)
    assert DB(str(restored)).notes("student")[0]["data"] == {"text": "hello"}
    with pytest.raises(FileExistsError):
        snapshot(copy, src)
    assert db.notes("student")[0]["data"] == {"text": "changed"}
    (tmp_path / "bad.db").write_bytes(b"not a database")
    with pytest.raises(sqlite3.DatabaseError):
        snapshot(tmp_path / "bad.db", tmp_path / "unused.db")


def test_unpriced_models():
    from src.llm.usage import UsageLedger
    ledger = UsageLedger()
    ledger.add_llm("unlisted-test-model", "paper", 10, 20)
    ledger.add_tts("silent", "paper", 20)
    summary = ledger.summary()
    assert summary["total"]["unpriced_models"] == ["unlisted-test-model"]
    assert summary["by_purpose"]["paper"]["unpriced_calls"] == 1
