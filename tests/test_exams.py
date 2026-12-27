import pytest
from fastapi.testclient import TestClient


def test_pdf_text_and_limits():
    pdf = pytest.importorskip("pymupdf")
    from src.content.exams import extract_paper
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 50), "Title\n1. First?\n3.14 plus one\n2) Second?")
        assert extract_paper(doc.tobytes()) == ["1. First? 3.14 plus one", "2) Second?"]
        doc.new_page()
        with pytest.raises(ValueError):
            extract_paper(doc.tobytes())
    with pytest.raises(ValueError):
        extract_paper(b"bad")


def test_mock_exam(monkeypatch, tmp_path):
    import server.app as server
    monkeypatch.setattr(server, "OUTPUT_ROOT", str(tmp_path))
    a,b = TestClient(server.app), TestClient(server.app)
    url = "/api/v1/courses/course_demo/exam"
    assert a.post(url, json=dict(count=3, sessions=["missing"])).status_code == 422
    a.post("/api/v1/grade", json=dict(course_id="course_demo", session_id="sess_1",
                                      exercise_id="ex_demo_1", answer_index=0))
    exam = a.post(url, json=dict(count=5)).json()
    q, = exam["items"]
    assert q["reason"] == "薄弱题"
    assert not set(q).intersection({"answer", "correct_index", "explanation"})
    submit = "/api/v1/exams/" + exam["ref"] + "/submit"
    assert b.post(submit, json=dict(choices=[1])).status_code == 404
    assert a.post(submit, json=dict(choices=[9])).status_code == 400
    assert a.post(submit, json=dict(choices=[1])).json()["score"] == 1
    assert a.post(submit, json=dict(choices=[0])).json()["score"] == 1
