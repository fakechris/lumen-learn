"""Normalize course video timelines. Time is in seconds, as in Lumen Pod."""
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class Cue(BaseModel, allow_inf_nan=False):
    start: float = Field(ge=0)
    end: float = Field(gt=0)
    text: str = Field(min_length=1)
    translation: str = ""
    speaker: str = ""

    @model_validator(mode="after")
    def valid_span(self):
        if self.end <= self.start:
            raise ValueError("empty cue")
        return self


def transcript(doc, language="zh"):
    """Accept a Pod episode, standalone Transcript, or a timed list of course annotations."""
    if isinstance(doc, list):
        rows = [Cue.model_validate(row) for row in doc]
    else:
        doc = doc.get("transcript", doc)
        translations = doc.get("translations", {}).get(language, {})
        rows = []
        for paragraph in doc["paragraphs"]:
            for sentence in paragraph["sentences"]:
                words = sentence["words"]
                if not words:
                    continue
                rows.append(Cue(start=words[0]["start"], end=words[-1]["end"],
                                speaker=paragraph.get("speaker") or "", text=sentence["text"],
                                translation=translations.get(sentence["id"], {}).get("text", "")))
    if not rows:
        raise ValueError("no timed text")
    return sorted(rows, key=lambda c: c.start)


class Reading(BaseModel):
    title: str
    text: str
    image: str = Field(default="", pattern=r"^(?:data:image/(?:png|svg\+xml);base64,[A-Za-z0-9+/=]+)?$")


class Unit(BaseModel, allow_inf_nan=False):
    sid: str
    start: float = Field(ge=0)
    follow: bool = True
    lead: str
    explanation: str
    board: str
    challenge: str
    check: str
    reading: list[Reading] = Field(default_factory=list)
    lab: Literal["gradient", "counts", "attention", "memory"] | None = None


class Source(BaseModel):
    title: str
    url: str = Field(pattern=r"^https://")
    external_only: bool = False
    pdf: bool = False
    youtube: str = Field(default="", pattern=r"^(?:[a-zA-Z0-9_-]{11})?$")
    format: Literal["video", "paper", "audio"]
    credit: str
    track: str = Field(default="", pattern=r"^[a-zA-Z0-9_-]+\.json$|^$")
    language: str = "zh"
    units: list[Unit] = Field(min_length=1)


def load(root, course):
    folder = Path(root).resolve()
    sources = []
    seen = set()
    valid = {s.session_id for s in course.all_sessions()}
    for entry in json.loads((folder / "watch.json").read_text(encoding="utf8"))["sources"]:
        source = Source.model_validate(entry)
        for unit in source.units:
            if unit.sid not in valid or unit.sid in seen:
                raise ValueError("unrecognized or duplicate lesson")
            seen.add(unit.sid)
        data = source.model_dump(exclude={"track", "language"})
        data["cues"] = []
        if source.track:
            path = (folder / source.track).resolve()
            if path.parent != folder:
                raise ValueError("track outside course")
            doc = json.loads(path.read_text(encoding="utf8"))
            data["cues"] = [row.model_dump() for row in transcript(doc, source.language)]
        sources.append(data)
    if not sources:
        raise ValueError("empty course")
    return sources
