import json
from pathlib import Path
import shutil

import pytest
from fastapi.testclient import TestClient

import server.app as server
from src.content.store import CourseStore
from src.content.watch import Unit, transcript

DOC = dict(paragraphs=[dict(id=1, speaker="A", sentences=[
    dict(id="line", text="change", words=[dict(text="a", start=1.25, end=2),
                                         dict(text="b", start=2, end=3.75)])])],
           translations={"zh": {"line": {"text": "变化"}}})
ROOT = "/api/v1/courses/course_demo"


def test_pod_timing_translation_and_bad_cues():
    cue, = transcript(dict(transcript=DOC))
    assert (cue.start, cue.end, cue.speaker, cue.translation) == (1.25, 3.75, "A", "变化")
    for value in [[], [{"start": 3, "end": 1, "text": "bad"}],
                  [{"start": 1, "end": float("inf"), "text": "bad"}]]:
        with pytest.raises(ValueError):
            transcript(value)


def test_source_units_only_describe_original_material():
    reading = [{"title": "A", "text": "Excerpt"}]
    unit = Unit(sid="sess_1", start=0, page=4, reading=reading, follow=False)
    assert unit.page == 4 and not unit.follow and unit.reading[0].text == "Excerpt"
    with pytest.raises(ValueError):
        Unit(sid="sess_1", start=0, page=0)


def test_watch_student_identity_and_course_scope(tmp_path, monkeypatch):
    folder = tmp_path / "course_demo"
    shutil.copytree(Path("examples/courses/course_demo"), folder)
    monkeypatch.setattr(server, "OUTPUT_ROOT", str(tmp_path / "state"))
    monkeypatch.setattr(server, "store", CourseStore([str(tmp_path)]))
    monkeypatch.setenv("LUMEN_STUDENT_ONLY", "1")
    a, b = TestClient(server.app), TestClient(server.app)
    assert not a.get(ROOT).json()["has_video_class"]
    unit = dict(sid="sess_1", start=1, lead="read", board="x", explanation="test", challenge="try", check="check")
    source = dict(title="test", url="https://example.org/", format="video", credit="example",
                  track="pod.json", units=[unit])
    (folder/"pod.json").write_text(json.dumps(DOC))
    manifest = folder/"watch.json"
    manifest.write_text(json.dumps({"sources": [source]}))
    assert a.get(ROOT).json()["has_video_class"]
    # Old manifests remain readable without serving a second lesson or its answers.
    served, = a.get(ROOT+"/watch").json()["sources"]
    assert served["cues"][0]["translation"] == "变化"
    assert served["units"] == [dict(sid="sess_1", start=1, follow=True, reading=[], page=1)]
    note = dict(sid="sess_1", position=1.5, note="private")
    assert a.put(ROOT+"/watch", json=note).is_success
    assert a.get(ROOT+"/watch").json()["notes"] == [note]
    assert not b.get(ROOT+"/watch").json()["notes"]
    assert a.put(ROOT+"/watch", json={**note, "sid": "missing"}).status_code == 404
    assert a.put(ROOT+"/watch", json={**note, "position": -1}).status_code == 422
    assert a.get(ROOT+"/watch/paper").status_code == 404
    (folder/"reading.pdf").symlink_to(folder/"pod.json")
    assert a.get(ROOT+"/watch/paper").status_code == 404
    for bad in [{**source, "track": "../pod.json"}, {**source, "units": [unit,unit]}]:
        manifest.write_text(json.dumps({"sources":[bad]}))
        assert a.get(ROOT+"/watch").status_code == 422
