from datetime import date, datetime, time, timedelta

import pytest
from fastapi.testclient import TestClient

from src.content.recall import schedule

HOME = "/api/v1/courses/course_demo"
GRADE = "/api/v1/grade"
ITEM = dict(course_id="course_demo", session_id="sess_1", exercise_id="ex_demo_1")
START = date(2026, 1, 1)


def event(day, correct=True, assisted=False, version="v"):
    ts = datetime.combine(START + timedelta(days=day), time(12)).timestamp()
    return dict(id=day, ts=ts, correct=correct, assisted=assisted, response_id=f"practice:{version}:{day}")


def test_spacing_and_completion():
    events = [event(0)]
    for day, gap in [(1, 3), (4, 7), (11, 14), (25, 30), (55, None)]:
        today = START + timedelta(days=day)
        assert schedule(events, "v", today)["ready"]
        events.append(event(day))
        state = schedule(events, "v", today)
        if gap:
            assert state["due"] == (today + timedelta(days=gap)).isoformat()
            assert state["review_id"] is None
        else:
            assert state is None


def test_reset_early_and_changed_question():
    events = [event(0), event(1), event(2)]
    today = START + timedelta(days=2)
    assert schedule(events, "v", today)["step"] == 1
    assert schedule(events, "new", today) is None
    for result in [event(2, False), event(2, assisted=True)]:
        card = schedule(events + [result], "v", today)
        assert card["weak"] and card["review_id"] and card["step"] == 0
        assert card["due"] == "2026-01-04"


@pytest.fixture
def api(monkeypatch, tmp_path):
    import server.app as server
    monkeypatch.setattr(server, "OUTPUT_ROOT", str(tmp_path))
    return TestClient(server.app)


def test_review_isolation_and_replay(api):
    other = TestClient(api.app)
    url = HOME + "/recall"
    assert api.get(url).json()["cards"] == []
    ex = api.get(HOME + "/sessions/sess_1/exercises").json()["exercises"][0]
    assert not {"answer", "correct_index", "accepted", "explanation"}.intersection(ex)
    assert api.post(GRADE, json=dict(ITEM, answer_index=999)).status_code == 400
    for _ in range(2):
        assert not api.post(GRADE, json=dict(ITEM, answer_index=0)).json()["correct"]
    card, = api.get(url).json()["cards"]
    assert card["weak"] and card["misses"] == 1
    review = dict(ITEM, answer_index=1, review_id=card["review_id"])
    assert other.get(url).json()["cards"] == []
    assert other.post(GRADE, json=review).status_code == 409
    assert api.post(GRADE, json=review).json()["correct"]
    assert api.post(GRADE, json=review).status_code == 409
    card, = api.get(url).json()["cards"]
    assert not card["weak"] and not card["review_id"] and card["step"] == 0


def test_failed_review_available_next_day(api):
    import server.app as server
    url = HOME + "/recall"
    api.get(url)
    api.post(GRADE, json=dict(ITEM, answer_index=0))
    card, = api.get(url).json()["cards"]
    assert api.post(GRADE, json=dict(ITEM, answer_index=0, review_id=card["review_id"])).is_success
    assert not api.get(url).json()["cards"][0]["review_id"]
    server.get_db(server.OUTPUT_ROOT)._exec("UPDATE learner_events_v2 SET ts=ts-172800")
    plan = api.get(url).json()
    assert plan["due"] == 1 and plan["cards"][0]["review_id"] != card["review_id"]


def test_unavailable_storage_does_not_claim_success(api, monkeypatch):
    def failed(*args, **kwargs):
        raise OSError("disk unavailable")

    monkeypatch.setattr("src.content.mastery.record", failed)
    assert api.post(GRADE, json=dict(ITEM, answer_index=1)).status_code == 503
