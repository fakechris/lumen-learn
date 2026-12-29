import pytest
from fastapi.testclient import TestClient

from src.content import lab_quiz
from src.protocol.session import WidgetSpec

URL = "/api/v1/courses/course_demo/labs"
CASES = [
    (dict(kind="ohm", voltage=6, resistance=12), "0.5", "12"),
    (dict(kind="perimeter", perimeter=14, width=3), "12", "3"),
    (dict(kind="map_scale", distance=3, denominator=200000), "6", "200000"),
    (dict(kind="solution", mass=130, percent=7), "9.1", "7"),
    (dict(kind="sales", price=12, quantity=8), "96", "8"),
    (dict(kind="wave", frequency=5, wavelength=7), "35", "7"),
    (dict(kind="binary", number=13), "13", "00001101"),
]


@pytest.fixture
def clients(monkeypatch, tmp_path):
    import server.app as server
    monkeypatch.setattr(server, "OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LUMEN_STUDENT_ONLY", "1")
    return TestClient(server.app), TestClient(server.app)


@pytest.mark.parametrize("config,forward,backward", CASES)
@pytest.mark.parametrize("inverse", [False, True])
def test_lab_lifecycle(clients, monkeypatch, config, forward, backward, inverse):
    a, b = clients
    monkeypatch.setattr(lab_quiz, "sample", lambda kind, previous: config)
    request = dict(kind=config["kind"], inverse=inverse)
    item = a.post(URL, json=request).json()
    assert set(item) == {"kind", "inverse", "id", "question", "labels"}
    assert a.post(URL, json=request).json() == item
    assert a.get(URL).json()["items"] == [dict(**request, id=item["id"], correct=None)]
    answer = f"/api/v1/labs/{item['id']}/answer"
    detail = answer.removesuffix("/answer")
    assert b.get(detail).status_code == 404
    assert a.get(detail).json() == item
    value = backward if inverse else forward
    assert b.post(answer, json={"value": value}).status_code == 404
    assert a.post(answer, json={"value": "NaN"}).status_code == 400
    assert a.get(URL).json()["items"] == [dict(**request, id=item["id"], correct=None)]
    result = a.post(answer, json={"value": value}).json()
    assert result["correct"] and result["answer"] == value
    assert result["explanation"] and 'id="reset"' in result["html"]
    assert a.post(answer, json={"value": "0"}).json() == result
    assert a.get(URL).json()["items"] == [dict(**request, id=item["id"], correct=True)]
    assert a.get(detail).json() == result
    assert not b.get(URL).json()["items"]


def test_incorrect_attempt_is_final(clients):
    a, _ = clients
    params = dict(kind="binary", inverse=True)
    item = a.post(URL, json=params).json()
    path = f"/api/v1/labs/{item['id']}/answer"
    assert a.post(path, json={"value": "101"}).status_code == 400
    result = a.post(path, json={"value": "00000000", "correct": True}).json()
    assert not result["correct"]
    assert a.post(path, json={"value": result["answer"]}).json() == result
    retry = a.post(URL, json=params).json()
    assert retry["id"] != item["id"] and retry["labels"] != item["labels"]


@pytest.mark.parametrize("kind", lab_quiz.TOPICS)
def test_generated_parameters(kind):
    last = None
    for _ in range(100):
        config = lab_quiz.sample(kind, last)
        assert last != config
        WidgetSpec(kind="explorable", lab=config)
        if kind == "ohm":
            assert config["voltage"] * 1000 % config["resistance"] == 0
        last = config


def linked_course(monkeypatch):
    import server.app as server
    course = server.store.get_course("course_demo")
    lesson = course.all_sessions()[0]
    lesson.core_concept = "位权"
    lesson.lab_topics = ["binary"]
    monkeypatch.setattr(server.store, "get_course", lambda cid: course if cid == course.course_id else None)
    return course


def test_linked_mistake_and_new_parameters(clients, monkeypatch):
    a, b = clients
    linked_course(monkeypatch)
    params = dict(kind="binary", inverse=True, session_id="forged")
    first = a.post(URL, json=params).json()
    assert first["concept"] == "位权"
    root = URL.removesuffix("/labs")
    path = f"/api/v1/labs/{first['id']}/answer"
    a.post(path, json={"value": "00000000"})
    a.post(path, json={"value": "11111111"})
    report = a.get(root + "/study").json()
    assert report["path"][0]["level"] == "novice" and report["path"][0]["lab_gaps"] == 1
    assert report["labs"][0]["sid"] == "sess_1"
    assert "实验待纠正" in a.post(root + "/sprint", json={"minutes": 5}).json()["lessons"][0]["reason"]
    row = a.get(root + "/mastery").json()["mastery"][0]
    assert row["events"] == 1 and row["scores"]["application"] == 0
    assert b.get(root + "/study").json()["labs"] == []
    assert b.get(root + "/mastery").json()["mastery"] == []
    retry = a.post(URL, json=params).json()
    assert retry["labels"] != first["labels"]
    assert a.get(root + "/study").json()["path"][0]["lab_gaps"] == 1
    for _ in range(2):
        a.post(f"/api/v1/labs/{retry['id']}/answer", json={"value": f"{int(retry['labels'][0]):08b}"})
    report = a.get(root + "/study").json()
    assert report["path"][0]["level"] == "standard" and report["path"][0]["lab_gaps"] == 0
    assert report["labs"][0]["mistake"] == first["id"]
    assert report["labs"][0]["attempts"] == 2 and report["labs"][0]["hits"] == 1
    row = a.get(root + "/mastery").json()["mastery"][0]
    assert row["events"] == 2 and row["scores"]["application"] == 18
    assert row["scores"]["comprehension"] == 4 and row["wrong_streak"] == 0


def test_changed_concept_cannot_gain_credit(clients, monkeypatch):
    a, _ = clients
    course = linked_course(monkeypatch)
    item = a.post(URL, json=dict(kind="binary")).json()
    course.all_sessions()[0].core_concept = "新知识点"
    value = str(int(item["labels"][1], 2))
    result = a.post(f"/api/v1/labs/{item['id']}/answer", json={"value": value}).json()
    assert result["correct"]
    assert not a.get(URL.removesuffix("/labs") + "/mastery").json()["mastery"]


def test_ambiguous_widgets_and_explicit_override(monkeypatch):
    import server.app as server
    course = linked_course(monkeypatch)
    lesson = course.all_sessions()[0]
    script = server.store.get_script(course.course_id, lesson.session_id)
    script.steps[0].widget = WidgetSpec(kind="explorable", lab=CASES[0][0])
    monkeypatch.setattr(server.store, "get_script", lambda *args: script)
    assert "ohm" in lab_quiz.bindings(course, server.store)
    course.chapters[0].sessions.append(lesson.model_copy(update={"session_id": "other"}))
    assert not lab_quiz.bindings(course, server.store)
    lesson.lab_topics = ["binary", "ohm"]
    assert set(lab_quiz.bindings(course, server.store)) == {"ohm"}


def test_independent_mistake_survives_history_limit(clients):
    a, _ = clients
    for kind in ["binary"] + ["ohm"] * 9:
        item = a.post(URL, json={"kind": kind}).json()
        a.post(f"/api/v1/labs/{item['id']}/answer", json={"value": "0"})
    root = URL.removesuffix("/labs")
    assert len(a.get(URL).json()["items"]) == 8
    report = a.get(root + "/study").json()
    assert [r["kind"] for r in report["labs"]] == ["ohm", "binary"]
    assert not report["path"][0]["lab_gaps"]
    assert not a.get(root + "/mastery").json()["mastery"]


def test_linking_after_independent_practice_keeps_one_correction_track(clients, monkeypatch):
    a, _ = clients
    first = a.post(URL, json={"kind": "binary"}).json()
    a.post(f"/api/v1/labs/{first['id']}/answer", json={"value": "0"})
    linked_course(monkeypatch)
    second = a.post(URL, json={"kind": "binary"}).json()
    value = str(int(second["labels"][1], 2))
    a.post(f"/api/v1/labs/{second['id']}/answer", json={"value": value})
    root = URL.removesuffix("/labs")
    labs = a.get(root + "/study").json()["labs"]
    assert len(labs) == 1 and labs[0]["correct"] and labs[0]["mistake"] == first["id"]
    assert labs[0]["attempts"] == 2
    assert a.get(root + "/mastery").json()["mastery"][0]["events"] == 1
