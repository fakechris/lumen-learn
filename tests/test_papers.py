from fastapi.testclient import TestClient

URL = "/api/v1/courses/course_demo/papers/analyze"


def test_match_only_known_unique_sessions(monkeypatch):
    import server.app as server

    class Model:
        async def complete(self, system, user, **kwargs):
            assert "sess_1" in user and "题一" in user
            return """{"matches":[{"index":0,"session_id":"sess_1"},
                        {"index":1,"session_id":"invented"},
                        {"index":2,"session_id":"sess_1"},{"index":2,"session_id":"sess_1"},
                        {"index":12,"session_id":"sess_1"}]}"""

    monkeypatch.setattr(server, "llm", Model())
    res = TestClient(server.app).post(URL, json={"questions": ["题一", "题二", "题三", "题四"]})
    assert res.json() == {"sessions": ["sess_1", None, None, None]}


def test_invalid_input_and_unavailable_model(monkeypatch):
    import server.app as server
    client = TestClient(server.app)
    monkeypatch.setattr(server, "llm", None)
    for questions, status in [([], 422), (["题"] * 61, 422), ([" "], 400),
                              (["题" * 501], 400), (["题"], 503)]:
        assert client.post(URL, json={"questions": questions}).status_code == status

    class BrokenModel:
        async def complete(self, *args, **kwargs):
            return "{}"

    monkeypatch.setattr(server, "llm", BrokenModel())
    assert client.post(URL, json={"questions": ["题"]}).status_code == 502
