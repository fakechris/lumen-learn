"""
Socratic Whiteboard server: course packages over REST, live sessions over
WebSocket, async course generation jobs, static client.

Run:  .venv/bin/uvicorn server.app:app --reload --port 8000
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import uuid
from datetime import date
from typing import Dict, List, Optional

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from fastapi import FastAPI, File, Form, HTTPException, Request, Response, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from src.content.exercise_generator import grade_fill_blank
from src.content.gadget_tasks import issue_token
from src.content.feynman import FeynmanSession, MAX_ROUNDS, feynman_summary, feynman_turn
from src.content.pipeline import ContentPipeline
from src.protocol.session import CourseStructure
from src.content.store import CourseStore
from src.content import lab_learning, lab_plan, lab_quiz, recall, study, transfer
from src.llm.client import make_client
from src.llm.usage import GLOBAL_LEDGER
from src.obs.db import get_db
from server import access
from src.settings import Settings
from src.protocol.actions import Ask, ConnectionEstablished, ErrorMessage, parse_client_message
from src.runtime.session_runtime import SessionRuntime
from src.runtime.tutor import LiveTutor
from src.tts.engine import choose_engine

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"))
log = logging.getLogger("server")

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
from src.envs import courses_roots as _courses_roots_env, output_root as _env_output_root
OUTPUT_ROOT = os.path.abspath(_env_output_root(os.path.join(ROOT, "output")))
EXAMPLES_ROOT = os.path.join(ROOT, "examples", "courses")
LIVE_AUDIO_DIR = os.path.join(OUTPUT_ROOT, "live")
CLIENT_DIR = os.path.join(ROOT, "client")
os.makedirs(LIVE_AUDIO_DIR, exist_ok=True)

app = FastAPI(title="Lumen Learn", version="2.0.0")


def _learner_id(request: "Request", response: "Response") -> str:
    """Server-resolved anonymous learner identity (INV-506): an httpOnly cookie
    issued on first contact. Every learner-scoped read/write keys off this."""
    from fastapi import Request, Response  # local import keeps the module import surface unchanged
    lid = access.identity(request.headers) or request.cookies.get("lumen_learner") or request.cookies.get("hk_learner") or ""
    if not lid or len(lid) != 32 or not lid.isascii() or not lid.isalnum():
        lid = uuid.uuid4().hex
        response.set_cookie("lumen_learner", lid, httponly=True, samesite="lax", max_age=31536000)
    get_db(OUTPUT_ROOT).ensure_learner(lid)
    return lid


def _course_roots() -> List[str]:
    """Course packages live wherever LUMEN_COURSES_ROOT points (e.g. a checkout of the
    private lumen-learn-class repo), then the built-in roots."""
    return _courses_roots_env() + [EXAMPLES_ROOT, OUTPUT_ROOT]


store = CourseStore(_course_roots())
settings_store = Settings(os.path.join(OUTPUT_ROOT, "settings.json"))
settings_store.load()
llm = make_client(**settings_store.llm_overrides())
tts = choose_engine(settings_store.tts_engine() or None)
tutor = LiveTutor(llm)
jobs: Dict[str, dict] = {}

log.info("LLM: %s   TTS: %s", f"{llm.config.provider}/{llm.model}" if llm else "not configured", tts.name)


class SettingsRequest(BaseModel):
    provider: Optional[str] = None      # auto | deepseek | minimax | openai | anthropic（auto = 按密钥推断）
    api_key: Optional[str] = None       # None=保持，""=清除；回传掩码值时忽略
    base_url: Optional[str] = None      # 任意 OpenAI 兼容端点（OneAPI/vLLM/Ollama…）
    model: Optional[str] = None
    model_pro: Optional[str] = None
    tts_engine: Optional[str] = None    # say | edge | minimax | silent | auto


def _settings_view() -> dict:
    return {"settings": settings_store.masked(),
            "llm": {"configured": llm is not None, "provider": llm.config.provider if llm else None,
                    "model": llm.model if llm else None},
            "tts": {"engine": tts.name}}


@app.get("/api/v1/settings")
async def get_settings():
    return _settings_view()


@app.put("/api/v1/settings")
async def put_settings(req: SettingsRequest):
    """Persist BYOK settings locally (git-ignored) and rebuild the LLM/TTS clients
    in place — new generation jobs and WebSocket sessions use them without a restart."""
    global llm, tts, tutor
    settings_store.update(req.model_dump())
    llm = make_client(**settings_store.llm_overrides())
    tts = choose_engine(settings_store.tts_engine() or None)
    tutor = LiveTutor(llm)
    log.info("settings updated: LLM %s   TTS %s",
             f"{llm.config.provider}/{llm.model}" if llm else "not configured", tts.name)
    return _settings_view()


@app.post("/api/v1/settings/test")
async def test_settings(req: Optional[SettingsRequest] = None):
    """Connectivity probe: one minimal LLM completion + one short TTS synthesis.
    Accepts the same fields as PUT to probe a candidate config before saving."""
    import tempfile
    import time as _time
    from src.llm.client import make_client as _make_client  # late import: tests monkeypatch this

    cand = dict(settings_store.data)
    for k, v in (req.model_dump() if req else {}).items():
        if v is None:
            continue
        v = v.strip()
        if k == "api_key" and v == settings_store.mask():
            continue
        if v:
            cand[k] = v
        else:
            cand.pop(k, None)
    overrides = {k: cand[k] for k in ("provider", "api_key", "base_url", "model", "model_pro") if cand.get(k)}

    out: Dict[str, dict] = {}
    client = _make_client(**overrides)
    if client is None:
        out["llm"] = {"ok": False, "error": "未配置 API Key（也没有可用的环境变量）"}
    else:
        t0 = _time.time()
        try:
            await asyncio.wait_for(
                client.complete("你是连通性测试。", "只回复两个字：正常", temperature=0, purpose="qa"), 30)
            out["llm"] = {"ok": True, "model": client.model, "latency_ms": int((_time.time() - t0) * 1000)}
        except Exception as exc:  # noqa: BLE001 — the probe reports, it never throws
            out["llm"] = {"ok": False, "error": str(exc)[:200], "latency_ms": int((_time.time() - t0) * 1000)}
    t0 = _time.time()
    try:
        eng = choose_engine(cand.get("tts_engine") or None)
        with tempfile.TemporaryDirectory() as d:
            await asyncio.wait_for(eng.synthesize("测", os.path.join(d, "probe")), 30)
        out["tts"] = {"ok": True, "engine": eng.name, "latency_ms": int((_time.time() - t0) * 1000)}
    except Exception as exc:  # noqa: BLE001
        out["tts"] = {"ok": False, "error": str(exc)[:200]}
    return out


# --------------------------------------------------------------------------- #
# REST
# --------------------------------------------------------------------------- #

@app.get("/api/v1/capabilities")
async def capabilities(request: Request, response: Response):
    _learner_id(request, response)  # bootstrap HTTP and socket under one identity
    return {"student_only": access.student_only(), "llm": {"configured": llm is not None, "provider": llm.config.provider if llm else None,
                    "model": llm.model if llm else None,
                    "model_pro": llm.config.model_pro if llm else None,
                    "model_vision": llm.config.model_vision if llm else None},
            "tts": {"engine": tts.name, "voice": getattr(tts, "zh_voice", None) or getattr(tts, "voice", None),
                    "model": getattr(tts, "model", None)},
            "usage": None if access.student_only() else GLOBAL_LEDGER.summary()["total"]}


@app.get("/api/v1/usage")
async def usage():
    return GLOBAL_LEDGER.summary()


@app.get("/api/v1/runs")
async def list_runs(limit: int = 50):
    return {"runs": get_db(OUTPUT_ROOT).runs(limit)}


@app.get("/api/v1/runs/{run_id}")
async def get_run(run_id: str):
    db = get_db(OUTPUT_ROOT)
    run = db.run(run_id)
    if not run:
        raise HTTPException(404, "run not found")
    return {"run": run, "usage": db.usage_summary(run_id)}


@app.get("/api/v1/runs/{run_id}/events")
async def run_events(run_id: str, after: int = 0, limit: int = 500):
    return {"events": get_db(OUTPUT_ROOT).events(run_id, after, limit)}


@app.get("/api/v1/courses/{course_id}/cheatsheet")
async def course_cheatsheet(course_id: str, format: str = "html"):
    """Printable cheatsheet compiled from the package (concept map / rewards /
    boards / misconceptions). Serves the cached file when present, otherwise
    builds it in memory — read-only deployments never need to write."""
    course_dir = store._course_dir(course_id)
    if not course_dir:
        raise HTTPException(404, "course not found")
    from src.content.cheatsheet import build_cheatsheet, write_cheatsheet
    try:
        cs = write_cheatsheet(course_dir)
    except OSError:                       # read-only package dir → serve without caching
        cs = build_cheatsheet(course_dir)
    if format == "md":
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(cs.markdown, media_type="text/markdown; charset=utf-8")
    from fastapi.responses import HTMLResponse
    return HTMLResponse(cs.html)


@app.get("/api/v1/courses/{course_id}/qa")
async def course_qa(course_id: str):
    rows = get_db(OUTPUT_ROOT).sessions(course_id)
    for r in rows:
        if r.get("qa_json"):
            try:
                r["qa_json"] = json.loads(r["qa_json"])
            except json.JSONDecodeError:
                pass
    return {"sessions": rows}


@app.get("/api/v1/courses")
async def list_courses():
    return {"courses": store.list_courses()}


@app.get("/api/v1/courses/{course_id}")
async def get_course(course_id: str):
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "course not found")
    data = course.model_dump(mode="json")
    data["has_video_class"] = os.path.isfile(os.path.join(store._course_dir(course_id), "watch.json"))
    return data


@app.get("/api/v1/courses/{course_id}/watch")
async def video_lesson(course_id: str, request: Request, response: Response):
    from src.content.watch import load
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "课程不存在")
    try:
        sources = await asyncio.to_thread(load, store._course_dir(course_id), course)
    except FileNotFoundError:
        raise HTTPException(404, "课程未配置视频或字幕文件缺失")
    except (ValueError, KeyError, TypeError, AttributeError):
        raise HTTPException(422, "请检查视频课件、时间轴和小节编号")
    learner = _learner_id(request, response)
    return dict(title=course.title, sources=sources,
                notes=get_db(OUTPUT_ROOT).video_notes(learner, course_id))


@app.get("/api/v1/courses/{course_id}/watch/paper")
async def watch_paper(course_id: str, index: int = 0):
    from pathlib import Path
    root = store._course_dir(course_id)
    if root:
        path = Path(root) / (f"reading_{index}.pdf" if index else "reading.pdf")
        if path.is_file() and not path.is_symlink():
            return FileResponse(path, media_type="application/pdf")
    raise HTTPException(404, "未附带论文")


class VideoNote(BaseModel, allow_inf_nan=False):
    sid: str
    position: float = Field(ge=0)
    note: str = Field(max_length=10000)


@app.put("/api/v1/courses/{course_id}/watch")
async def video_note(course_id: str, body: VideoNote, request: Request, response: Response):
    course = store.get_course(course_id)
    if not course or body.sid not in {s.session_id for s in course.all_sessions()}:
        raise HTTPException(404, "小节不存在")
    get_db(OUTPUT_ROOT).save_video_note(_learner_id(request, response), course_id,
                                      body.sid, body.note, body.position)
    return {"ok": True}


@app.get("/api/v1/courses/{course_id}/sessions/{session_id}")
async def get_session(course_id: str, session_id: str):
    """Public compiled-session DTO (INV-506): answer keys are stripped — correctness
    is judged server-side (/grade, runtime feedback), never shipped to the client."""
    session = store.get_session(course_id, session_id)
    if not session:
        raise HTTPException(404, "session not found")
    data = session.model_dump(mode="json")
    after_prediction = False
    for i, action in enumerate(session.actions):
        if isinstance(action, Ask):
            after_prediction |= action.prediction
            data["actions"][i] = action.for_student().model_dump(mode="json")
        elif after_prediction and action.type == "generated_animation":
            data["actions"][i].update(html="", controls=[])
    _hide_keys(data)
    return data


@app.get("/api/v1/courses/{course_id}/scripts/{session_id}")
async def get_script(course_id: str, session_id: str):
    script = store.get_script(course_id, session_id)
    if not script:
        raise HTTPException(404, "script not found")
    data = script.model_dump(mode="json")
    after_prediction = False
    for step in data["steps"]:
        if question := step.get("question"):
            question.update(correct_index=None, explanation=None, misconceptions=[], replies=[])
            after_prediction |= step.get("beat") == "poe"
        if after_prediction:
            step["widget"] = None
    _hide_keys(data)
    return data


def _hide_keys(data):
    for ex in data.get("exercises", []):
        for key in ("correct_index", "answer", "accepted", "explanation"):
            ex.pop(key, None)


@app.get("/api/v1/courses/{course_id}/sessions/{session_id}/exercises")
async def get_exercises(course_id: str, session_id: str):
    session = store.get_session(course_id, session_id)
    if not session:
        raise HTTPException(404, "session not found")
    data = {"exercises": [e.model_dump(mode="json") for e in session.exercises]}
    _hide_keys(data)
    return data


@app.get("/api/v1/courses/{course_id}/recall")
async def course_recall(course_id: str, request: Request, response: Response):
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "course not found")
    return recall.queue(get_db(OUTPUT_ROOT), store, course, _learner_id(request, response))


class LabStart(BaseModel):
    source_id: Optional[int] = Field(default=None, gt=0)
    kind: str
    inverse: bool = False


class LabAnswer(BaseModel):
    value: str = Field(min_length=1, max_length=32)


@app.get("/api/v1/courses/{course_id}/labs")
async def lab_history(course_id: str, request: Request, response: Response):
    learner = _learner_id(request, response)
    db = get_db(OUTPUT_ROOT)
    rows = db.lab_rounds(learner, course_id)
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "课程不存在")
    paths = await asyncio.to_thread(lab_learning.pathways, db, course, store, learner)
    return {**paths, "plan": lab_plan.student(db, course_id, learner), "items": [dict(id=row["id"], kind=row["kind"], inverse=bool(row["inverse"]),
                           correct=None if row["response"] is None else bool(row["correct"]))
                      for row in rows]}


@app.get("/api/v1/courses/{course_id}/lab-plan/draft")
async def draft_labs(course_id: str):
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "课程不存在")
    return await asyncio.to_thread(lab_learning.draft, course, store)


@app.put("/api/v1/courses/{course_id}/lab-plan")
async def publish_lab_plan(course_id: str, body: lab_plan.Publication):
    if not store.get_course(course_id):
        raise HTTPException(404, "课程不存在")
    db = get_db(OUTPUT_ROOT)
    if not db.publish_lab_plan(course_id, body.revision, [step.model_dump() for step in body.steps]):
        raise HTTPException(409, "任务已更新，请重新加载后再发布")
    return {"revision": body.revision + 1}


@app.get("/api/v1/courses/{course_id}/lab-plan")
async def lab_report(course_id: str, revision: Optional[int] = None):
    if not store.get_course(course_id):
        raise HTTPException(404, "课程不存在")
    db = get_db(OUTPUT_ROOT)
    plan = db.lab_plan(course_id, revision)
    if revision is not None and not plan["revision"]:
        raise HTTPException(404, "任务版本不存在")
    return await asyncio.to_thread(lab_plan.report, db, course_id, plan)


@app.get("/api/v1/labs/{round_id}")
async def read_lab(round_id: int, request: Request, response: Response):
    row = get_db(OUTPUT_ROOT).lab_round(_learner_id(request, response), round_id)
    if not row:
        raise HTTPException(404, "未找到实验")
    return lab_quiz.view(row)


@app.post("/api/v1/courses/{course_id}/labs")
async def start_lab(course_id: str, body: LabStart, request: Request, response: Response):
    course = store.get_course(course_id)
    if not course or body.kind not in lab_quiz.TOPICS:
        raise HTTPException(404, "课程或实验不存在")
    learner = _learner_id(request, response)
    db = get_db(OUTPUT_ROOT)
    last = db.lab_rounds(learner, course_id, body.kind, body.inverse)
    config = lab_quiz.sample(body.kind, json.loads(last[0]["config"]) if last else None)
    binding = (await asyncio.to_thread(lab_quiz.bindings, course, store)).get(body.kind)
    bridge = None
    if body.source_id is not None:
        paths = await asyncio.to_thread(lab_learning.pathways, db, course, store, learner)
        bridge = next((b for b in paths["bridges"] if body.inverse and b["source_id"] == body.source_id
                       and b["kind"] == body.kind), None)
        if not bridge:
            raise HTTPException(409, "跨章任务已变化，请重新打开实验列表")
    row = db.open_lab(learner, course_id, body.kind, body.inverse, config, binding, bridge)
    return lab_quiz.view(row)


@app.post("/api/v1/labs/{round_id}/answer")
async def answer_lab(round_id: int, body: LabAnswer, request: Request, response: Response):
    learner = _learner_id(request, response)
    db = get_db(OUTPUT_ROOT)
    row = db.lab_round(learner, round_id)
    if not row:
        raise HTTPException(404, "未找到实验")
    if row["response"] is None:
        value = body.value.strip()
        try:
            correct = lab_quiz.evaluate(json.loads(row["config"]), row["inverse"], value)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        row = db.finish_lab(learner, round_id, value, correct)
    lab_quiz.credit(db, store, row)
    return lab_quiz.view(row)


class SprintRequest(BaseModel):
    minutes: int = Field(ge=2, le=180, strict=True)
    frequencies: Dict[str, int] = Field(default_factory=dict, max_length=60)


@app.post("/api/v1/courses/{course_id}/sprint")
async def study_sprint(course_id: str, req: SprintRequest, request: Request, response: Response):
    from src.content.sprint import sprint
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "course not found")
    if any(n < 1 or n > 60 for n in req.frequencies.values()):
        raise HTTPException(400, "题目数量超出范围")
    learner = _learner_id(request, response)
    return await asyncio.to_thread(sprint, course, store, get_db(OUTPUT_ROOT), learner, req.minutes, req.frequencies, llm is not None)


@app.get("/api/v1/courses/{course_id}/study")
async def study_report(course_id: str, request: Request, response: Response):
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "course not found")
    learner = _learner_id(request, response)
    db = get_db(OUTPUT_ROOT)
    events = db.exercise_events(course_id, learner)
    checks = transfer.opportunities(db, store, course, learner)
    labs = await asyncio.to_thread(lab_quiz.progress, db, learner, course, store)
    path = study.study_path(course, events, store, checks, labs)
    return {"path": path, "labs": labs, "transfers": checks, "can_generate": llm is not None,
            "history": [_public_note(n) for n in db.notes(learner)]}


@app.post("/api/v1/mistakes/{event_id}/transfer")
async def new_transfer(event_id: int, request: Request, response: Response):
    learner = _learner_id(request, response)
    db = get_db(OUTPUT_ROOT)
    event = db.mistake(learner, event_id)
    if not event:
        raise HTTPException(404, "未找到错题")
    course = store.get_course(event["course_id"])
    if not course:
        raise HTTPException(404, "课程已移除")
    cards = transfer.opportunities(db, store, course, learner)
    card = next((c for c in cards if c["event"] == event_id), None)
    if not card or card["status"] != "ready":
        raise HTTPException(409, "尚未到复测日或题目已更新，请刷新。")
    if card["attempts"] and "answered" not in card["attempts"][-1]:
        return card["attempts"][-1]
    if not llm:
        raise HTTPException(503, "生成新题需要配置模型")
    session = store.get_session(course.course_id, card["sid"])
    ex = next((e for e in session.exercises if recall.item_version(course.course_id, card["sid"], e)
               == card["version"]), None) if session else None
    if not ex:
        raise HTTPException(409, "原题已更新")
    prior = [json.loads(row["data"])["stem"]
             for row in db.transfer_history(learner, course.course_id).get(card["version"], [])]
    previous = db.notes(learner, "drill", event_id)
    if previous:
        prior.append(previous[0]["data"]["stem"])
    try:
        question = await transfer.generate(llm, session, ex, prior)
    except Exception as exc:
        raise HTTPException(422, "新题未通过复核或模型不可用，本次不记作答。") from exc
    return transfer.public(db.issue_transfer(learner, course.course_id, card, question))


@app.post("/api/v1/transfer/{attempt_id}/submit")
async def submit_transfer(attempt_id: int, choice: int, request: Request, response: Response):
    learner = _learner_id(request, response)
    try:
        row = get_db(OUTPUT_ROOT).answer_transfer(learner, attempt_id, choice, date.today().isoformat())
    except ValueError as exc:
        raise HTTPException(400, "选项无效") from exc
    if not row:
        raise HTTPException(404, "未找到复测题")
    return transfer.public(row)


def _public_note(note):
    if note["kind"] == "drill":
        note["data"].pop("correct_index")
        note["data"].pop("explanation")
    return note


@app.post("/api/v1/mistakes/{event_id}/drill")
async def make_drill(event_id: int, request: Request, response: Response):
    learner = _learner_id(request, response)
    db = get_db(OUTPUT_ROOT)
    event = db.mistake(learner, event_id)
    if not event:
        raise HTTPException(404, "未找到错题")
    saved = db.notes(learner, "drill", event_id)
    if not saved:
        if not llm:
            raise HTTPException(503, "错因分析需要配置模型")
        session = store.get_session(event["course_id"], event["session_id"])
        if not session:
            raise HTTPException(404, "小节已移除")
        try:
            data = await study.diagnose(llm, session, event)
        except Exception as exc:
            raise HTTPException(422, "无法确认题目版本或生成有效变式题，请重练原题") from exc
        db.save_note(learner, event["course_id"], event["session_id"], "drill", event_id, data, once=True)
        saved = db.notes(learner, "drill", event_id)
    return _public_note(saved[0])


@app.post("/api/v1/mistakes/{event_id}/check")
async def check_drill(event_id: int, choice: int, request: Request, response: Response):
    notes = get_db(OUTPUT_ROOT).notes(_learner_id(request, response), "drill", event_id)
    if not notes:
        raise HTTPException(404, "未找到变式题")
    data = notes[0]["data"]
    if not 0 <= choice < len(data["options"]):
        raise HTTPException(400, "选项无效")
    return {"correct": choice == data["correct_index"], "explanation": data["explanation"]}


@app.post("/api/v1/papers/import")
async def import_paper(file: UploadFile = File(...)):
    from src.content.exams import extract_paper
    limit = 10 * 1024 * 1024
    data = await file.read(limit + 1)
    if len(data) > limit:
        raise HTTPException(413, "文件不能超过 10 MB")
    try:
        return {"questions": await asyncio.to_thread(extract_paper, data)}
    except ImportError as exc:
        raise HTTPException(503, "服务端未安装 PDF 解析组件") from exc
    except Exception as exc:
        raise HTTPException(422, "请检查 PDF 文本层、页数和题号，扫描件请先转为文本。") from exc


class ExamScope(BaseModel):
    sessions: List[str] = Field(default_factory=list, max_length=500)
    count: int = Field(ge=1, le=30)


@app.post("/api/v1/courses/{course_id}/exam")
async def assemble_exam(course_id: str, req: ExamScope, request: Request, response: Response):
    from src.content.exams import assemble
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "course not found")
    db = get_db(OUTPUT_ROOT)
    learner = _learner_id(request, response)
    items = assemble(course, store, db.exercise_events(course_id, learner), req.sessions, req.count)
    if not items:
        raise HTTPException(422, "所选范围内没有单选题")
    ref = uuid.uuid4().hex
    db.save_note(learner, course_id, "", "exam", ref, dict(title=course.title, items=items))
    return {"ref": ref, "items": items}


class ExamAnswers(BaseModel):
    choices: List[int] = Field(min_length=1, max_length=30)


@app.post("/api/v1/exams/{ref}/submit")
async def submit_exam(ref: str, req: ExamAnswers, request: Request, response: Response):
    from src.assessment.lumen import grade_lumen_exercise
    db = get_db(OUTPUT_ROOT)
    learner = _learner_id(request, response)
    saved = db.notes(learner, "exam", ref)
    if not saved:
        raise HTTPException(404, "试卷不存在")
    cid, data = saved[0]["course_id"], saved[0]["data"]
    if "results" in data:
        return data
    if len(req.choices) != len(data["items"]):
        raise HTTPException(400, "请完成所有题目")
    results = []
    for q, choice in zip(data["items"], req.choices):
        session = store.get_session(cid, q["sid"])
        ex = next((e for e in session.exercises if recall.item_version(cid, q["sid"], e) == q["version"]), None) if session else None
        if not ex:
            raise HTTPException(409, "课程题目已更新，请重新组卷")
        if not 0 <= choice < len(ex.options):
            raise HTTPException(400, "选项无效")
        verdict = grade_lumen_exercise(ex, answer_index=choice, learner_id=learner)
        results.append(dict(correct=verdict.correct is True, choice=choice,
                            answer=ex.correct_index, explanation=ex.explanation))
    data.update(results=results, score=sum(r["correct"] for r in results))
    db.save_note(learner, cid, "", "exam", ref, data)
    return data


class PaperRequest(BaseModel):
    questions: List[str] = Field(min_length=1, max_length=60)


@app.post("/api/v1/courses/{course_id}/papers/analyze")
async def analyze_papers(course_id: str, req: PaperRequest):
    from src.content.papers import match_questions
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "course not found")
    if any(not q.strip() or len(q) > 500 for q in req.questions):
        raise HTTPException(400, "每题需要 1 到 500 个字符。")
    if not llm:
        raise HTTPException(503, "当前未配置模型，请手动归类。")
    try:
        return {"sessions": await match_questions(course, req.questions, llm)}
    except Exception as exc:
        raise HTTPException(502, "模型匹配失败，请重试或手动归类。") from exc


class SnapshotEvent(BaseModel):
    v: int = 1
    token: str = ""
    actor: str = "learner"
    seq: int = 0
    ts: int = 0
    snapshot: dict = Field(default_factory=dict)


SETTINGS_SECRET = os.getenv("HK_EVIDENCE_SECRET", "local-evidence-secret")  # single-box deployment


class GradeRequest(BaseModel):
    course_id: str
    session_id: str
    exercise_id: str
    answer_text: Optional[str] = None
    answer_index: Optional[int] = None
    attempt_id: Optional[str] = None  # INV-506: must belong to the calling learner
    review_id: Optional[str] = None
    assisted: bool = False            # INV-507: a hint was shown before this answer
    snapshot_events: List[SnapshotEvent] = Field(default_factory=list)  # INV-509 parameter_hunt evidence


@app.post("/api/v1/grade")
async def grade(req: GradeRequest, request: Request, response: Response):
    """Grade one exercise. fill_blank answers are judged semantically by the tutor LLM.
    Evidence is learner-scoped; an attempt_id must belong to the calling learner."""
    learner = _learner_id(request, response)
    attempt_id = req.attempt_id
    if attempt_id:
        att = get_db(OUTPUT_ROOT).attempt(attempt_id)
        if (att is None or att["learner_id"] != learner or att["course_id"] != req.course_id
                or att["session_id"] != req.session_id):
            raise HTTPException(403, "attempt does not belong to this learner")
    else:
        att = get_db(OUTPUT_ROOT).open_attempt(learner, req.course_id, req.session_id)
        attempt_id = att["attempt_id"] if att else None
    session = store.get_session(req.course_id, req.session_id)
    if not session:
        raise HTTPException(404, "session not found")
    ex = next((e for e in session.exercises if e.exercise_id == req.exercise_id), None)
    if not ex:
        raise HTTPException(404, "exercise not found")
    version = recall.item_version(req.course_id, req.session_id, ex)
    # Outside a live attempt, count the first regular response per calendar day.
    rid = f"practice:{version}:{attempt_id or date.today().isoformat()}"
    if req.review_id is not None:
        events = get_db(OUTPUT_ROOT).exercise_events(req.course_id, learner, (req.session_id, ex.exercise_id))
        card = recall.schedule(events, version, date.today())
        if (ex.kind not in recall.REVIEW_KINDS or not req.review_id
                or not card or card["review_id"] != req.review_id):
            raise HTTPException(409, "复习进度已变化，请返回课程页刷新。")
        rid = req.review_id
        attempt_id = None
    if ex.kind == "parameter_hunt":
        from src.content.gadget_tasks import GadgetTask, Predicate, evaluate_task, grading_snapshot
        if not req.snapshot_events or not ex.task:
            raise HTTPException(400, "parameter_hunt needs operation events")
        try:
            token = issue_token(req.course_id, ex.exercise_id, learner, SETTINGS_SECRET)
            snap = grading_snapshot([e.model_dump() for e in req.snapshot_events], token)
            verdict = evaluate_task(GadgetTask(**{**ex.task, "goal": Predicate(**ex.task["goal"])}), snap)
        except ValueError as exc:
            raise HTTPException(403, f"invalid operation evidence: {exc}")
        correct = bool(verdict)
        _record_evidence(req.course_id, req.session_id, "interactive", correct, None, "parameter_hunt", learner, attempt_id)
        return {"correct": correct, "feedback": ex.explanation, "answer": None,
                "explanation": ex.explanation, "graded_by": "predicate",
                "hint": "" if correct or not ex.widget_hint else ex.widget_hint}
    if ex.kind == "fill_blank":
        correct, feedback = await grade_fill_blank(ex, req.answer_text or "", llm)
        _record_evidence(req.course_id, req.session_id, ex.kind, correct, None, req.answer_text or "",
                         learner, attempt_id, response_id=rid, assisted=req.assisted, exercise_id=ex.exercise_id)
        return {"correct": correct, "feedback": feedback, "answer": ex.answer, "explanation": ex.explanation,
                "graded_by": "llm" if (llm and not correct) or (llm and feedback != ex.explanation) else "match"}
    if req.answer_index is None or not 0 <= req.answer_index < len(ex.options):
        raise HTTPException(400, "请选择一个有效选项。")
    # Choice grading goes through the shared assessment kernel, so live and
    # offline consumers use the same grade_answer(). Legacy bool contract is
    # preserved; 'unknown' answers stay False but are labelled.
    from src.assessment.lumen import grade_lumen_exercise
    verdict = grade_lumen_exercise(ex, answer_index=req.answer_index,
                                   answer_text=req.answer_text, assisted=req.assisted,
                                   learner_id=learner)
    correct = verdict.correct is True
    _record_evidence(req.course_id, req.session_id, ex.kind, correct, None, str(req.answer_index),
                     learner, attempt_id, response_id=rid, assisted=req.assisted, exercise_id=ex.exercise_id)
    return {"correct": correct, "correct_index": ex.correct_index, "feedback": ex.explanation,
            "answer": ex.options[ex.correct_index] if ex.correct_index is not None else None,
            "explanation": ex.explanation, "graded_by": verdict.graded_by,
            "needs_review": verdict.needs_review}


def _record_evidence(course_id: str, session_id: str, kind: str, correct, quality, detail: str = "",
                     learner_id: str = "", attempt_id: Optional[str] = None,
                     response_id: Optional[str] = None, assisted: bool = False,
                     exercise_id: Optional[str] = None) -> None:
    """Learner-model evidence (four-axis mastery). Scheduled exercises require persistence."""
    try:
        from src.content.mastery import record
        record(get_db(OUTPUT_ROOT), course_id, session_id, kind, correct, quality, detail,
               learner_id=learner_id, attempt_id=attempt_id, response_id=response_id,
               assisted=assisted, exercise_id=exercise_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("mastery evidence failed: %s", exc)
        if response_id and response_id.startswith(("practice:", "recall:")):
            raise HTTPException(503, "练习记录保存失败，请重试。") from exc


# ---- review → targeted regeneration (INV-257) ----

class FeedbackRequest(BaseModel):
    session_id: str
    step_uid: str
    comment: str
    base_revision: Optional[str] = None
    reviewer: str = ""


@app.post("/api/v1/courses/{course_id}/feedback")
async def add_course_feedback(course_id: str, req: FeedbackRequest):
    """Reviewer feedback bound to (session, step, base revision); deduplicated."""
    course_dir = store._course_dir(course_id)
    if not course_dir:
        raise HTTPException(404, "course not found")
    from src.content.revisions import current
    from src.content.review import add_feedback
    cur = current(course_dir)
    fb, dup = add_feedback(course_dir, course_id, req.session_id, req.step_uid, req.comment,
                           base_revision=req.base_revision or (cur.revision_id if cur else None),
                           reviewer=req.reviewer)
    return {"feedback_id": fb.feedback_id, "duplicate": dup, "status": fb.status,
            "base_revision": fb.base_revision}


@app.get("/api/v1/courses/{course_id}/feedback")
async def list_course_feedback(course_id: str, session_id: Optional[str] = None):
    course_dir = store._course_dir(course_id)
    if not course_dir:
        raise HTTPException(404, "course not found")
    from src.content.review import list_feedback
    return {"feedback": [fb.model_dump(mode="json") for fb in list_feedback(course_dir, session_id)]}


class RegenerateRequest(BaseModel):
    session_id: str
    content: str = ""                    # the lecture source (falls back to the stored doc when empty)
    doc_key: str = ""
    mode: str = "heuristic"
    base_revision: Optional[str] = None
    feedback_ids: List[str] = Field(default_factory=list)


@app.post("/api/v1/courses/{course_id}/regenerate")
async def regenerate_session(course_id: str, req: RegenerateRequest):
    """Rebuild ONE session (pipeline ``only``), record a draft revision with the
    replaced files snapshotted, and return the diff. current/published packages
    are untouched until /revisions/{rid}/publish; a failed build rolls back."""
    course_dir = store._course_dir(course_id)
    if not course_dir:
        raise HTTPException(404, "course not found")
    from src.content import revisions as rev_mod
    from src.content.review import (diff_before_after, mark_applied, restore_session,
                                    save_snapshot, snapshot_session)
    cur = rev_mod.current(course_dir)
    base = req.base_revision or (cur.revision_id if cur else None)
    snap = snapshot_session(course_dir, req.session_id)

    try:
        pipeline = ContentPipeline(OUTPUT_ROOT)
        if req.doc_key:
            doc = pipeline.docs.load(req.doc_key)
            if doc is None:
                raise HTTPException(404, f"no ingested document under {pipeline.docs.dir_for(req.doc_key)}")
        elif req.content.strip():
            _, doc = pipeline.ingest_text(req.content, title=course_id)
        else:
            raise HTTPException(400, "regeneration needs lecture content or a doc_key")
        plan = CourseStructure.model_validate_json(
            open(os.path.join(course_dir, "course_structure.json"), encoding="utf-8").read())
        await pipeline.build(doc, plan, only={req.session_id}, qa=(req.mode == "llm"))
        draft = rev_mod.draft(course_dir, base=base, only=[req.session_id])
    except HTTPException:
        restore_session(course_dir, req.session_id, snap)
        raise
    except Exception as exc:  # noqa: BLE001 — failed build: restore files, keep current
        restore_session(course_dir, req.session_id, snap)
        raise HTTPException(500, f"regeneration failed; the published package is untouched: {str(exc)[:160]}")

    save_snapshot(course_dir, draft.revision_id, req.session_id, snap)
    diff = diff_before_after(course_dir, req.session_id, snap)
    if req.feedback_ids:
        mark_applied(course_dir, req.feedback_ids)
    return {"revision_id": draft.revision_id, "base_revision": draft.base_revision,
            "state": draft.state, "diff": diff,
            "publish": f"/api/v1/courses/{course_id}/revisions/{draft.revision_id}/publish"}


@app.get("/api/v1/courses/{course_id}/revisions/{revision_id}/diff")
async def revision_diff(course_id: str, revision_id: str, session_id: str):
    course_dir = store._course_dir(course_id)
    if not course_dir:
        raise HTTPException(404, "course not found")
    from src.content.review import diff_before_after, load_snapshot
    before = load_snapshot(course_dir, revision_id, session_id)
    if not before:
        raise HTTPException(404, "no snapshot for this revision/session")
    return diff_before_after(course_dir, session_id, before)


@app.post("/api/v1/courses/{course_id}/revisions/{revision_id}/review")
async def mark_revision_reviewable(course_id: str, revision_id: str):
    """The reviewer's gate between build and publish (draft → reviewable)."""
    course_dir = store._course_dir(course_id)
    if not course_dir:
        raise HTTPException(404, "course not found")
    from src.content.revisions import mark_reviewable
    try:
        rev = mark_reviewable(course_dir, revision_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"revision_id": rev.revision_id, "state": rev.state}


@app.post("/api/v1/courses/{course_id}/revisions/{revision_id}/publish")
async def publish_revision(course_id: str, revision_id: str, request: Request):
    """Explicit CAS publish: expected_base must be the current revision the
    reviewer saw. A racing reviewer gets 409, never a silent overwrite."""
    course_dir = store._course_dir(course_id)
    if not course_dir:
        raise HTTPException(404, "course not found")
    from src.content.revisions import RevisionConflict, publish
    expected_base = (request.query_params.get("expected_base") or "").strip() or None
    try:
        rev = publish(course_dir, revision_id, expected_base=expected_base)
    except RevisionConflict as exc:
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"revision_id": rev.revision_id, "state": rev.state, "published": rev.published}


@app.get("/api/v1/courses/{course_id}/concept_map")
async def concept_map(course_id: str, rebuild: bool = False):
    """Course concept map. Built once by the LLM and cached in the package; without an LLM the
    explicit structural map (one node per session) is returned and labelled source=structure."""
    from src.content.concept_map import build_concept_map_llm, load_map, save_map, structural_map
    course = store.get_course(course_id)
    if not course:
        raise HTTPException(404, "course not found")
    course_dir = store._course_dir(course_id)
    cached = None if rebuild else load_map(course_dir)
    if cached and (cached.source == "llm" or llm is None):
        return cached.model_dump(mode="json")
    if llm is None:
        return structural_map(course).model_dump(mode="json")
    try:
        cmap = await build_concept_map_llm(course, llm)
    except Exception as exc:  # noqa: BLE001
        log.warning("concept map build failed for %s: %s", course_id, exc)
        raise HTTPException(502, f"concept map generation failed: {exc}")
    save_map(course_dir, cmap)
    return cmap.model_dump(mode="json")


@app.get("/api/v1/courses/{course_id}/sessions/{session_id}/entry")
async def session_entry(course_id: str, session_id: str, request: Request, response: Response):
    """Where is this learner before the session (SYSTEM_DESIGN §10.2): level + reason,
    prerequisite sessions, and up to three diagnosis questions when there is no evidence yet."""
    from src.content.adaptive import decide_level, diagnosis_questions, prereq_sessions
    from src.content.concept_map import load_map
    course = store.get_course(course_id)
    if not course or not any(s.session_id == session_id for s in course.all_sessions()):
        raise HTTPException(404, "session not found")
    cmap = load_map(store._course_dir(course_id) or "")
    prereqs = prereq_sessions(course, cmap, session_id)
    learner = _learner_id(request, response)
    db = get_db(OUTPUT_ROOT)
    profile = db.profile(course_id, learner)
    entry = decide_level(db, course_id, session_id, prereqs, profile.get("level"),
                         learner_id=learner,
                         transfer_misses=transfer.missed_in(db, store, course, learner, session_id))
    questions = diagnosis_questions(store, course_id, prereqs) if entry.needs_diagnosis else []
    titles = {s.session_id: s.title for s in course.all_sessions()}
    return {"level": entry.level, "reason": entry.reason, "needs_diagnosis": bool(questions),
            "prereqs": [{"session_id": p, "title": titles.get(p, p)} for p in prereqs],
            "questions": questions, "evidence": entry.evidence, "profile_level": profile.get("level")}


class DiagnosisAnswer(BaseModel):
    """Answered entry-diagnosis items, in one batch (INV-573): the placement
    decision uses the cold-quiz accuracy directly, so a 2-3 item quiz cannot
    be mistaken for accumulated mastery."""
    answers: List[int] = Field(default_factory=list, description="chosen index per question, in order")
    confirm: Optional[int] = None  # answer to the session's own confirmation question (hurdle gate)


@app.post("/api/v1/courses/{course_id}/sessions/{session_id}/entry/answer")
async def answer_entry_diagnosis(course_id: str, session_id: str, req: DiagnosisAnswer,
                                 request: Request, response: Response):
    """Place the learner from their cold entry quiz: accuracy <50% → novice,
    <100% (or <3 items) → standard, perfect ≥3 → a confirmation question first,
    passing it → fast. Deterministic; no mastery writes."""
    from src.content.adaptive import decide_level, diagnosis_questions, prereq_sessions
    from src.content.concept_map import load_map
    course = store.get_course(course_id)
    if not course or not any(s.session_id == session_id for s in course.all_sessions()):
        raise HTTPException(404, "session not found")
    cmap = load_map(store._course_dir(course_id) or "")
    prereqs = prereq_sessions(course, cmap, session_id)
    qs = diagnosis_questions(store, course_id, prereqs, n=max(3, len(req.answers)))
    if not qs:
        raise HTTPException(400, "no diagnosis questions for this session")
    asked = qs[:len(req.answers)] if req.answers else qs
    if req.answers and len(req.answers) != len(asked):
        raise HTTPException(400, f"expected {len(asked)} answers")
    correct = 0
    for q, a in zip(asked, req.answers):
        sess = store.get_session(course_id, q["session_id"])
        ex = next((e for e in (sess.exercises if sess else []) if e.exercise_id == q["exercise_id"]), None)
        if ex is not None and ex.correct_index is not None and a == ex.correct_index:
            correct += 1
    accuracy = correct / len(asked) if asked else 0.0
    confirm_q = None
    eligible = accuracy == 1.0 and len(asked) >= 3
    sess = store.get_session(course_id, session_id) if eligible else None
    gate = next((a for a in (sess.actions if sess else []) if isinstance(a, Ask)
                 and not a.prediction and a.mode == "choice" and a.correct_index is not None), None)
    if gate and req.confirm is None:
        outline = next((s for s in course.all_sessions() if s.session_id == session_id), None)
        hurdle = getattr(outline, "cognitive_hurdle", "") or ""
        confirm_q = {"question": gate.question, "options": [o.text for o in gate.options],
                     "step_id": gate.step_id, "hurdle": hurdle}
    diagnosis = {"accuracy": accuracy, "n": len(asked), "confirm_available": gate is not None}
    if req.confirm is not None:
        if not gate:
            raise HTTPException(409, "no eligible confirmation question")
        diagnosis["confirm_correct"] = req.confirm == gate.correct_index
    db = get_db(OUTPUT_ROOT)
    learner = _learner_id(request, response)
    profile = db.profile(course_id, learner)
    entry = decide_level(db, course_id, session_id, prereqs, profile.get("level"),
                         diagnosis=diagnosis, learner_id=learner,
                         transfer_misses=transfer.missed_in(db, store, course, learner, session_id))
    return {"level": entry.level, "reason": entry.reason, "accuracy": round(accuracy, 2), "n": len(asked),
            "needs_confirm": confirm_q is not None, "confirm_question": confirm_q, "evidence": entry.evidence}


class ProfileRequest(BaseModel):
    level: Optional[str] = None  # novice | standard | fast | null (= decide from evidence)
    pace: Optional[float] = None


@app.post("/api/v1/courses/{course_id}/profile")
async def set_profile(course_id: str, req: ProfileRequest, request: Request, response: Response):
    """The learner's explicit choice (快一点 / 慢一点 / 自动) for this course."""
    if req.level is not None and req.level not in ("novice", "standard", "fast"):
        raise HTTPException(400, "level must be novice | standard | fast")
    fields = {"level": req.level}
    if req.pace is not None:
        fields["pace"] = max(0.5, min(2.0, req.pace))
    return get_db(OUTPUT_ROOT).set_profile(course_id, learner_id=_learner_id(request, response), **fields)


@app.get("/api/v1/courses/{course_id}/mastery")
async def course_mastery(course_id: str, request: Request, response: Response):
    """Four-axis mastery per session + a course-level average, for the calling learner.
    Sessions without evidence are absent."""
    from src.content.mastery import AXES, composite, estimate, row_to_view
    learner = _learner_id(request, response)
    db = get_db(OUTPUT_ROOT)
    rows = [row_to_view(r) for r in db.learners(course_id, learner)]
    course = {a: round(sum(r["scores"][a] for r in rows) / len(rows), 1) for a in AXES} if rows else None
    all_events = db.learner_events(course_id, learner_id=learner)
    return {"mastery": rows, "course": course, "composite": composite(course) if course else None,
            "estimate": estimate(
                db.learner(course_id, rows[0]["session_id"], learner) if rows else None, all_events)}


class TtsRequest(BaseModel):
    text: str


@app.post("/api/v1/tts")
async def tts_on_demand(req: TtsRequest, request: Request, response: Response):
    """Read a piece of text aloud (exercise 朗读). Cached by content hash."""
    text = req.text.strip()
    if not text:
        raise HTTPException(400, "empty text")
    owner = _learner_id(request, response) if access.student_only() else ""
    directory = os.path.join(LIVE_AUDIO_DIR, owner)
    os.makedirs(directory, exist_ok=True)
    prefix = f"/live/{owner}" if owner else "/live"
    stem = os.path.join(directory, "tts_" + uuid.uuid5(uuid.NAMESPACE_URL, text).hex[:16])
    existing = next((stem + ext for ext in (".mp3", ".wav") if os.path.isfile(stem + ext)), None)
    if existing:
        from src.tts.spoken_text import estimate_duration_ms
        return {"audio_url": f"{prefix}/{os.path.basename(existing)}", "duration_ms": estimate_duration_ms(text)}
    res = await tts.synthesize(text, stem)
    if not res.audio_path:
        return {"audio_url": None, "duration_ms": res.duration_ms}
    return {"audio_url": f"{prefix}/{os.path.basename(res.audio_path)}", "duration_ms": res.duration_ms}


@app.get("/courses/{course_id}/{kind}/{rel_path:path}")
async def course_asset(course_id: str, kind: str, rel_path: str):
    path = store.resolve_asset(course_id, kind, rel_path)
    if not path:
        raise HTTPException(404, "asset not found")
    return FileResponse(path)


# ---- staged generation: ingest -> plan (教案, editable) -> build ----

UPLOAD_DIR = os.path.join(OUTPUT_ROOT, "_uploads")
os.makedirs(UPLOAD_DIR, exist_ok=True)


def _new_job(kind: str) -> dict:
    job_id = uuid.uuid4().hex[:10]
    jobs[job_id] = {"job_id": job_id, "kind": kind, "status": "running", "events": [], "course_id": None,
                    "plan": None, "error": None, "cost": None, "_mark": GLOBAL_LEDGER.mark()}
    return jobs[job_id]


def _finish_job(job: dict) -> None:
    job["cost"] = GLOBAL_LEDGER.summary(since=job.pop("_mark", 0))["total"]


def _pipeline(job: dict, mode: str) -> ContentPipeline:
    def progress(stage: str, detail: str) -> None:
        job["events"].append({"stage": stage, "detail": detail})
    return ContentPipeline(OUTPUT_ROOT, llm=llm, tts=tts, mode=mode, progress=progress)


def _doc_summary(key: str, doc) -> dict:
    return {"doc_key": key, "title": doc.title, "sections": len(doc.sections), "pages": doc.total_pages,
            "figures": len(doc.figures), "chars": doc.char_count(),
            "outline": [{"id": s.section_id, "heading": s.heading, "level": s.level, "pages": s.pages} for s in doc.sections]}


@app.post("/api/v1/ingest")
async def ingest(file: Optional[UploadFile] = File(None), sources: Optional[List[UploadFile]] = File(None),
                 attachments: Optional[List[int]] = Form(None), links: Optional[List[str]] = Form(None),
                 content: Optional[str] = Form(None),
                 title: Optional[str] = Form(None)):
    """Parse an uploaded PDF/Markdown file or pasted text into sections and figures."""
    pipeline = ContentPipeline(OUTPUT_ROOT, llm=llm, tts=tts, mode="auto")
    if sources:
        if file or content or len(sources) > 32 or (links and len(links) != len(sources)):
            raise HTTPException(400, "请按顺序提供最多 32 份素材及对应原课链接")
        import tempfile
        with tempfile.TemporaryDirectory(dir=UPLOAD_DIR) as tmp:
            files = []
            for i, upload in enumerate(sources):
                name = os.path.basename(upload.filename or "source")
                path = os.path.join(tmp, f"{i}_{name}")
                with open(path, "wb") as out:
                    while part := await upload.read(1024 * 1024):
                        out.write(part)
                files.append((path, name, links[i].strip() if links else ""))
            try:
                key, doc = await asyncio.to_thread(pipeline.ingest_sources, files, title, attachments or ())
            except Exception as e:
                raise HTTPException(400, f"素材解析失败 {e}") from e
        locations = {}
        for src in doc.lesson_sources:
            for ref in src.supplements:
                locations[ref] = "配套教材"
            for ref, start in zip(src.section_ids, src.starts):
                locations[ref] = f"{src.title} · {int(start)//60}:{int(start)%60:02d}" if src.track else src.title
        return {**_doc_summary(key, doc), "locations":locations}
    if file is not None:
        safe = os.path.basename(file.filename or "upload")
        path = os.path.join(UPLOAD_DIR, f"{uuid.uuid4().hex[:8]}_{safe}")
        with open(path, "wb") as f:
            f.write(await file.read())
        try:
            key, doc = pipeline.ingest_file(path, title=title or None)
        except Exception as e:
            raise HTTPException(400, f"could not parse file: {e}")
    elif content and content.strip():
        key, doc = pipeline.ingest_text(content, title=title or None)
    else:
        raise HTTPException(400, "provide a file or content")
    return _doc_summary(key, doc)


class PlanRequest(BaseModel):
    doc_key: str
    mode: str = "auto"


@app.post("/api/v1/plan")
async def plan_course(req: PlanRequest):
    if req.mode == "llm" and llm is None:
        raise HTTPException(400, "mode=llm requested but no LLM is configured on the server")
    job = _new_job("plan")
    pipeline = _pipeline(job, req.mode)
    doc = pipeline.docs.load(req.doc_key)
    if doc is None:
        raise HTTPException(404, "document not found; ingest first")

    async def run() -> None:
        pipeline.begin_run("plan", doc_key=req.doc_key, scope="plan", echo=False)
        job["run_id"] = pipeline.run_id
        try:
            plan = await pipeline.plan(req.doc_key, doc)
            job["plan"] = plan.model_dump(mode="json")
            job["estimate"] = pipeline.estimate_build_cost(plan) if llm else None
            _finish_job(job)
            job["status"] = "done"
            pipeline.end_run("done", course_id=plan.course_id)
        except Exception as e:
            log.exception("plan job %s failed", job["job_id"])
            job["status"] = "error"
            job["error"] = str(e)
            pipeline.end_run("error", error=str(e)[:500])

    asyncio.create_task(run())
    return {"job_id": job["job_id"]}


class BuildRequest(BaseModel):
    doc_key: str
    plan: dict
    mode: str = "auto"


@app.post("/api/v1/build")
async def build_course(req: BuildRequest):
    if req.mode == "llm" and llm is None:
        raise HTTPException(400, "mode=llm requested but no LLM is configured on the server")
    try:
        plan = CourseStructure.model_validate(req.plan)
    except ValidationError as e:
        raise HTTPException(400, f"invalid plan: {e}")
    job = _new_job("build")
    pipeline = _pipeline(job, req.mode)
    doc = pipeline.docs.load(req.doc_key)
    if doc is None:
        raise HTTPException(404, "document not found; ingest first")
    if doc.lesson_sources:
        from src.content.guided import validate
        try:
            validate(doc, plan)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
    pipeline.docs.save_plan(req.doc_key, plan)

    async def run() -> None:
        pipeline.begin_run("build", course_id=plan.course_id, doc_key=req.doc_key, scope="all", echo=False)
        job["run_id"] = pipeline.run_id
        try:
            course_dir = await pipeline.build(doc, plan)
            job["course_id"] = os.path.basename(course_dir)
            _finish_job(job)
            job["status"] = "done"
            pipeline.end_run("done", course_id=plan.course_id)
        except Exception as e:
            log.exception("build job %s failed", job["job_id"])
            job["status"] = "error"
            job["error"] = str(e)
            pipeline.end_run("error", error=str(e)[:500], course_id=plan.course_id)

    asyncio.create_task(run())
    return {"job_id": job["job_id"]}


class GenerateRequest(BaseModel):
    title: Optional[str] = None
    content: str
    mode: str = "auto"  # auto | llm | heuristic


@app.post("/api/v1/generate_course")
async def generate_course(req: GenerateRequest):
    if not req.content.strip():
        raise HTTPException(400, "content is empty")
    if req.mode == "llm" and llm is None:
        raise HTTPException(400, "mode=llm requested but no LLM is configured on the server")
    job_id = uuid.uuid4().hex[:10]
    jobs[job_id] = {"job_id": job_id, "status": "running", "events": [], "course_id": None, "error": None}

    def progress(stage: str, detail: str) -> None:
        jobs[job_id]["events"].append({"stage": stage, "detail": detail})

    async def run() -> None:
        try:
            pipeline = ContentPipeline(OUTPUT_ROOT, llm=llm, tts=tts, mode=req.mode, progress=progress)
            course_dir = await pipeline.run_text(req.content, title=req.title)
            jobs[job_id]["course_id"] = os.path.basename(course_dir)
            jobs[job_id]["status"] = "done"
        except Exception as e:
            log.exception("generation job %s failed", job_id)
            jobs[job_id]["status"] = "error"
            jobs[job_id]["error"] = str(e)

    asyncio.create_task(run())
    return {"job_id": job_id}


@app.get("/api/v1/jobs/{job_id}")
async def get_job(job_id: str):
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return {k: v for k, v in job.items() if not k.startswith("_")}


# ---- feynman round (讲给我听): needs the tutor LLM, degrades honestly without one ----

feynman_sessions: Dict[str, FeynmanSession] = {}


def _feynman_key(learner: str, course_id: str, session_id: str) -> str:
    return f"{learner}/{course_id}/{session_id}"


def _feynman_digest(course, session_id: str) -> str:
    for ch in course.chapters:
        for ss in ch.sessions:
            if ss.session_id == session_id:
                boards = []
                script = store.get_script(course.course_id, session_id)
                if script:
                    boards = [b.markdown.replace("\n", " / ")[:120] for st in script.steps for b in st.boards][:6]
                return f"主题：{ss.title}\n目标：{ss.learning_goal}\n核心概念：{ss.core_concept}\n板书要点：{' | '.join(boards)}"
    return course.title


@app.post("/api/v1/courses/{course_id}/sessions/{session_id}/feynman/start")
async def feynman_start(course_id: str, session_id: str, request: Request, response: Response):
    learner = _learner_id(request, response)
    course = store.get_course(course_id)
    session = course and next((s for s in course.all_sessions() if s.session_id == session_id), None)
    if session is None:
        raise HTTPException(404, "session not found")
    key = _feynman_key(learner, course_id, session_id)
    fs = FeynmanSession(topic=session.title, concept_digest=_feynman_digest(course, session_id))
    compiled = store.get_session(course_id, session_id)
    if compiled:
        fs.boards = {a.board_uid: a.board_content[:480] for a in compiled.actions if a.type == "board"}
        fs.boards = dict(list(fs.boards.items())[:12])
    feynman_sessions[key] = fs
    db = get_db(OUTPUT_ROOT)
    att = db.open_attempt(learner, course_id, session_id) or {}
    attempt_id = att.get("attempt_id") or db.start_attempt(learner, course_id, session_id)
    fs.attempt_id = attempt_id
    return {"round": 0, "max_rounds": MAX_ROUNDS, "prompt": fs.opening(), "llm": llm is not None,
            "attempt_id": attempt_id}


@app.post("/api/v1/courses/{course_id}/sessions/{session_id}/feynman/turn")
async def feynman_turn_endpoint(course_id: str, session_id: str, body: dict, request: Request, response: Response):
    if llm is None:
        raise HTTPException(400, "费曼回合需要配置 LLM（当前服务端未设置任何模型 key）")
    learner = _learner_id(request, response)
    fs = feynman_sessions.get(_feynman_key(learner, course_id, session_id))
    if fs is None:
        raise HTTPException(404, "feynman session not started")
    async with fs.lock:
        if fs.feedback:
            raise HTTPException(409, "本轮已总结，请重新开始")
        return await _submit_explanation(fs, body, course_id, session_id, learner)


async def _submit_explanation(fs, body, course_id, session_id, learner):
    if fs.done:
        raise HTTPException(400, "feynman round limit reached; request a summary")
    explanation = str(body.get("explanation") or "").strip()
    if not explanation:
        raise HTTPException(400, "explanation is empty")
    round_ = await feynman_turn(llm, fs, explanation)
    _save_retelling(get_db(OUTPUT_ROOT), fs, learner, course_id, session_id)
    _record_evidence(course_id, session_id, "feynman_round", None, round_.quality, explanation[:80], learner)
    return {"round": len(fs.rounds), "max_rounds": MAX_ROUNDS,
            "question": round_.question, "vague_point": round_.vague_point, "done": fs.done}


@app.post("/api/v1/courses/{course_id}/sessions/{session_id}/feynman/summary")
async def feynman_summary_endpoint(course_id: str, session_id: str, request: Request, response: Response):
    if llm is None:
        raise HTTPException(400, "费曼回合需要配置 LLM（当前服务端未设置任何模型 key）")
    learner = _learner_id(request, response)
    fs = feynman_sessions.get(_feynman_key(learner, course_id, session_id))
    if fs is None or not fs.rounds:
        raise HTTPException(404, "feynman session has no rounds")
    db = get_db(OUTPUT_ROOT)
    async with fs.lock:
        return await _finish_explanation(fs, db, course_id, session_id, learner)


def _save_retelling(db, fs, learner, course_id, session_id, summary=""):
    db.save_note(learner, course_id, session_id, "retelling", fs.attempt_id,
                 dict(title=fs.topic, summary=summary, feedback=fs.feedback,
                      rounds=[dict(text=r.explanation, question=r.question, gap=r.vague_point) for r in fs.rounds]))


async def _finish_explanation(fs, db, course_id, session_id, learner):
    att = db.attempt(fs.attempt_id)
    if att and att.get("summary") is not None:
        # idempotent: a repeated summary returns the cached verdict, never re-scores
        return {"summary": att["summary"], "rounds": len(fs.rounds), "score": att["score"], "cached": True, **fs.feedback}
    summary, score = await feynman_summary(llm, fs)
    _save_retelling(db, fs, learner, course_id, session_id, summary)
    _record_evidence(course_id, session_id, "feynman_summary", None, score, summary[:80], learner,
                     att.get("attempt_id") if att else None)
    if att:
        db.finish_attempt(att["attempt_id"], summary=summary[:500], score=score)
    return {"summary": summary, "rounds": len(fs.rounds), "score": score, **fs.feedback}


# --------------------------------------------------------------------------- #
# WebSocket
# --------------------------------------------------------------------------- #

class WsTransport:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self._lock = asyncio.Lock()

    async def send(self, message: BaseModel) -> None:
        async with self._lock:
            try:
                if isinstance(message, Ask):
                    message = message.for_student()
                await self.ws.send_text(json.dumps(message.model_dump(mode="json"), ensure_ascii=False))
            except (WebSocketDisconnect, RuntimeError):
                pass


@app.websocket("/api/v1/whiteboard/ws")
async def whiteboard_ws(ws: WebSocket):
    user = access.identity(ws.headers)
    if user == "":
        await ws.close(code=1008)
        return
    await ws.accept()
    transport = WsTransport(ws)
    learner = user or ws.cookies.get("lumen_learner") or ws.cookies.get("hk_learner") or ""
    if len(learner) != 32 or not learner.isascii() or not learner.isalnum():
        learner = uuid.uuid4().hex          # WS-only clients get a session identity too
    get_db(OUTPUT_ROOT).ensure_learner(learner)
    owner = learner if access.student_only() else ""
    runtime = SessionRuntime(transport, store, tutor, tts, os.path.join(LIVE_AUDIO_DIR, owner),
                             live_audio_url=f"/live/{owner}", learner_id=learner)
    await transport.send(ConnectionEstablished(llm_available=llm is not None, tts_engine=tts.name,
                                               learner_id=learner))
    try:
        while True:
            raw = await ws.receive_text()
            try:
                msg = parse_client_message(json.loads(raw))
            except (ValidationError, json.JSONDecodeError) as e:
                await transport.send(ErrorMessage(message=f"bad message: {e}"))
                continue
            await runtime.handle(msg)
    except WebSocketDisconnect:
        pass
    finally:
        await runtime.close()


# --------------------------------------------------------------------------- #
# Static
# --------------------------------------------------------------------------- #

@app.get("/healthz")
async def health():
    try:
        get_db(OUTPUT_ROOT).check_ready()
    except Exception as exc:
        raise HTTPException(503, "storage unavailable") from exc
    return {"status": "ok"}


@app.middleware("http")
async def _no_stale_client(request, call_next):
    """The client is plain ES modules: make browsers revalidate js/css/html so a deploy never
    plays with half-old modules (a cached decorations.js once drew spotlights as circles)."""
    path = request.url.path
    user = access.identity(request.headers)
    if path != "/healthz" and (user == "" or not access.permitted(path)):
        return Response(status_code=403)
    if access.student_only() and path.startswith("/live/"):
        owner = user or request.cookies.get("lumen_learner") or request.cookies.get("hk_learner")
        if not owner or len(path.split("/")) != 4 or not path.startswith(f"/live/{owner}/"):
            return Response(status_code=403)
    response = await call_next(request)
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "private, no-store"
    elif path == "/" or path.endswith((".js", ".css", ".html")):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


app.mount("/live", StaticFiles(directory=LIVE_AUDIO_DIR), name="live")
if os.path.isdir(os.path.join(ROOT, "examples")):  # sample lectures may live in the private content repo
    app.mount("/examples", StaticFiles(directory=os.path.join(ROOT, "examples")), name="examples")
app.mount("/", StaticFiles(directory=CLIENT_DIR, html=True), name="client")
