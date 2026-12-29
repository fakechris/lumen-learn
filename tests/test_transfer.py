import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from src.content import transfer
from src.obs.db import DB

HOME = "/api/v1/courses/course_demo"
ITEM = dict(course_id="course_demo", session_id="sess_1", exercise_id="ex_demo_1")


class Model:
    def __init__(self):
        self.answer = 1
        self.stem = "换一种情境，接下来该怎么做？"
        self.calls = []

    async def complete(self, system, payload, **kwargs):
        self.calls.append(kwargs["purpose"])
        if kwargs["purpose"] == "transfer":
            return json.dumps(dict(stem=self.stem, options=["甲", "乙", "丙"], correct_index=1, explanation="出题解析"))
        assert "correct_index" not in payload and "出题解析" not in payload
        return json.dumps(dict(answer=self.answer, unique=True, same_skill=True, new_context=True, explanation="独立求解"))


@pytest.fixture
def setup(tmp_path, monkeypatch):
    import server.app as server
    model = Model()
    monkeypatch.setattr(server, "llm", model)
    monkeypatch.setenv("LUMEN_STUDENT_ONLY", "1")
    monkeypatch.setattr(server, "OUTPUT_ROOT", str(tmp_path))
    db = server.get_db(server.OUTPUT_ROOT)
    api = TestClient(server.app)
    api.get(HOME + "/study")
    api.post("/api/v1/grade", json=dict(ITEM, answer_index=0))
    card = api.get(HOME + "/recall").json()["cards"][0]
    path = f"/api/v1/mistakes/{card['event_id']}/transfer"
    assert api.post(path).status_code == 409
    assert api.post("/api/v1/grade", json=dict(ITEM, answer_index=1, review_id=card["review_id"])).is_success
    assert not api.get(HOME + "/recall").json()["weak"]
    assert api.get(HOME + "/study").json()["transfers"][0]["status"] == "pending"
    db._exec("UPDATE learner_events_v2 SET ts=ts-172800")
    return api, db, path, model


def test_delayed_transfer_keeps_first_answer_and_isolation(setup):
    api, db, path, model = setup
    other = TestClient(api.app)
    assert other.post(path).status_code == 404
    item = api.post(path).json()
    assert set(item) == {"id", "stem", "options"}
    assert api.post(path).json() == item
    assert len(model.calls) == 2
    assert api.get(HOME + "/study").json()["transfers"][0]["attempts"] == [item]
    url = f"/api/v1/transfer/{item['id']}/submit?choice="
    assert other.post(url + "1").status_code == 404
    assert api.post(url + "3").status_code == 400
    assert not api.post(url + "0").json()["correct"]
    assert not api.post(url + "1").json()["correct"]
    assert api.post(path).status_code == 409
    reopened = DB(db.path)
    assert reopened._rows("SELECT choice FROM transfer_attempts")[0]["choice"] == 0
    db._exec("UPDATE transfer_attempts SET answered=?", ((date.today()-timedelta(days=1)).isoformat(),))
    assert api.post(path).status_code == 422  # stale prompt cannot be reused
    model.stem = "替另一位同学检查步骤"
    fresh = api.post(path).json()
    assert fresh["id"] != item["id"]
    assert api.post(f"/api/v1/transfer/{fresh['id']}/submit?choice=1").json()["correct"]
    assert api.get(HOME + "/study").json()["transfers"][0]["status"] == "passed"
    assert api.post(path).status_code == 409
    assert other.get(HOME + "/study").json()["transfers"] == []


def test_disagreement_does_not_create_evidence(setup):
    api, db, path, model = setup
    model.answer = 2
    assert api.post(path).status_code == 422
    assert not db._rows("SELECT * FROM transfer_attempts")


def test_concurrent_submits_cannot_rewrite_result(setup):
    api, db, path, _ = setup
    item = api.post(path).json()
    owner = api.cookies["lumen_learner"]
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda i: db.answer_transfer(owner, item["id"], i, date.today().isoformat()), [0,1]))
    assert transfer.public(responses[0]) == transfer.public(responses[1])


def test_transfer_informs_plan_and_entry_but_not_original_score(setup):
    api, db, path, model = setup
    original = api.get(HOME + "/study").json()["path"][0]
    assert original["level"] == "standard"
    short = api.post(HOME + "/sprint", json={"minutes":2}).json()
    assert short["spent"] == 2 and short["checks"][0]["transfer"]
    question = api.post(path).json()
    assert not api.post(f"/api/v1/transfer/{question['id']}/submit?choice=0").json()["correct"]
    plan = api.post(HOME + "/sprint", json={"minutes":5}).json()
    assert "隔天新题" in plan["lessons"][0]["reason"]
    lesson = api.get(HOME + "/study").json()["path"][0]
    assert lesson["level"] == "novice" and lesson["transfer_gaps"] == 1
    assert lesson["independent"] == original["independent"] and lesson["gaps"] == 0
    entry = HOME + "/sessions/sess_1/entry"
    assert api.get(entry).json()["evidence"]["transfer_misses"] == 1
    assert TestClient(api.app).get(entry).json()["level"] == "standard"
    db._exec("UPDATE transfer_attempts SET answered=?", ((date.today()-timedelta(days=1)).isoformat(),))
    model.stem = "不同数据下选哪种方法？"
    fresh = api.post(path).json()
    assert api.get(entry).json()["level"] == "novice"
    assert api.post(f"/api/v1/transfer/{fresh['id']}/submit?choice=1").json()["correct"]
    assert api.get(entry).json()["level"] == "standard"
    assert api.get(HOME + "/study").json()["path"][0]["transfer_gaps"] == 0
