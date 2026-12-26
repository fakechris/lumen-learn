"""
Simulated-student evaluation (SYSTEM_DESIGN §10.6) — the offline north star.

An LLM plays a student of a given persona (novice / standard / fast) and sits
through a session driven by the real SessionRuntime (same policy, gates and
remediation ladder as the browser client, silent TTS). Afterwards the student
takes a post-test drawn from the session's exercises; choice items are graded
exactly, fill-blanks by the tutor. Compare `--baseline` (one answer per gate,
no ladder, standard level) against the adaptive runtime.

  .venv/bin/python tools/sim_student.py course_3c34c4dd66 --sessions sess_2,sess_3 \\
      --personas novice,standard,fast [--baseline] [--interrupt] [--posttest 5]

Writes output/_eval/sim_<timestamp>.json and prints a table.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from typing import Any, Dict, List, Optional

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from src.content.posttest import get_posttest  # noqa: E402
from src.content.store import CourseStore  # noqa: E402
from src.llm.client import extract_json, make_client  # noqa: E402
from src.llm.usage import GLOBAL_LEDGER  # noqa: E402
from src.protocol.actions import ActionStepComplete, InterjectQuestion, InterjectResume, InterjectStart, QuestionAnswers, StartSession  # noqa: E402
from src.runtime.session_runtime import SessionRuntime  # noqa: E402
from src.runtime.tutor import LiveTutor  # noqa: E402
from src.tts.engine import SilentEngine  # noqa: E402

PERSONAS = {
    "novice": ("基础很差的学生", "你线性代数和微积分基础很弱，术语一多就晕；只根据课堂上刚讲过的内容作答，课堂没讲清楚的地方你会答错或瞎猜；"
               "你容易被'看起来像'的选项迷惑。"),
    "standard": ("普通学生", "你有一般的理科基础，认真听课，只根据课堂讲过的内容作答，讲清楚了就能答对，没讲清楚会犹豫。"),
    "fast": ("基础很强的学生", "你已经掌握了先修知识，理解很快，讨厌被拖慢；只根据课堂内容和你已有的先修知识作答，基本都能答对。"),
}

STUDENT_SYSTEM = """你在模拟一名{name}上一节白板课。{trait}
你会看到到目前为止老师讲过的话和板书，然后是老师的提问。像真实学生一样作答，不要扮演老师，不要解释题目。
只输出 JSON：{{"choice": 选项序号(从0开始), "confidence": 0~1, "confused": true/false, "question": "如果 confused 想问老师的一句话，否则空串"}}"""

OPEN_SYSTEM = """你在模拟一名{name}上一节白板课。{trait}
老师提了一个开放问题，用 1~2 句自己的话作答（真实学生的水平，不要超出课堂讲过的内容）。只输出 JSON：{{"answer": "..."}}"""

POSTTEST_SYSTEM = """你在模拟一名{name}，刚上完一节白板课，现在做课后测验。{trait}
只根据这节课你听到的内容作答。选择题输出 {{"choice": 序号}}；填空题输出 {{"answer": "填的内容"}}。只输出 JSON。"""


class SimTransport:
    def __init__(self):
        self.sent: List[dict] = []

    async def send(self, message) -> None:
        self.sent.append(message.model_dump(mode="json"))


class Student:
    def __init__(self, llm, persona: str, hurdle: str = ""):
        self.llm = llm
        self.name, self.trait = PERSONAS[persona]
        # the plan's cognitive hurdle becomes a held belief: a novice starts out wrong about it and only
        # changes their mind if the lesson actually dislodges it — this is what the lesson must achieve
        if hurdle and persona == "novice":
            self.trait += f"\n在上课前你坚信一个错误观念：{hurdle}。除非课堂明确纠正了它并让你信服，否则你会按这个观念作答。"
        elif hurdle and persona == "standard":
            self.trait += f"\n你对这一点半信半疑：{hurdle}。课堂讲清楚了你就会改过来。"
        self.persona = persona
        self.calls = 0

    def transcript(self, sent: List[dict]) -> str:
        lines = []
        for m in sent:
            if m["type"] == "speak":
                lines.append(f"老师：{m['spoken_text']}")
            elif m["type"] == "board":
                lines.append(f"板书[{m.get('title') or ''}]：{m['board_content']}")
        return "\n".join(lines[-40:])

    async def answer_choice(self, sent: List[dict], ask: dict) -> dict:
        self.calls += 1
        opts = "\n".join(f"{i}. {o['text']}" for i, o in enumerate(ask["options"]))
        user = f"课堂记录：\n{self.transcript(sent)}\n\n老师提问：{ask['question']}\n选项：\n{opts}"
        raw = await self.llm.complete(STUDENT_SYSTEM.format(name=self.name, trait=self.trait), user, json_mode=True,
                                      temperature=0.7, purpose="sim_student")
        data = extract_json(raw)
        try:
            choice = int(data.get("choice"))
        except (TypeError, ValueError):
            choice = 0
        return {"choice": max(0, min(len(ask["options"]) - 1, choice)), "confused": bool(data.get("confused")),
                "question": str(data.get("question") or "").strip()}

    async def answer_open(self, sent: List[dict], ask: dict) -> str:
        self.calls += 1
        user = f"课堂记录：\n{self.transcript(sent)}\n\n老师提问：{ask['question']}"
        raw = await self.llm.complete(OPEN_SYSTEM.format(name=self.name, trait=self.trait), user, json_mode=True,
                                      temperature=0.7, purpose="sim_student")
        answer = extract_json(raw).get("answer")
        if not isinstance(answer, str) or not answer.strip():
            raise ValueError("simulated student returned an empty open answer")
        return answer.strip()

    async def take_item(self, sent: Optional[List[dict]], item) -> int:
        """Answer one post-test item; `sent=None` is the cold pre-test (no lesson seen)."""
        self.calls += 1
        opts = "\n".join(f"{i}. {o}" for i, o in enumerate(item.options))
        record = self.transcript(sent) if sent else "（你还没有上这节课，只能凭已有知识作答）"
        user = f"课堂记录：\n{record}\n\n选择题：{item.stem}\n{opts}"
        raw = await self.llm.complete(POSTTEST_SYSTEM.format(name=self.name, trait=self.trait), user, json_mode=True,
                                      temperature=0.3, purpose="sim_posttest")
        try:
            return int(extract_json(raw).get("choice"))
        except (TypeError, ValueError):
            return -1


async def run_session(store: CourseStore, llm, course_id: str, session_id: str, persona: str, level: Optional[str],
                      baseline: bool, allow_interrupt: bool, posttest_n: int, live_dir: str,
                      regen_posttest: bool = False, posttest_forms=None, level_auto: bool = False) -> Dict[str, Any]:
    transport = SimTransport()
    course = store.get_course(course_id)
    outline = next((x for x in course.all_sessions() if x.session_id == session_id), None) if course else None
    student = Student(llm, persona, hurdle=(outline.cognitive_hurdle if outline else ""))
    rt = SessionRuntime(transport, store, LiveTutor(llm), SilentEngine(), live_dir, remediation=not baseline)
    mark = GLOBAL_LEDGER.mark()
    t0 = time.time()
    if posttest_forms is not None:
        # frozen parallel forms: pre-test = A, post-test = B twin (kills the re-test artifact)
        pre_items, post_items = posttest_forms
    else:
        # the same transfer items serve as pre-test (cold) and post-test → learning gain
        test = await get_posttest(store._course_dir(course_id), store.get_script(course_id, session_id), llm, n=posttest_n,
                                  hurdle=(outline.cognitive_hurdle if outline else ""), regen=regen_posttest)
        pre_items = post_items = test.items
    pre = []
    for it in pre_items:
        pre.append({"item_version": it.version() if hasattr(it, "version") else None,
                    "correct": await student.take_item(None, it) == it.correct_index})
    if level_auto and not baseline:
        level = await auto_diagnose(store, llm, student, course_id, session_id, live_dir)
    await rt.handle(StartSession(course_id=course_id, session_id=session_id, level=level))
    seen = 0
    gates: List[dict] = []
    gate_beats = {}
    try:
        compiled = store.get_session(course_id, session_id)
        beat_by_speak = {k.step_id: k.beat for k in (compiled.keypoints or [])}
        current = None
        for act in compiled.actions:  # a gate belongs to the speak step it follows (compiler emits speak…→ask)
            if act.type in ("speak", "tts_segment"):
                current = beat_by_speak.get(act.step_id)
            elif act.type == "ask":
                gate_beats[act.step_id] = current
    except Exception:  # noqa: BLE001 — beat tags are diagnostic sugar, never load-bearing
        pass
    interrupted = 0
    audio_ms = 0
    for _ in range(20000):
        await asyncio.sleep(0.01)
        for m in transport.sent[seen:]:
            seen += 1
            t = m["type"]
            if t in ("tts_segment", "board", "graph", "illustration", "generated_animation", "new_page"):
                if t == "tts_segment":
                    audio_ms += m.get("duration_ms") or 0
                await rt.handle(ActionStepComplete(step_id=m["step_id"]))
            elif t == "ask":
                if m.get("mode") == "open":
                    try:
                        text = await student.answer_open(transport.sent, m)
                    except Exception:
                        await rt.close()
                        raise
                    gates.append({"step": m["step_id"], "open": True, "answer": text[:60]})
                    await rt.handle(QuestionAnswers(step_id=m["step_id"], answer_text=text))
                else:
                    a = await student.answer_choice(transport.sent, m)
                    correct = m.get("correct_index") is not None and a["choice"] == m["correct_index"]
                    if not m.get("prediction"):
                        gates.append({"step": m["step_id"], "choice": a["choice"], "correct": correct,
                                      "confused": a["confused"], "beat": gate_beats.get(m["step_id"])})
                    if allow_interrupt and a["confused"] and a["question"] and interrupted < 1:
                        interrupted += 1
                        await rt.handle(InterjectStart(step_id=m["step_id"]))
                        await rt.handle(InterjectQuestion(text=a["question"]))
                        # wait for the detour to finish, acking its actions as they come
                        for _ in range(6000):
                            await asyncio.sleep(0.01)
                            for mm in transport.sent[seen:]:
                                seen += 1
                                if mm["type"] in ("tts_segment", "board", "graph", "illustration", "generated_animation", "new_page"):
                                    await rt.handle(ActionStepComplete(step_id=mm["step_id"]))
                            if any(mm["type"] == "interject_done" for mm in transport.sent):
                                break
                        await rt.handle(InterjectResume())
                    await rt.handle(QuestionAnswers(step_id=m["step_id"], answer_index=a["choice"]))
        failure = next((m for m in transport.sent if m["type"] == "error"), None)
        if failure:
            await rt.close()
            raise RuntimeError(f"simulation failed: {failure['message']}")
        if any(m["type"] == "response_complete" for m in transport.sent):
            break
    else:
        await rt.close()
        raise TimeoutError("simulation incomplete, no post-test recorded")
    boards = [m for m in transport.sent if m["type"] == "board"]
    variants = sum(1 for b in boards if str(b.get("title") or "").startswith(("换个讲法", "回到先修", "先修回顾")))
    level_msgs = [m for m in transport.sent if m["type"] == "level_update"]
    # post-test (transfer items, generated once per session and cached)
    results = []
    for it, was_right in zip(post_items, pre):
        ok = await student.take_item(transport.sent, it) == it.correct_index
        results.append({"kind": it.kind, "pre": bool(was_right["correct"]), "correct": bool(ok), "stem": it.stem[:50],
                        "item_version": it.version() if hasattr(it, "version") else None})
    usage = GLOBAL_LEDGER.summary(since=mark)["total"]
    choice_gates = [g for g in gates if not g.get("open")]
    return {
        "course_id": course_id, "session_id": session_id, "persona": persona,
        "mode": "baseline" if baseline else "adaptive", "level": level_msgs[-1]["level"] if level_msgs else level,
        "gates_total": len(gates), "gates_correct": sum(1 for g in choice_gates if g["correct"]),
        "gate_rate": round(sum(1 for g in choice_gates if g["correct"]) / len(choice_gates), 2) if choice_gates else None,
        "remediations": variants, "interruptions": interrupted,
        "posttest_n": len(results), "posttest_correct": sum(1 for r in results if r["correct"]),
        "pretest_correct": sum(1 for r in results if r["pre"]),
        "pretest_rate": round(sum(1 for r in results if r["pre"]) / len(results), 2) if results else None,
        "posttest_rate": round(sum(1 for r in results if r["correct"]) / len(results), 2) if results else None,
        "gain": round((sum(1 for r in results if r["correct"]) - sum(1 for r in results if r["pre"])) / len(results), 2) if results else None,
        "audio_min": round(audio_ms / 60000, 1), "wall_s": round(time.time() - t0, 1),
        "cost_usd": round(usage["cost_usd"], 4), "gates": gates, "posttest": results, "pretest": pre,
    }


async def auto_diagnose(store: CourseStore, llm, student: "Student", course_id: str, session_id: str,
                        run_root: str) -> Optional[str]:
    """The real entry path (server /entry → diagnosis quiz → evidence → level), replayed
    with the simulated student: prereq exercises answered cold, mastery evidence recorded
    into the run-isolated DB, then decide_level re-run on that evidence."""
    from src.content.adaptive import decide_level, diagnosis_questions, prereq_sessions
    from src.content.concept_map import load_map
    from src.content.mastery import record as record_evidence
    from src.obs.db import get_db

    db = get_db(run_root)
    course = store.get_course(course_id)
    cmap = load_map(store._course_dir(course_id) or "")
    prereqs = prereq_sessions(course, cmap, session_id) if course else []
    qs = [q for q in diagnosis_questions(store, course_id, prereqs) if q["kind"] == "single_choice"]
    if not qs:
        entry = decide_level(db, course_id, session_id, prereqs, None)
        return entry.level
    answers = []
    for q in qs:
        sess = store.get_session(course_id, q["session_id"])
        ex = next((e for e in (sess.exercises if sess else []) if e.exercise_id == q["exercise_id"]), None)
        if ex is None or ex.correct_index is None:
            continue
        a = await student.answer_choice([], {"question": q["stem"], "options": [{"text": o} for o in q["options"]]})
        answers.append(a["choice"] == ex.correct_index)
    accuracy = sum(answers) / len(answers) if answers else 0.0
    diagnosis = {"accuracy": accuracy, "n": len(answers)}
    if accuracy == 1.0 and len(answers) >= 3:
        # the real flow confirms with the session's own hurdle gate before going fast
        sess = store.get_session(course_id, session_id)
        gate = next((a for a in (sess.actions if sess else []) if a.type == "ask" and not a.prediction and a.correct_index is not None), None)
        if gate is not None:
            a = await student.answer_choice([], {"question": gate.question, "options": [{"text": o.text} for o in gate.options]})
            diagnosis["confirm_correct"] = a["choice"] == gate.correct_index
    return decide_level(db, course_id, session_id, prereqs, None, diagnosis=diagnosis).level


def find_suspicious_gates(rows: List[Dict[str, Any]], n_personas: int) -> List[tuple]:
    """Gates every persona fails on the first try are content defects (ambiguous
    question or wrong key), not learner problems — candidates for a rewrite.
    Variant detour gates (step >= 100000), open questions, and hook/poe-beat
    gates are excluded: those are predictions asked *before* the reveal, so
    everyone missing them first is the design working, not a broken question."""
    first_fail: Dict[tuple, set] = {}
    for r in rows:
        seen_steps = set()
        for g in r["gates"]:
            if g.get("open") or g.get("beat") in ("hook", "poe") or g["step"] >= 100000 or g["step"] in seen_steps:
                continue
            seen_steps.add(g["step"])
            if not g["correct"]:
                first_fail.setdefault((r["session_id"], g["step"]), set()).add(r["persona"])
    return [(k, v) for k, v in first_fail.items() if len(v) >= min(3, n_personas)]


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("course_id")
    p.add_argument("--sessions", required=False, help="comma-separated session ids (ignored with --eval-set)")
    p.add_argument("--personas", default="novice,standard,fast")
    p.add_argument("--baseline", action="store_true", help="standard level, one answer per gate, no ladder")
    p.add_argument("--both", action="store_true", help="run baseline and adaptive")
    p.add_argument("--interrupt", action="store_true", help="let a confused student interrupt once per session")
    p.add_argument("--posttest", type=int, default=5)
    p.add_argument("--regen-posttest", action="store_true", help="regenerate the cached transfer post-tests")
    p.add_argument("--output", default="output")
    p.add_argument("--build-eval-set", metavar="PATH", help="freeze an evaluation manifest for --sessions and exit")
    p.add_argument("--eval-id", default="stage10-v1", help="eval set id when building")
    p.add_argument("--eval-set", metavar="PATH", help="run the frozen matrix from this manifest")
    p.add_argument("--auto", action="store_true", help="with --eval-set: also run adaptive with auto (entry-diagnosis) levels")
    a = p.parse_args()
    os.environ.setdefault("LUMEN_OUTPUT_ROOT", os.path.abspath(a.output))
    llm = make_client()
    if llm is None:
        print("no LLM configured (DEEPSEEK_API_KEY)"); return 1
    from src.envs import courses_roots
    extra = courses_roots()
    store = CourseStore(extra + [a.output, os.path.join(os.path.dirname(__file__), "..", "examples", "courses")])

    if a.build_eval_set:
        from src.content.eval_contract import build_eval_set, flag_known_bad, leak_issues, save_eval_set
        sids = [s.strip() for s in a.sessions.split(",")] if a.sessions else []
        es = await build_eval_set(store, llm, a.course_id, sids, a.eval_id,
                                  generator={"model": os.getenv("LLM_MODEL", "deepseek-v4-flash")})
        problems = 0
        for s in es.sessions:
            script = store.get_script(a.course_id, s.session_id)
            leaks = leak_issues(script, s.items)
            flagged = flag_known_bad(s.items, es.known_bad)
            problems += len(leaks) + len(flagged)
            if leaks or flagged:
                print(f"{s.session_id}: leaks={leaks} known_bad={list(flagged.values())}")
        save_eval_set(es, a.build_eval_set)
        print(f"froze {len(es.sessions)} sessions ({sum(len(s.items) for s in es.sessions)} items) "
              f"-> {a.build_eval_set} | problems flagged: {problems}")
        return 0

    live_dir = os.path.join(a.output, "live")
    if a.eval_set:
        from src.content.eval_contract import load_eval_set, recompute
        es = load_eval_set(a.eval_set)
        sids = [s.session_id for s in es.sessions]
    else:
        es = None
        if not a.sessions:
            p.error("--sessions is required without --eval-set")
        sids = [s.strip() for s in a.sessions.split(",")]
    level_modes = [("adaptive", "forced")] if not a.baseline or a.both else []
    if a.baseline or a.both or es:
        level_modes = [("baseline", "forced")] + level_modes
    if a.auto:
        level_modes.append(("adaptive", "auto"))
    rows = []
    for mode, level_mode in (level_modes or [("adaptive", "forced")]):
        baseline = mode == "baseline"
        for sid in sids:
            for persona in (es.personas if es else a.personas.split(",")):
                level = ("standard" if baseline else persona) if level_mode == "forced" else None
                run_root = os.path.join(a.output, "_eval_iso", f"{mode}_{level_mode}_{sid}_{persona}")
                os.makedirs(run_root, exist_ok=True)
                os.environ["HK_OUTPUT_ROOT"] = run_root      # per-run isolated learner profile & events
                forms = es.find(sid).forms() if es else None
                try:
                    r = await run_session(store, llm, a.course_id, sid, persona, level, baseline, a.interrupt,
                                          a.posttest, os.path.join(run_root, "live"), posttest_forms=forms,
                                          level_auto=(level_mode == "auto"))
                    r["level_mode"] = level_mode
                except Exception as exc:  # noqa: BLE001 — a failed run is a reported result, not a crash
                    r = {"mode": mode, "level_mode": level_mode, "session_id": sid, "persona": persona, "error": str(exc)}
                rows.append(r)
                if "error" in r:
                    print(f"{mode:8s} {sid:10s} {persona:8s} FAILED: {r['error']}", flush=True)
                    continue
                print(f"{r['mode']:8s} {sid:10s} {persona:8s} lvl={str(r['level']):8s}({level_mode}) gates {r['gates_correct']}/{r['gates_total']} "
                      f"remed {r['remediations']} pre {r['pretest_correct']}/{r['posttest_n']} post {r['posttest_correct']}/{r['posttest_n']} "
                      f"gain {r['gain']:+.2f} audio {r['audio_min']}min ${r['cost_usd']:.3f}", flush=True)
    os.makedirs(os.path.join(a.output, "_eval"), exist_ok=True)
    path = os.path.join(a.output, "_eval", f"sim_{time.strftime('%Y%m%d_%H%M%S')}.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(rows, f, ensure_ascii=False, indent=2)
    if es:
        from src.content.eval_contract import recompute
        report = recompute(rows, es)
        rpath = path.replace("sim_", "report_")
        with open(rpath, "w", encoding="utf-8") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        comp = report["completeness"]
        print(f"\ncompleteness: {comp['ran']}/{comp['expected']} missing={comp['missing']} failed={len(comp['failed'])}")
        print(f"known_bad flagged: {report['known_bad_flagged'] or 'none'}")
        print(f"human_evidence: {report['human_evidence']} | report -> {rpath}")
    ok_rows = [r for r in rows if "error" not in r]
    print("\n| mode | persona | sessions | gate rate | remediations | pre-test | post-test | gain | audio min | cost |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for mode in sorted({r["mode"] for r in ok_rows}):
        for persona in a.personas.split(","):
            rs = [r for r in ok_rows if r["mode"] == mode and r["persona"] == persona]
            if not rs:
                continue
            g = [r["gate_rate"] for r in rs if r["gate_rate"] is not None]
            pt = [r["posttest_rate"] for r in rs if r["posttest_rate"] is not None]
            pr = [r["pretest_rate"] for r in rs if r["pretest_rate"] is not None]
            gn = [r["gain"] for r in rs if r["gain"] is not None]
            avg = lambda xs: (sum(xs) / len(xs)) if xs else 0.0
            print(f"| {mode} | {persona} | {len(rs)} | {avg(g):.2f} | {sum(r['remediations'] for r in rs)} | "
                  f"{avg(pr):.2f} | {avg(pt):.2f} | {avg(gn):+.2f} | {sum(r['audio_min'] for r in rs):.1f} | ${sum(r['cost_usd'] for r in rs):.3f} |")
    # gates every persona fails on the first try are content defects (ambiguous question or wrong key),
    # not learner problems — list them for regeneration (--only) or a question rewrite
    suspicious = find_suspicious_gates(ok_rows, len(a.personas.split(",")))
    if suspicious:
        print("\n可疑提问（所有学生第一次都答错 → 题目或答案有问题，不是学生的问题）：")
        for (sid, step), personas in suspicious:
            sess = store.get_session(a.course_id, sid)
            ask = next((x for x in sess.actions if x.type == "ask" and x.step_id == step), None)
            print(f"  {sid} step {step}: {ask.question if ask else ''}  [{', '.join(sorted(personas))}]")
    print(f"\nsaved {path}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
