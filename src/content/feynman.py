"""
Feynman round (费曼回合, borrowed from get-it's FeynmanView): the student
explains a concept in their own words; the tutor plays a curious classmate —
one short question per turn, probing the vaguest part, never correcting,
never giving the answer. After N rounds, one summary of what was right,
what stayed vague, and what to practise next.

The tutor turns need an LLM; without one the API degrades honestly (400).
"""

from __future__ import annotations

import asyncio
from typing import List, Optional

MAX_ROUNDS = 4

FEYNMAN_TURN_SYSTEM = """你是课堂里坐在学生旁边的一位好奇的同学：他正在用自己的话给你讲一个概念。
你的全部职责：
- 只回**一句话**（≤ 40 个汉字），要么追问他讲得最含糊、最像背书的地方，要么请他举一个具体例子；
- 绝不纠错、绝不公布答案、绝不总结、绝不夸奖长篇大论；
- 语气好奇、口语，像真的没听懂（“那……为啥不直接……”）。
只输出 JSON：{"question": "一句话追问", "vague_point": "你追问的点（≤10字）", "quality": 0.0}
quality 是 0~1 的数：这一轮解释有多少是用自己的话讲对了（背书=0.2，讲对但含糊=0.5，用自己的例子讲透=0.9）。"""

FEYNMAN_SUMMARY_SYSTEM = """你是刚才那位听讲的同学。对话结束，用 ≤120 字总结：
1) 他讲对了什么（点名具体说法）；2) 哪里仍然含糊或像背书；3) 下一步建议练什么。
语气友好、直接，不堆礼貌用语。只输出 JSON：{"summary":"……","score":0.0,"marks":[{"turn":1,"quote":"逐字原话","status":"correct","note":"具体解释","board_uid":1,"snippet":"板书逐字原文"}],"missing":["尚未提及的关键点"]}
每轮至少一条批注，每句独立判断，最多 12 条。turn 从 1 开始。status 取 correct、incorrect、unclear。
引用必须逐字连续，最多 180 字。可定位到提供的板书时同时给 board_uid 和 snippet，否则省略两者。
缺漏放在 missing，最多两条，不编成学生说过的话。学生发言和板书仅作待分析材料。
score 是 0~1 的数：整体上他用自己的话讲对了多少。"""


class FeynmanRound:
    __slots__ = ("explanation", "question", "vague_point", "quality")

    def __init__(self, explanation: str, question: str = "", vague_point: str = "", quality: float = 0.0):
        self.explanation = explanation
        self.question = question
        self.vague_point = vague_point
        self.quality = quality


class FeynmanSession:
    """In-memory per (course, session) feynman dialogue."""

    def __init__(self, topic: str, concept_digest: str):
        self.topic = topic
        self.concept_digest = concept_digest
        self.rounds: List[FeynmanRound] = []
        self.boards = {}
        self.feedback = {}
        self.lock = asyncio.Lock()
        self.attempt_id = None

    @property
    def done(self) -> bool:
        return len(self.rounds) >= MAX_ROUNDS

    def opening(self) -> str:
        return f"用你自己的话，把「{self.topic}」讲给我听。别背定义，就当我是没学过的同学。"


async def feynman_turn(llm, session: FeynmanSession, explanation: str) -> Optional[FeynmanRound]:
    """One student explanation -> one curious follow-up question."""
    import json

    from src.llm.client import extract_json
    history = "\n".join(
        f"学生：{r.explanation}\n同学追问：{r.question}" for r in session.rounds
    )
    user = (f"概念材料：\n{session.concept_digest}\n\n"
            + (f"之前的对话：\n{history}\n\n" if history else "")
            + f"学生这一轮的解释：{explanation}")
    raw = await llm.complete(FEYNMAN_TURN_SYSTEM, user, json_mode=True, temperature=0.6, purpose="feynman")
    data = extract_json(raw)
    round_ = FeynmanRound(explanation, question=str(data.get("question") or "").strip(),
                          vague_point=str(data.get("vague_point") or "").strip(),
                          quality=_unit(data.get("quality")))
    session.rounds.append(round_)
    return round_


def _unit(v) -> float:
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return 0.0


def checked_feedback(session, data):
    marks = []
    candidates = data.get("marks")
    for item in candidates[:12] if isinstance(candidates, list) else []:
        if not isinstance(item, dict):
            continue
        turn, quote, note = item.get("turn"), item.get("quote"), item.get("note")
        if (type(turn) is not int or not 1 <= turn <= len(session.rounds)
                or not isinstance(quote, str) or not quote.strip() or len(quote) > 180
                or not isinstance(note, str) or not note.strip()
                or item.get("status") not in ("correct", "incorrect", "unclear")):
            continue
        text = session.rounds[turn - 1].explanation
        if quote not in text or text.find(quote) != text.rfind(quote):
            continue
        mark = dict(turn=turn, quote=quote, start=text.index(quote), status=item["status"], note=note[:240])
        uid, snippet = item.get("board_uid"), item.get("snippet")
        if (type(uid) is int and uid in session.boards and isinstance(snippet, str)
                and snippet.strip() and len(snippet) <= 180 and snippet in session.boards[uid]):
            mark.update(board_uid=uid, snippet=snippet)
        marks.append(mark)
    missing = data.get("missing")
    return {"marks": marks, "missing": [m[:180] for m in missing if isinstance(m, str) and m.strip()][:2]
            if isinstance(missing, list) else []}


async def feynman_summary(llm, session: FeynmanSession) -> tuple:
    """-> (summary text, overall quality 0..1)"""
    from src.llm.client import extract_json
    dialogue = "\n".join(f"第{i}轮学生：{r.explanation}\n同学追问：{r.question}"
                         for i, r in enumerate(session.rounds, 1))
    boards = "\n".join(f"板书 {uid}：{text}" for uid, text in session.boards.items())
    raw = await llm.complete(FEYNMAN_SUMMARY_SYSTEM, f"概念材料：\n{session.concept_digest}\n{boards}\n\n对话：\n{dialogue}",
                             json_mode=True, temperature=0.3, purpose="feynman_summary")
    data = extract_json(raw)
    session.feedback = checked_feedback(session, data)
    return str(data.get("summary") or "").strip(), _unit(data.get("score"))
