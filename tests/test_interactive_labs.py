import pytest

from src.content.compiler import compile_session
from src.content.pipeline import ContentPipeline
from src.content.widget_generator import static_check
from src.protocol.session import SessionScript, StepSpec, WidgetSpec
from src.tts.engine import SilentEngine


@pytest.mark.parametrize("lab,change", [
    (dict(kind="perimeter", perimeter=12, width=3), dict(width=2)),
    (dict(kind="ohm", voltage=6, resistance=12), dict(voltage=0, resistance=20)),
])
async def test_lab_compiles_offline_with_teacher_control(tmp_path, lab, change):
    widget = WidgetSpec(kind="explorable", lab=lab, controls=[dict(op="set", payload=change, at_ms=300)])
    script = SessionScript(course_id="c", session_id="s", title="Example",
                           steps=[StepSpec(spoken_text="调整参数", widget=widget)])
    authored = compile_session(script, {}, "authored")
    pipeline = ContentPipeline(str(tmp_path), tts=SilentEngine())
    await pipeline._fill_widgets(script, str(tmp_path))
    generated = compile_session(script, {}, "llm")
    for session in (authored, generated):
        action = next(a for a in session.actions if a.type == "generated_animation")
        assert action.html == script.steps[0].widget.html
        assert static_check(action.html, "explorable") is None
        assert "__LAB_CONFIG__" not in action.html
        assert action.controls[0].payload == change and action.controls[0].at_ms == 300


@pytest.mark.parametrize("lab", [
    dict(kind="ohm", voltage=6, resistance=0),
    dict(kind="ohm", voltage=24.5, resistance=12),
    dict(kind="perimeter", perimeter=12, width=6),
    dict(kind="perimeter", perimeter=12, width=1.1),
    dict(kind="perimeter", perimeter=12, width=1, height=3),
])
def test_invalid_lab_settings(lab):
    with pytest.raises(ValueError):
        WidgetSpec(kind="explorable", lab=lab)


@pytest.mark.parametrize("change", [dict(perimeter=14), dict(width=6), dict(width="2"), dict(width=-1)])
def test_controls_preserve_invariants(change):
    with pytest.raises(ValueError):
        WidgetSpec(kind="explorable", lab=dict(kind="perimeter", perimeter=12, width=3),
                   controls=[dict(op="set", payload=change)])


def test_lab_cannot_give_away_prediction():
    from src.protocol.session import QuestionSpec

    step = StepSpec(beat="poe", spoken_text="猜一猜",
                    question=QuestionSpec(question="变吗？", options=["变", "不变"], correct_index=1),
                    widget=WidgetSpec(kind="explorable", lab=dict(kind="perimeter", perimeter=12, width=3)))
    with pytest.raises(ValueError, match="after the prediction"):
        compile_session(SessionScript(course_id="c", session_id="s", title="T", steps=[step]), {}, "authored")
