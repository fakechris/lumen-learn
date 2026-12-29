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


def two_chapters(monkeypatch):
    course = server.store.get_course("course_demo")
    first = course.chapters[0]
    first.title = "甲章"
    lesson = first.sessions[0]
    lesson.lab_topics = ["wave"]
    other = lesson.model_copy(update={"session_id": "second", "lab_topics": ["sales"], "core_concept": "销售额"})
    course.chapters.append(first.model_copy(update={"chapter_id": "other", "title": "乙章", "sessions": [other]}))
    monkeypatch.setattr(server.store, "get_course", lambda cid: course)
    return course


def test_generate_preview_and_transfer(clients, monkeypatch):
    teacher, student, other, _ = clients
    course = two_chapters(monkeypatch)
    draft = teacher.get(PLAN + "/draft").json()
    assert draft["generation_mode"] == "rules"
    assert [item["sid"] for item in draft["experiments"]] == ["sess_1", "second"]
    assert all(len(item["steps"]) == 2 and "hkControl" in item["html"] for item in draft["experiments"])
    assert not teacher.get(PLAN).json()["revision"]
    assert publish(teacher, 0, [dict(kind="sales", inverse=True)]).is_success
    monkeypatch.setenv("LUMEN_STUDENT_ONLY", "1")
    assert student.get(PLAN + "/draft").status_code == 403
    source = student.post(LABS, json={"kind": "wave"}).json()
    payload = dict(kind="sales", inverse=True, source_id=source["id"])
    assert student.post(LABS, json=payload).status_code == 409
    x, y, _ = source["labels"]
    result = str(int(x.split()[0])*int(y.split()[0]))
    student.post(f"/api/v1/labs/{source['id']}/answer", json={"value": result})
    assert other.post(LABS, json=payload).status_code == 409
    assert student.post(LABS, json={**payload, "inverse": False}).status_code == 409
    assert student.get(LABS).json()["bridges"][0]["destination"] == "乙章"
    second = course.chapters.pop()
    course.chapters[0].sessions.append(second.sessions[0])
    assert student.post(LABS, json=payload).status_code == 409
    course.chapters[0].sessions.pop()
    course.chapters.append(second)
    target = student.post(LABS, json=payload).json()
    assert target["bridge"]["source_id"] == source["id"] and "connection" not in target
    price, _, total = target["labels"]
    value = str(int(total.split()[0]) // int(price.split()[0]))
    done = student.post(f"/api/v1/labs/{target['id']}/answer", json={"value": value}).json()
    assert done["correct"] and "波速" in done["connection"] and "销售额" in done["connection"]
    assert not student.get(LABS).json()["bridges"]
    monkeypatch.delenv("LUMEN_STUDENT_ONLY")
    assert teacher.get(PLAN).json()["outcomes"][0] == {"transfers": 1, "passed": 1, "intervals": []}


def test_recall_intervals_and_old_rows():
    from src.content.lab_learning import DAY, retention
    rows = [dict(issued_at=None, answered_at=None, correct=True)]
    assert retention(rows) == (0, None, [])
    def add(issued, answered, correct=True):
        rows.append(dict(issued_at=issued*DAY, answered_at=answered*DAY, correct=correct))
        return retention(rows)
    assert add(0, 0) == (0, DAY, [])
    assert add(.5, 1) == (0, 2*DAY, [])  # opening early and waiting cannot qualify
    assert add(2, 2) == (1, 5*DAY, [(1, True)])
    assert add(5, 5, False) == (0, None, [(1, True), (3, False)])
    add(6, 6)
    for day in [7, 10, 17, 31, 61]:
        stage, due, checks = add(day, day)
    assert stage == 5 and due is None and len(checks) == 7


def test_retention_scoped_to_plan_and_identity(clients, monkeypatch):
    from src.content.lab_learning import DAY
    from types import SimpleNamespace
    import src.obs.db as database
    teacher, a, b, _ = clients
    now = [1700000000]
    clock = SimpleNamespace(time=lambda: now[0])
    monkeypatch.setattr(database, "time", clock)
    monkeypatch.setattr(server.lab_learning, "time", clock)
    publish(teacher, 0, [STEP])
    answer(a, True)
    answer(a, True)
    assert not a.get(LABS).json()["reviews"][0]["ready"]
    assert not b.get(LABS).json()["reviews"]
    now[0] += DAY
    assert a.get(LABS).json()["reviews"][0]["ready"]
    answer(a, True)
    assert a.get(LABS).json()["reviews"][0]["days"] == 3
    now[0] += 3*DAY
    answer(a, False)
    assert a.get(LABS).json()["reviews"][0]["restart"]
    assert teacher.get(PLAN).json()["outcomes"][0]["intervals"] == [
        dict(days=1, tested=1, hits=1), dict(days=3, tested=1, hits=0)]
    publish(teacher, 1, [STEP])
    assert teacher.get(PLAN).json()["outcomes"][0]["intervals"] == []


def test_draft_does_not_silently_assign_keyword_matches(clients, monkeypatch):
    teacher, *_ = clients
    assert teacher.get(PLAN + "/draft").json() == {"generation_mode": "rules", "experiments": []}
    course = server.store.get_course("course_demo")
    lesson = course.all_sessions()[0]
    lesson.core_concept = "波速"
    monkeypatch.setattr(server.store, "get_course", lambda cid: course)
    item, = teacher.get(PLAN + "/draft").json()["experiments"]
    assert "独立练习" in item["basis"] and item["steps"][0]["kind"] == "wave"
    assert "concept" not in teacher.post(LABS, json={"kind": "wave"}).json()
