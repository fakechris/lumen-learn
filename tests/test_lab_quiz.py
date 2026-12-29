import pytest
from fastapi.testclient import TestClient

from src.content import lab_quiz
from src.protocol.session import WidgetSpec

URL = "/api/v1/courses/course_demo/labs"
CASES = [
    (dict(kind="ohm", voltage=6, resistance=12), "0.5", "12"),
    (dict(kind="perimeter", perimeter=14, width=3), "12", "3"),
    (dict(kind="map_scale", distance=3, denominator=200000), "6", "200000"),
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
