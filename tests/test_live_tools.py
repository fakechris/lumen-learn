import pytest
from pydantic import ValidationError

from src.content.widget_generator import render_lab
from src.protocol.actions import BoardSelection, Graph, Illustration
from src.protocol.session import WidgetSpec
from src.runtime.session_runtime import selection_focus


@pytest.mark.parametrize("lab", [dict(kind="binary", number=13),
                                  dict(kind="map_scale", distance=3, denominator=100000)])
def test_more_labs(lab):
    spec = WidgetSpec(lab=lab, kind="explorable")
    assert lab["kind"] in render_lab(spec)
    with pytest.raises(ValidationError):
        WidgetSpec(lab={**lab, "number": 300}, kind="explorable")


@pytest.mark.parametrize("board", [Illustration(board_uid=2, step_id=3, caption="示例图"),
                                    Graph(board_uid=2, step_id=3, title="示例图", mermaid="graph TD; A-->B")])
def test_visual_focus(board):
    sel = BoardSelection(board_uid=2, page_id="visual", step_id=3, start=0, quote="示例图", region=(1,2,30,40))
    assert "左上(1%,2%)" in selection_focus(board, sel)
    for change in (dict(region=(0,1,0,8)), dict(region=(1,2,101,30)), dict(quote="伪造"), dict(step_id=4)):
        assert not selection_focus(board, sel.model_copy(update=change))


def test_first_socket_uses_http_identity(monkeypatch, tmp_path):
    import server.app as server
    from fastapi.testclient import TestClient
    monkeypatch.setattr(server, "OUTPUT_ROOT", str(tmp_path))
    monkeypatch.setattr(server, "llm", None)
    client = TestClient(server.app)
    response = client.get("/api/v1/capabilities")
    assert "no-store" in response.headers["cache-control"]
    with client.websocket_connect("/api/v1/whiteboard/ws") as socket:
        assert socket.receive_json()["learner_id"] == client.cookies["lumen_learner"]


@pytest.mark.parametrize("board", [
    Illustration(board_uid=2, step_id=3, caption="图", svg='<svg xmlns="http://www.w3.org/2000/svg"><text>电<tspan>源</tspan></text></svg>'),
    Graph(board_uid=2, step_id=3, title="图", mermaid='graph TD; A["电源"]-->B[电阻]'),
])
def test_visual_evidence(board):
    data = dict(board_uid=2, page_id="visual", step_id=3, start=0, quote="图", region=(1, 2, 30, 40))
    focus = selection_focus(board, BoardSelection(**data, labels=["电源", "伪造", "电"]))
    assert "位置由客户端提供" in focus and "['电源']" in focus and "伪造" not in focus
    for labels in [["x"]*7, ["x"*81]]:
        with pytest.raises(ValidationError):
            BoardSelection(**data, labels=labels)
