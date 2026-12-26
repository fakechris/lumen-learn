import importlib
import json
import os

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    os.environ["HK_OUTPUT_ROOT"] = str(tmp_path_factory.mktemp("output"))
    os.environ["TTS_ENGINE"] = "silent"
    os.environ["LLM_PROVIDER"] = "none"  # force "no LLM" regardless of the developer's keys
    import server.app as app_module
    importlib.reload(app_module)
    with TestClient(app_module.app) as c:
        yield c


def test_capabilities_and_course_listing(client):
    caps = client.get("/api/v1/capabilities").json()
    assert caps["tts"]["engine"] == "silent"
    courses = client.get("/api/v1/courses").json()["courses"]
    assert isinstance(courses, list)
    assert client.get("/api/v1/courses/does-not-exist").status_code == 404


def test_generate_job_heuristic_and_play_over_websocket(client):
    res = client.post("/api/v1/generate_course", json={
        "title": "测试讲义", "mode": "heuristic",
        "content": "# 测试讲义\n\n## 一\n第一段内容 $a+b$。\n\n## 二\n第二段内容。",
    })
    assert res.status_code == 200
    job_id = res.json()["job_id"]
    job = None
    for _ in range(200):
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] != "running":
            break
    assert job["status"] == "done", job
    course_id = job["course_id"]
    course = client.get(f"/api/v1/courses/{course_id}").json()
    assert course["generation_mode"] == "heuristic"
    session_id = course["chapters"][0]["sessions"][0]["session_id"]
    session = client.get(f"/api/v1/courses/{course_id}/sessions/{session_id}").json()
    assert session["actions"][-1]["type"] == "done"

    with client.websocket_connect("/api/v1/whiteboard/ws") as ws:
        assert ws.receive_json()["type"] == "connection_established"
        ws.send_text(json.dumps({"type": "start_session", "course_id": course_id, "session_id": session_id}))
        seen = []
        for _ in range(40):
            m = ws.receive_json()
            seen.append(m["type"])
            if m["type"] in ("board", "tts_segment", "graph", "generated_animation", "new_page"):
                ws.send_text(json.dumps({"type": "action_step_complete", "step_id": m["step_id"]}))
            if m["type"] == "response_complete":
                break
        assert "session_ready" in seen and "board" in seen and "tts_segment" in seen
        assert seen[-1] == "response_complete"

        ws.send_text(json.dumps({"type": "not_a_real_type"}))
        assert ws.receive_json()["type"] == "error"


def test_generate_rejects_empty_and_llm_without_key(client):
    assert client.post("/api/v1/generate_course", json={"content": "  "}).status_code == 400
    assert client.post("/api/v1/generate_course", json={"content": "# x\n## y\nz", "mode": "llm"}).status_code == 400


def test_staged_ingest_plan_build(client):
    md = "# 分段测试\n\n## 一\n第一段。\n\n第二段。\n\n第三段。\n\n## 二\n另一节内容。"
    res = client.post("/api/v1/ingest", data={"content": md, "title": "分段测试"})
    assert res.status_code == 200, res.text
    doc = res.json()
    assert doc["sections"] == 2 and doc["doc_key"].startswith("doc_")

    res = client.post("/api/v1/plan", json={"doc_key": doc["doc_key"], "mode": "heuristic"})
    job_id = res.json()["job_id"]
    for _ in range(200):
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] != "running":
            break
    assert job["status"] == "done", job
    plan = job["plan"]
    assert plan["generation_mode"] == "heuristic" and plan["chapters"][0]["sessions"][0]["segments"]

    # edit the plan (drop a session) and build from it
    plan["chapters"][0]["sessions"] = plan["chapters"][0]["sessions"][:1]
    res = client.post("/api/v1/build", json={"doc_key": doc["doc_key"], "plan": plan, "mode": "heuristic"})
    job_id = res.json()["job_id"]
    for _ in range(300):
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] != "running":
            break
    assert job["status"] == "done", job
    course = client.get(f"/api/v1/courses/{job['course_id']}").json()
    assert len(course["chapters"][0]["sessions"]) == 1

    assert client.post("/api/v1/plan", json={"doc_key": "doc_nope"}).status_code == 404


def test_ingest_pdf_upload(client, tmp_path):
    pymupdf = pytest.importorskip("pymupdf")
    d = pymupdf.open()
    p = d.new_page()
    p.insert_text((72, 90), "Heading One", fontsize=18)
    p.insert_text((72, 130), "Body text of the section.", fontsize=11)
    path = tmp_path / "t.pdf"
    d.save(str(path))
    with open(path, "rb") as f:
        res = client.post("/api/v1/ingest", files={"file": ("t.pdf", f, "application/pdf")})
    assert res.status_code == 200, res.text
    assert res.json()["pages"] == 1 and res.json()["sections"] >= 1


def test_feynman_round_without_llm(client):
    """start works and reports llm availability; turns degrade with an honest 400."""
    courses = client.get("/api/v1/courses").json()["courses"]
    cid = courses[0]["course_id"]
    sid = client.get(f"/api/v1/courses/{cid}").json()["chapters"][0]["sessions"][0]["session_id"]
    start = client.post(f"/api/v1/courses/{cid}/sessions/{sid}/feynman/start")
    assert start.status_code == 200
    data = start.json()
    assert data["llm"] is False and data["max_rounds"] == 4 and "讲" in data["prompt"]
    turn = client.post(f"/api/v1/courses/{cid}/sessions/{sid}/feynman/turn", json={"explanation": "我觉得就是乘一乘"})
    assert turn.status_code == 400
    assert "LLM" in turn.json()["detail"]


def test_mastery_endpoint_reports_evidence(client):
    import os as _os
    from src.content.mastery import record
    from src.obs.db import get_db
    empty = client.get("/api/v1/courses/nothing/mastery").json()
    assert empty["mastery"] == [] and empty["course"] is None and empty["composite"] is None
    assert empty["estimate"]["status"] == "insufficient"      # INV-507: 未知不等于通过
    # evidence recorded under the calling learner's cookie identity (INV-506)
    client.get("/api/v1/courses/nothing/mastery")   # issues the learner cookie into the jar
    learner = client.cookies.get("lumen_learner")
    db = get_db(_os.environ["HK_OUTPUT_ROOT"])
    record(db, "course_m", "sess_1", "fill_blank", True, learner_id=learner)
    record(db, "course_m", "sess_2", "interactive", True, learner_id=learner)
    data = client.get("/api/v1/courses/course_m/mastery").json()
    assert {m["session_id"] for m in data["mastery"]} == {"sess_1", "sess_2"}
    assert data["course"]["memory"] == 8.0 and data["composite"] is not None
    assert all(m["note"] for m in data["mastery"])


def test_settings_put_masks_persists_and_rebuilds(client):
    import os as _os
    # no key anywhere → not configured, settings view is empty
    view = client.get("/api/v1/settings").json()
    assert view["llm"]["configured"] is False and view["settings"]["api_key"] == ""
    # save a key → GET masks it, the plaintext never appears in any response
    view = client.put("/api/v1/settings", json={"provider": "openai", "api_key": "sk-test-1234567890",
                                                "base_url": "https://api.example.com/v1", "model": "test-model",
                                                "tts_engine": "silent"}).json()
    assert view["llm"]["configured"] is True and view["llm"]["model"] == "test-model"
    assert view["settings"]["api_key"].startswith("••••") and "7890" in view["settings"]["api_key"]
    assert "sk-test-1234567890" not in client.get("/api/v1/settings").text
    # persisted to the git-ignored local file, not the repo
    path = _os.path.join(_os.environ["HK_OUTPUT_ROOT"], "settings.json")
    assert "sk-test-1234567890" in open(path, encoding="utf-8").read()
    assert not _os.path.exists(_os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), "settings.json"))
    # echoing the mask back must not clobber the stored key; clearing empties it
    masked = view["settings"]["api_key"]
    view = client.put("/api/v1/settings", json={"api_key": masked}).json()
    assert view["settings"]["api_key"] == masked
    view = client.put("/api/v1/settings", json={"api_key": ""}).json()
    assert view["llm"]["configured"] is False and view["settings"]["api_key"] == ""
    assert client.get("/api/v1/capabilities").json()["llm"]["configured"] is False


def test_settings_test_endpoint_probes_candidate_without_saving(client, monkeypatch):
    import src.llm.client as llm_mod

    class _Fake:
        model = "fake-model"
        config = type("C", (), {"provider": "openai"})()

        async def complete(self, *a, **k):
            return "ok"

    monkeypatch.setattr(llm_mod, "make_client", lambda **kw: _Fake())
    r = client.post("/api/v1/settings/test", json={"api_key": "sk-candidate-key-123", "model": "fake-model"}).json()
    assert r["llm"]["ok"] is True and r["llm"]["model"] == "fake-model"
    assert r["tts"]["ok"] is True and r["tts"]["engine"] == "silent"
    # the candidate was only probed — nothing was persisted
    import os as _os
    path = _os.path.join(_os.environ["HK_OUTPUT_ROOT"], "settings.json")
    assert not _os.path.exists(path) or "candidate" not in open(path, encoding="utf-8").read()

    monkeypatch.setattr(llm_mod, "make_client", lambda **kw: None)
    r = client.post("/api/v1/settings/test").json()
    assert r["llm"]["ok"] is False and "API Key" in r["llm"]["error"]


def test_cheatsheet_route_serves_bundled_course(client):
    # course_demo is the synthetic fixture that ships with the repo; real course
    # packages live in the private lumen-learn-class repo (HK_COURSES_ROOT)
    r = client.get("/api/v1/courses/course_demo/cheatsheet")
    assert r.status_code == 200 and "速查表" in r.text and "size: A4" in r.text
    md = client.get("/api/v1/courses/course_demo/cheatsheet?format=md")
    assert md.status_code == 200 and md.headers["content-type"].startswith("text/markdown")
    assert client.get("/api/v1/courses/nope/cheatsheet").status_code == 404


def test_entry_diagnosis_endpoint_places_from_accuracy(client):
    r = client.post("/api/v1/courses/course_demo/sessions/sess_1/entry/answer", json={"answers": [1, 1, 1]})
    if r.status_code == 400:      # no prerequisite exercises → nothing to diagnose
        assert "no diagnosis" in r.json()["detail"]
    else:
        data = r.json()
        assert data["level"] in ("standard", "fast", "novice") and data["n"] >= 1
    assert client.post("/api/v1/courses/nope/sessions/sess_1/entry/answer", json={"answers": []}).status_code == 404


def test_ws_withholds_answer_until_choice(client):
    with client.websocket_connect("/api/v1/whiteboard/ws") as ws:
        ws.send_json(dict(type="start_session", course_id="course_demo", session_id="sess_1"))
        for _ in range(24):
            m = ws.receive_json()
            if m["type"] in ("board", "tts_segment", "new_page"):
                ws.send_json(dict(type="action_step_complete", step_id=m["step_id"]))
            if m["type"] == "ask":
                assert m["correct_index"] is None and m["explanation"] is None
                assert all(not o["reply"] and not o["misconception"] for o in m["options"])
                ws.send_json(dict(type="question_answers", step_id=m["step_id"], answer_index=1))
            if m["type"] == "choice_result":
                assert m["selected"] == 1 and m["correct"] is not None
                return
        pytest.fail("no choice result")


def test_prediction_package_and_student_views(client, monkeypatch):
    import server.app as module
    from src.content.compiler import compile_session
    from src.protocol.actions import Ask
    from src.protocol.session import SessionScript, StepSpec, QuestionSpec, WidgetSpec

    q = QuestionSpec(question="Q", options=["A", "B"], correct_index=0, replies=["why A", "why B"],
                     explanation="private")
    script = SessionScript(course_id="c", session_id="s", title="T", steps=[
        StepSpec(beat="poe", spoken_text="predict", question=q),
        StepSpec(spoken_text="check", widget=WidgetSpec(kind="html", html="answer-bearing"))])
    session = compile_session(script, {})
    ask = next(a for a in session.actions if isinstance(a, Ask))
    assert ask.model_dump()["mode"] == "prediction"
    assert ask.for_student().mode == "choice"
    monkeypatch.setattr(module.store, "get_session", lambda *_: session)
    monkeypatch.setattr(module.store, "get_script", lambda *_: script)
    for path in ("scripts/s", "sessions/s"):
        res = client.get("/api/v1/courses/c/" + path)
        assert res.status_code == 200
        assert all(term not in res.text for term in ("why A", "why B", "private", "answer-bearing"))


def test_diagnosis_skips_prediction_gates(client, monkeypatch):
    import server.app as module
    import src.content.adaptive as adaptive
    from src.protocol.actions import Ask

    sess = module.store.get_session("course_demo", "sess_1")
    key = next(a for a in sess.actions if isinstance(a, Ask))
    sess.actions = [key.model_copy(update={"prediction": True, "mode": "prediction"})]
    monkeypatch.setattr(module.store, "get_session", lambda *_: sess)
    monkeypatch.setattr(adaptive, "diagnosis_questions", lambda *args, **kw:
                        [{"session_id": "sess_1", "exercise_id": "ex_demo_1"}] * 3)
    path = "/api/v1/courses/course_demo/sessions/sess_1/entry/answer"
    req = {"answers": [1]*3}
    result = client.post(path, json=req).json()
    assert not result["needs_confirm"] and result["level"] == "standard"
    assert client.post(path, json={**req, "confirm": 1}).status_code == 409
    sess.actions.append(key)
    confirm = client.post(path, json=req).json()["confirm_question"]
    assert confirm["question"] == key.question and confirm["step_id"] == key.step_id
    assert client.post(path, json={**req, "confirm": key.correct_index}).json()["level"] == "fast"
