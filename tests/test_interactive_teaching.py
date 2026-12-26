import pytest

from src.content.curriculum_planner import PlannedCourse, _assign_ids
from src.content.document_parser import parse_markdown
from src.content.feynman import FeynmanRound, FeynmanSession, checked_feedback
from src.content.session_synthesizer import _apply_plan, _header
from src.llm.client import _sampling
from src.protocol.session import StepSpec


@pytest.mark.parametrize("kind,task", [("concept", "新现象"), ("problem", "变式"), ("history", "推演"),
                                       ("practice", "修复"), ("recall", "两次主动回忆"), (None, None)])
def test_lesson_task_survives_planning(kind, task):
    session = dict(title="例", learning_goal="目标", core_concept="概念",
                   segments=[dict(title="步骤", intent="观察", beat="poe")])
    if kind:
        session.update(lesson_kind=kind)
    plan = PlannedCourse(title="合成示例", chapters=[dict(title="第一章", sessions=[session])])
    course = _assign_ids(plan, parse_markdown("# 标题\n## 示例\n内容"), "llm")
    outline = course.all_sessions()[0]
    header = _header(outline, course)
    assert task in header if task else "全节教学任务" not in header
    assert _apply_plan([StepSpec(spoken_text="试一试")], outline)[0].beat == "poe"


def test_feedback_is_bound_to_student_words_and_board():
    fs = FeynmanSession("主题", "")
    fs.boards = {4: "板书的原文"}
    fs.rounds.append(FeynmanRound("🟢快慢快"))
    item = dict(turn=1, quote="慢", status="unclear", note="为什么", board_uid=4, snippet="原文")
    invalid = [dict(item, **change) for change in (dict(turn=2), dict(status="other"),
                                                   dict(quote="快"), dict(quote="虚构"))]
    feedback = checked_feedback(fs, dict(marks=[item, *invalid], missing=["理由"]))
    assert feedback == {"marks": [dict(item, start=2)], "missing": ["理由"]}
    for change in (dict(board_uid=3), dict(snippet="虚构")):
        mark = checked_feedback(fs, dict(marks=[dict(item, **change)]))["marks"][0]
        assert "snippet" not in mark and "board_uid" not in mark


def test_model_budget_options():
    assert _sampling("gpt-6.1-terra", 500, 0.3) == {"max_completion_tokens": 500}
    assert _sampling("other", 500, 0.3) == {"max_tokens": 500, "temperature": 0.3}


def test_board_selection_tracks_compiled_page():
    from src.content.compiler import compile_session
    from src.protocol.session import BoardSpec, SessionScript

    script = SessionScript(session_id="s", course_id="c", title="T", steps=[
        StepSpec(spoken_text="一", boards=[BoardSpec(markdown="同名")]),
        StepSpec(spoken_text="二", boards=[BoardSpec(markdown="同名")], new_page_title="下一页"),
    ])
    session = compile_session(script, {}, "authored")
    assert [a.page_id for a in session.actions if a.type == "board"] == ["page-1", "page-2"]


@pytest.mark.parametrize("replies", [["one"], ["", "ok"], ["ok", "a" * 181]])
def test_choice_feedback_requires_one_short_reply_per_option(replies):
    from src.protocol.session import QuestionSpec

    with pytest.raises(ValueError, match="short reply"):
        QuestionSpec(question="Q", options=["A", "B"], correct_index=1, replies=replies)


async def test_simulator_rejects_empty_open_answer():
    from tools.sim_student import Student

    class EmptyAnswer:
        async def complete(self, *args, **kwargs):
            return '{"answer":"  "}'

    with pytest.raises(ValueError, match="empty open answer"):
        await Student(EmptyAnswer(), "standard").answer_open([], {"question": "why?"})
