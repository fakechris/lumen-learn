"""Course-grounded experiment drafts, transfer prompts and elapsed-time review."""
from collections import defaultdict
import json
import time

from src.content import lab_quiz
from src.content.recall import GAPS
from src.content.widget_generator import render_lab
from src.protocol.session import WidgetSpec

KEYWORDS = {
    "binary": ("二进制", "位权"), "ohm": ("欧姆定律",),
    "perimeter": ("矩形面积", "长方形面积", "固定周长"),
    "map_scale": ("地图比例尺", "比例尺"), "solution": ("溶质质量分数", "溶液质量分数"),
    "wave": ("波速", "波长与频率"), "sales": ("销售额", "单价与数量"),
}
PROMPTS = {
    "binary": ("从右边最低位开始，找出亮起的位权。", "预留八个位置，检查前导零。"),
    "ohm": ("先辨认电源和电阻的单位。", "找出图中电流和电压，检查所求量的单位。"),
    "perimeter": ("辨认长和宽，注意面积的单位。", "想一想矩形的半周长包含哪两条边。"),
    "map_scale": ("留意图上与实地距离的单位。", "先把图上距离与实地距离换成同一单位。"),
    "solution": ("区分溶质质量和溶液总质量。", "留意分母应是溶液质量还是溶剂质量。"),
    "wave": ("从相邻波峰辨认一个完整波长。", "区分每秒振动次数和每秒传播距离。"),
    "sales": ("区分每件价格和总金额。", "检查所求量的单位是件还是元。"),
}
DAY = 86400


def draft(course, store):
    linked = lab_quiz.bindings(course, store)
    assigned = {kind: json.loads(value)["sid"] for kind, value in linked.items()}
    result = []
    seen = set()
    for chapter in course.chapters:
        for lesson in chapter.sessions:
            for kind, terms in KEYWORDS.items():
                hit = next((t for t in terms if t in lesson.core_concept or t in lesson.title), None)
                matches = assigned[kind] == lesson.session_id if kind in assigned else bool(hit)
                if kind in seen or not matches:
                    continue
                seen.add(kind)
                config = lab_quiz.sample(kind)
                widget = WidgetSpec(kind="explorable", lab=config)
                steps = []
                for inverse in (False, True):
                    labels, question, _, explanation = lab_quiz.task(config, inverse)
                    steps.append(dict(kind=kind, inverse=inverse, labels=labels, question=question,
                                      explanation=explanation, instruction=PROMPTS[kind][int(inverse)]))
                result.append(dict(chapter=chapter.title, lesson=lesson.title, sid=lesson.session_id,
                                   basis="课程已关联" if kind in assigned else f"关键词「{hit}」· 独立练习",
                                   steps=steps, html=render_lab(widget)))
    return dict(generation_mode="rules", experiments=result)


def retention(rows):
    """Only a newly issued question after a full interval tests delayed recall."""
    stage, due, observations = 0, None, []
    for row in rows:
        answered = row["answered_at"]
        if answered is None or row["issued_at"] is None:
            continue
        passed = bool(row["correct"])
        if due is not None and row["issued_at"] >= due:
            observations.append((GAPS[stage], passed))
            if passed:
                stage += 1
        if not passed:
            stage = 0
        # Every exposure restarts the delay, including an early practice answer.
        due = answered + GAPS[stage] * DAY if passed and stage < len(GAPS) else None
    return stage, due, observations


def pathways(db, course, store, learner, now=None):
    now = time.time() if now is None else now
    rows = db.lab_timeline(learner, course.course_id)
    if not rows:
        return dict(reviews=[], bridges=[])
    bindings = lab_quiz.bindings(course, store)
    histories = defaultdict(list)
    pending = set()
    for row in rows:
        k = row["kind"], bool(row["inverse"])
        if row["correct"] is None:
            pending.add(k)
        elif row["binding"] == bindings.get(row["kind"]):
            histories[k].append(row)
    reviews = []
    for (kind, inverse), history in histories.items():
        stage, due, observations = retention(history)
        if due is None and not observations:
            continue
        reviews.append(dict(kind=kind, inverse=inverse, due=due, ready=due is not None and due <= now,
                            restart=due is None and stage == 0, days=GAPS[stage] if due else None,
                            tested=len(observations),
                            hits=sum(passed for _, passed in observations), pending=(kind, inverse) in pending))
    reviews.sort(key=lambda item: item["due"] or float("inf"))
    chapters = {s.session_id: (i, ch.title) for i, ch in enumerate(course.chapters) for s in ch.sessions}
    targets = {k: chapters[json.loads(v)["sid"]] for k, v in bindings.items() if k in lab_quiz.RELATIONS}
    bridges = []
    for target, (index, title) in targets.items():
        previous = histories.get((target, True))
        if (target, True) in pending or (previous and previous[-1]["correct"]):
            continue
        sources = [histories[k, False][-1] for k, (i, _) in targets.items()
                   if i != index and histories.get((k, False)) and histories[k, False][-1]["correct"]]
        if sources:
            source = max(sources, key=lambda row: row["id"])
            bridges.append(dict(source_id=source["id"], source=source["kind"], kind=target,
                                origin=targets[source["kind"]][1], destination=title))
    return dict(reviews=reviews, bridges=bridges)


def outcomes(rows):
    """First delayed observation per learner and interval, scoped to the selected version."""
    histories = defaultdict(list)
    transfers = {}
    for row in rows:
        histories[row["learner_id"], row["binding"]].append(row)
        if row["bridge"]:
            transfers.setdefault(row["learner_id"], bool(row["correct"]))
    buckets = defaultdict(dict)
    for (learner, _), history in histories.items():
        for days, passed in retention(history)[2]:
            buckets[days].setdefault(learner, passed)
    return dict(intervals=[dict(days=d, tested=len(group), hits=sum(group.values()))
                           for d, group in sorted(buckets.items())],
                transfers=len(transfers), passed=sum(transfers.values()))
