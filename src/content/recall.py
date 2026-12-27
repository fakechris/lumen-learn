"""Course review queue rebuilt from graded exercise events, in server-local days."""
from collections import defaultdict
from datetime import date, timedelta

from src.protocol.session import stable_id

REVIEW_KINDS = ("single_choice", "fill_blank", "interactive")
GAPS = (1, 3, 7, 14, 30)


def item_version(course_id, session_id, ex):
    # An exercise ID can be reused in a different session or a later revision.
    return stable_id("item", course_id, session_id, ex.model_dump_json(), length=24)


def schedule(events, version, today):
    """Ignore retries and don't advance an interval for an early practice."""
    due, step, weak, misses, last, reviewed = None, 0, False, 0, None, None
    for event in events:
        rid = event.get("response_id") or ""
        if rid.startswith(("practice:", "recall:")) and rid.split(":")[1] != version:
            continue
        if event["correct"] is None:
            continue
        day = date.fromtimestamp(event["ts"])
        if rid.startswith("recall:"):
            reviewed = day
        weak = not event["correct"] or bool(event["assisted"])
        misses += int(not event["correct"])
        if weak or last is None:
            step = 0
            due = day + timedelta(days=1)
        elif due and day >= due:
            step += 1
            due = day + timedelta(days=GAPS[step]) if step < len(GAPS) else None
        last = event
    if not last or not due:
        return None
    ready = due <= today
    return dict(event_id=last["id"], due=due.isoformat(), ready=ready, weak=weak, misses=misses, step=step,
                reason="上次答错" if not last["correct"] else "上次使用提示" if weak else "独立答对",
                last_day=date.fromtimestamp(last["ts"]).isoformat(),
                review_id=f"recall:{version}:{last['id']}" if ready or (weak and reviewed != today) else None)


def queue(db, store, course, learner, today=None):
    today = today or date.today()
    grouped = defaultdict(list)
    for event in db.exercise_events(course.course_id, learner):
        grouped[event["session_id"], event["exercise_id"]].append(event)
    sessions = {key[0] for key in grouped}
    cards = []
    for outline in course.all_sessions():
        sid = outline.session_id
        if sid not in sessions:
            continue
        session = store.get_session(course.course_id, sid)
        if not session:
            continue
        for ex in session.exercises:
            events = grouped.get((sid, ex.exercise_id))
            if not events or ex.kind not in REVIEW_KINDS:
                continue
            state = schedule(events, item_version(course.course_id, sid, ex), today)
            if state:
                cards.append(dict(**state, session_id=sid, title=outline.title,
                                  exercise_id=ex.exercise_id, stem=ex.stem))
    cards.sort(key=lambda c: (not c["ready"], not c["weak"], c["due"], -c["misses"]))
    return dict(today=today.isoformat(), cards=cards, due=sum(c["ready"] for c in cards),
                weak=sum(c["weak"] for c in cards))
