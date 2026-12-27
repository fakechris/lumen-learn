// Drag an oval in viewport coordinates. Only quote text we can map back
// unambiguously to the original Markdown. Never send pixels as evidence.
export function installBoardSelection(canvas, selected, warn) {
  const oval = document.createElement("div");
  oval.className = "selection-oval";
  let drag;
  function clear() {
    drag = null;
    oval.remove();
    canvas.classList.remove("selecting");
  }
  canvas.addEventListener("pointerdown", e => {
    if (!canvas.classList.contains("selecting") || !e.isPrimary || e.button !== 0) return;
    const body = e.target.closest(".wb-card.revealed .wb-card-content");
    if (!body) { warn("请在已显示的文字板书内拖动"); return; }
    e.preventDefault();
    canvas.setPointerCapture(e.pointerId);
    drag = { body, x: e.clientX, y: e.clientY, id: e.pointerId };
  });
  function bounds(e) {
    const x = Math.min(e.clientX, drag.x), y = Math.min(e.clientY, drag.y);
    return { x, y, w: Math.abs(e.clientX - drag.x), h: Math.abs(e.clientY - drag.y) };
  }
  canvas.addEventListener("pointermove", e => {
    if (drag?.id !== e.pointerId) return;
    const { x, y, w, h } = bounds(e);
    Object.assign(oval.style, { left: x+"px", top: y+"px", width: w+"px", height: h+"px" });
    document.body.append(oval);
  });
  canvas.addEventListener("pointercancel", () => { drag = null; oval.remove(); });
  canvas.addEventListener("pointerup", e => {
    if (drag?.id !== e.pointerId) return;
    const { body } = drag;
    const quote = readOval(body, bounds(e));
    drag = null;
    oval.remove();
    const board = body.closest(".wb-card").sourceBoard;
    const raw = board?.board_content || "";
    const start = raw.indexOf(quote);
    if (!quote || start < 0 || raw.lastIndexOf(quote) !== start || [...quote].length > 180) {
      warn("请重圈同一行连续文字，包含能区分位置的上下文（最多 180 字）");
      return;
    }
    clear();
    selected({ board_uid: board.board_uid, page_id: board.page_id, step_id: board.step_id,
      start: [...raw.slice(0, start)].length, quote });
  });
  return { clear, start() { canvas.classList.add("selecting"); } };
}

function readOval(body, {x, y, w, h}) {
  if (w < 5 || h < 5) return "";
  const nodes = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  const range = document.createRange();
  let text = "", line;
  for (let node; (node = nodes.nextNode());) {
    if (node.parentElement.closest(".katex, svg, script, style")) continue;
    let offset = 0;
    for (const char of node.data) {
      range.setStart(node, offset);
      offset += char.length;
      range.setEnd(node, offset);
      const r = range.getBoundingClientRect();
      if (!r.width || !r.height) continue;
      const cy = r.top + r.height / 2;
      if (((r.left + r.width / 2 - x) * 2 / w - 1) ** 2 + ((cy - y) * 2 / h - 1) ** 2 > 1) continue;
      if (line != null && Math.abs(cy - line) > r.height * .65) return "";
      line = cy;
      text += char;
    }
  }
  return text.trim();
}
