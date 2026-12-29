"""Versioned course assignments and paired first/second attempt observations."""
from collections import defaultdict

from pydantic import BaseModel, Field, model_validator

from src.content.lab_learning import outcomes
from src.protocol.session import LabTopic


class Step(BaseModel, extra="forbid"):
    kind: LabTopic
    inverse: bool
    instruction: str = Field(default="", max_length=120)


class Publication(BaseModel, extra="forbid"):
    revision: int = Field(ge=0, le=2147483647)
    steps: list[Step] = Field(max_length=14)

    @model_validator(mode="after")
    def unique_steps(self):
        if len({(s.kind, s.inverse) for s in self.steps}) != len(self.steps):
            raise ValueError("同一主题和方向只能安排一次")
        return self


def key(item):
    return item["kind"], bool(item["inverse"])


def student(db, course, learner):
    plan = db.lab_plan(course)
    attempts = defaultdict(list)
    for row in db.lab_observations(course, plan, learner):
        attempts[key(row)].append(bool(row["correct"]))
    steps = []
    for step in plan["steps"]:
        results = attempts[key(step)]
        steps.append(dict(**step, count=len(results), latest=results[-1] if results else None))
    return dict(revision=plan["revision"], steps=steps)


def report(db, course, plan):
    # Compare like with like. Exclude learners with just one answer from BOTH paired rates.
    groups = defaultdict(lambda: defaultdict(list))
    records = defaultdict(list)
    for row in db.lab_observations(course, plan):
        records[key(row)].append(row)
        group = groups[key(row)][row["learner_id"]]
        if len(group) < 2:
            group.append(bool(row["correct"]))
    steps = []
    for step in plan["steps"]:
        group = groups[key(step)]
        pairs = [values for values in group.values() if len(values) == 2]
        steps.append(dict(**step, started=len(group), paired=len(pairs),
                          initial=sum(a for a, _ in pairs), retest=sum(b for _, b in pairs),
                          recovered=sum(not a and b for a, b in pairs),
                          regressed=sum(a and not b for a, b in pairs)))
    return dict(revision=plan["revision"], steps=steps,
                outcomes=[outcomes(records[key(step)]) for step in plan["steps"]])
