import pytest
from fastapi.testclient import TestClient

import server.app as server

ROOT = "/api/v1/courses/course_demo"
PLAN = ROOT + "/lab-plan"
LABS = ROOT + "/labs"
STEP = {"kind": "binary", "inverse": False, "instruction": "观察位权"}


@pytest.fixture
def clients(tmp_path, monkeypatch):
    monkeypatch.setattr(server, "OUTPUT_ROOT", str(tmp_path))
    monkeypatch.delenv("LUMEN_GATEWAY_TOKEN", raising=False)
    monkeypatch.delenv("LUMEN_STUDENT_ONLY", raising=False)
    return [TestClient(server.app) for _ in range(4)]


def publish(client, revision, steps):
    return client.put(PLAN, json=dict(revision=revision, steps=steps))


def start(client):
    return client.post(LABS, json={"kind": "binary"}).json()


def answer(client, correct, item=None):
    item = item or start(client)
    value = str(int(item["labels"][1], 2)) if correct else "0"
    result = client.post(f"/api/v1/labs/{item['id']}/answer", json={"value": value})
    assert result.json()["correct"] == correct


def test_plan_is_teacher_only_and_preserves_order(clients, monkeypatch):
    teacher, student, *_ = clients
    assert publish(teacher, 0, [STEP, STEP]).status_code == 422
    assert publish(teacher, 0, [{**STEP, "kind": "unknown"}]).status_code == 422
    assert publish(teacher, 0, [{**STEP, "instruction": "a"*121}]).status_code == 422
    steps = [{**STEP, "inverse": True}, STEP]
    assert publish(teacher, 0, steps).json() == {"revision": 1}
    assert publish(teacher, 0, []).status_code == 409
    monkeypatch.setenv("LUMEN_STUDENT_ONLY", "1")
    assert student.get(PLAN).status_code == 403
    assert publish(student, 1, []).status_code == 403
    assert student.get(LABS).json()["plan"]["steps"] == [dict(**s, count=0, latest=None) for s in steps]


def test_paired_report_and_version_cutoff(clients):
    teacher, a, b, c = clients
    pending = start(a)
    assert publish(teacher, 0, [STEP]).is_success
    answer(a, True, pending)
    assert not a.get(LABS).json()["plan"]["steps"][0]["count"]
    first = start(a)
    answer(a, False, first)
    answer(a, False, first)
    answer(a, True)
    answer(a, False)  # third attempt must not replace second
    answer(b, True)
    answer(b, False)
    answer(c, True)  # unpaired
    assert c.get(LABS).json()["plan"]["steps"] == [dict(**STEP, count=1, latest=True)]
    expected = dict(**STEP, started=3, paired=2, initial=1, retest=1, recovered=1, regressed=1)
    assert teacher.get(PLAN).json()["steps"] == [expected]
    assert publish(teacher, 1, [STEP]).is_success
    answer(b, True)
    assert teacher.get(PLAN).json()["steps"][0]["paired"] == 0
    assert teacher.get(PLAN + "?revision=1").json()["steps"] == [expected]
    assert publish(teacher, 2, []).is_success
    assert not b.get(LABS).json()["plan"]["steps"]
    assert teacher.get(PLAN + "?revision=4").status_code == 404
