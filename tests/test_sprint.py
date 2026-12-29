from itertools import combinations
from random import Random

from fastapi.testclient import TestClient

from src.content.sprint import select_tasks


def task(sid, minutes, value, *needs):
    return dict(sid=sid, minutes=minutes, value=value, needs=list(needs))


def test_pick_with_dependencies_and_cycles():
    tasks = [task("later", 3, 10, "intro"), task("solo", 4, 4), task("intro", 2, 1),
             task("cycle", 1, 99, "cycle"), task("missing", 1, 99, "unknown")]
    picks, blocked = select_tasks(tasks, 5)
    assert blocked == {"cycle", "missing"}
    assert [t["sid"] for t in picks] == ["intro", "later"]
    assert select_tasks(tasks, 1)[0] == []


def test_small_plans_match_exhaustive_search():
    rng = Random(31)
    for _ in range(50):
        tasks = [task(i, rng.randint(1, 9), rng.randint(1, 9),
                      *[j for j in range(i) if rng.random() < .25]) for i in range(7)]
        rng.shuffle(tasks)
        budget = rng.randint(2, 25)
        choices, _ = select_tasks(tasks, budget)
        assert sum(t["minutes"] for t in choices) <= budget
        for i, t in enumerate(choices):
            assert set(t["needs"]) <= {x["sid"] for x in choices[:i]}
        best = max(sum(t["value"] for t in cand)
                   for n in range(8) for cand in combinations(tasks, n)
                   if sum(t["minutes"] for t in cand) <= budget
                   and all(set(t["needs"]) <= {x["sid"] for x in cand} for t in cand))
        assert sum(t["value"] for t in choices) == best


def test_student_short_sprint(tmp_path, monkeypatch):
    import server.app as server
    monkeypatch.setattr(server, "OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LUMEN_STUDENT_ONLY", "1")
    client = TestClient(server.app)
    url = "/api/v1/courses/course_demo/sprint"
    assert client.post(url, json={"minutes": 0}).status_code == 422
    assert client.post(url, json={"minutes": 5, "frequencies":{"sess_1": -1}}).status_code == 400
    plan = client.post(url, json={"minutes": 5, "frequencies":{"sess_1": 4}}).json()
    assert "4 次" in plan["lessons"][0]["reason"]
    assert plan["spent"] <= 5 and "correct_index" not in plan["checks"][0]
    client.post("/api/v1/grade", json=dict(course_id="course_demo", session_id="sess_1",
                                             exercise_id="ex_demo_1", answer_index=0))
    plan = client.post(url, json={"minutes": 5}).json()
    assert plan["checks"][0]["review_id"]
