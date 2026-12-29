"""Build a bounded study plan from compiled lessons and learner-owned evidence."""
from collections import defaultdict
from math import ceil

from src.content.adaptive import prereq_sessions
from src.content.concept_map import load_map
from src.content.recall import REVIEW_KINDS, item_version, queue
from src.content.study import study_path
from src.content.lab_quiz import progress
from src.content.transfer import opportunities


def select_tasks(tasks, budget):
    """Track only prerequisites still needed by later lessons.

    Each state stores a score and selected indices. On unusually wide dependency
    graphs cap the frontier, sacrificing optimality, never feasibility.
    """
    pending = {t["sid"]: t for t in tasks}
    ordered, seen = [], set()
    while pending:
        available = [t for t in pending.values() if set(t["needs"]) <= seen]
        if not available:  # cycle or missing dependency
            break
        for t in available:
            ordered.append(t)
            seen.add(t["sid"])
            del pending[t["sid"]]
    last = {sid: i for i, t in enumerate(ordered) for sid in t["needs"]}
    states = {(0, frozenset()): (0, ())}
    for index, task in enumerate(ordered):
        new = {}
        needed = set(task["needs"])
        for (used, active), (score, picks) in states.items():
            remain = frozenset(x for x in active if last[x] > index)
            key = (used, remain)
            if key not in new or score > new[key][0]:
                new[key] = (score, picks)
            cost = used + task["minutes"]
            if cost > budget or not needed <= active:
                continue
            if task["sid"] in last:
                remain = remain.union([task["sid"]])
            key = (cost, remain)
            gain = score + task["value"]
            if key not in new or gain > new[key][0]:
                new[key] = (gain, picks + (index,))
        if len(new) > 4096:
            new = dict(sorted(new.items(), key=lambda p: -p[1][0])[:2048])
        states = new
    _, (_, picks) = max(states.items(), key=lambda p: (p[1][0], -p[0][0]))
    return [ordered[i] for i in picks], set(pending)


def sprint(course, store, db, learner, minutes, frequencies, can_generate=False):
    cid = course.course_id
    transfers = opportunities(db, store, course, learner)
    labs = progress(db, learner, course, store)
    rows = {r["sid"]: r for r in study_path(course, db.exercise_events(cid, learner), store, transfers, labs)}
    due_transfers = {}
    for t in transfers:
        if t["status"] != "ready":
            continue
        open_item = t["attempts"] and "answered" not in t["attempts"][-1]
        if can_generate or open_item:
            due_transfers[t["version"]] = t["event"]
    cmap = load_map(store._course_dir(cid))
    ready = {sid for sid, row in rows.items() if row["level"] == "fast"}
    cards = defaultdict(list)
    for c in queue(db, store, course, learner)["cards"]:
        cards[c["session_id"]].append(c)
    tasks, checks, deferred = [], [], []
    for lesson in course.all_sessions():
        sid = lesson.session_id
        row = rows[sid]
        session = store.get_session(cid, sid)
        if not session:
            deferred.append(dict(title=lesson.title, reason="课件不可用"))
            continue
        duration = max(1, ceil(session.total_duration_ms / 60000) or lesson.estimated_duration_min)
        needs = [p for p in prereq_sessions(course, cmap, sid) if p not in ready]
        due = sum(c["ready"] for c in cards[sid])
        freq = frequencies.get(sid, 0)
        weight = (1 if sid in ready else 3) + 5 * min(row["gaps"] + row["transfer_gaps"] + row["lab_gaps"], 3) + min(due, 3) + min(freq, 6)
        reasons = [row["reason"]]
        if due:
            reasons.append(f"{due} 道到期")
        if freq:
            reasons.append(f"试卷中出现 {freq} 次")
        tasks.append(dict(sid=sid, title=lesson.title, minutes=duration, needs=needs, value=weight,
                          reason=" · ".join(reasons)))
        by_id = {c["exercise_id"]: c for c in cards[sid]}
        for ex in session.exercises:
            if ex.kind not in REVIEW_KINDS or not ex.exercise_id:
                continue
            transfer_event = due_transfers.get(item_version(cid, sid, ex))
            if transfer_event:
                checks.append(dict(session_id=sid, title=lesson.title, minutes=2, transfer=transfer_event,
                                   reason="先做隔天新题，再看讲解", value=weight))
                continue
            card = by_id.get(ex.exercise_id, {})
            if card and not card["review_id"]:
                continue
            checks.append(dict(session_id=sid, exercise_id=ex.exercise_id, title=lesson.title,
                               stem=ex.stem, review_id=card.get("review_id"), minutes=2,
                               reason=card.get("reason", "独立自测"), value=weight + 10 * bool(card)))
    reserve = max(2 if due_transfers else 1, round(minutes / 5))
    lessons, blocked = select_tasks(tasks, minutes - reserve)
    chosen = {t["sid"] for t in lessons}
    spent = sum(t["minutes"] for t in lessons)
    checks.sort(key=lambda q: ("transfer" not in q, not q.get("review_id"),
                               q["session_id"] not in chosen, -q["value"]))
    # A diagnostic question can stand alone, even when a lecture doesn't fit.
    checks = checks[:min(10, (minutes - spent) // 2)]
    spent += 2 * len(checks)
    for t in tasks:
        if t["sid"] not in chosen:
            why = "先修依赖缺失或循环" if t["sid"] in blocked else (
                "先修内容未排入" if set(t["needs"]) - chosen else "本轮时间或优先级有限")
            deferred.append(dict(title=t["title"], minutes=t["minutes"], reason=why))
    return dict(minutes=minutes, spent=spent, lessons=lessons, checks=checks, deferred=deferred)
