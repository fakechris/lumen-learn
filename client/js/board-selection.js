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
    const body = e.target.closest(".wb-card.revealed .wb-card-content, .wb-card.revealed .figure");
    if (!body) { warn("请在已显示的板书或图形内拖动"); return; }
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
    const rect = bounds(e);
    drag = null;
    oval.remove();
    const board = body.closest(".wb-card").sourceBoard;
    if (!board || rect.w < 5 || rect.h < 5) { warn("请扩大圈选范围"); return; }
    const base = { board_uid: board.board_uid, page_id: board.page_id, step_id: board.step_id };
    if (board.type === "illustration" || board.type === "graph") {
      const box = (body.querySelector("img, svg") || body).getBoundingClientRect();
      const percent = n => Math.max(0, Math.min(100, Math.round(100 * n)));
      const region = [percent((rect.x-box.left)/box.width), percent((rect.y-box.top)/box.height),
        percent((rect.x+rect.w-box.left)/box.width), percent((rect.y+rect.h-box.top)/box.height)];
      if (!(region[0] < region[2] && region[1] < region[3])) { warn("请圈选图中的区域"); return; }
      const label = board.type === "graph" ? board.title || "流程图" : board.caption || "示意图";
      clear();
      selected({ ...base, page_id:"visual", region, labels:diagramLabels(body, rect), start:0, quote:[...label].slice(0,480).join("") });
      return;
    }
    const match = readOval(body, rect, board.board_content || "");
    if (!match) {
      warn("请圈选能唯一定位的连续内容，最多 480 字，可包含多行和公式");
      return;
    }
    clear();
    selected({ ...base, ...match });
  });
  return { clear, start() { canvas.classList.add("selecting"); } };
}

// Map the first and last hit to one contiguous, unmodified Markdown excerpt.
// KaTeX exposes the original TeX once in its MathML annotation.
function readOval(body, {x, y, w, h}, raw) {
  const nodes = document.createTreeWalker(body, NodeFilter.SHOW_TEXT);
  const range = document.createRange(), pieces = [];
  const hit = r => r.width && r.height && r.right >= x && r.left <= x+w && r.bottom >= y && r.top <= y+h;
  for (let node; (node = nodes.nextNode());) {
    const parent = node.parentElement;
    if (parent.closest("svg, script, style")) continue;
    const math = parent.closest(".katex");
    if (math) {
      if (parent.matches("annotation") && hit(math.getBoundingClientRect())) pieces.push(node.data.trim());
      continue;
    }
    let offset = 0, run = "";
    for (const char of node.data) {
      range.setStart(node, offset);
      offset += char.length;
      range.setEnd(node, offset);
      const r = range.getBoundingClientRect();
      if (hit(r) && ((r.left+r.width/2-x)*2/w-1)**2 + ((r.top+r.height/2-y)*2/h-1)**2 <= 1) {
        run += char;
      } else if (run) { pieces.push(run.trim()); run = ""; }
    }
    if (run) pieces.push(run.trim());
  }
  return mapExcerpt(raw, pieces.filter(Boolean));
}

export function mapExcerpt(raw, parts) {
  if (!parts.length) return null;
  const matches = [];
  for (let i = raw.indexOf(parts[0]); i >= 0; i = raw.indexOf(parts[0], i+1)) {
    let end = i + parts[0].length;
    for (const part of parts.slice(1)) {
      const pos = raw.indexOf(part, end);
      if (pos < 0 || pos - i > 960) { end = -1; break; }
      end = pos + part.length;
    }
    if (end < 0) continue;
    const quote = raw.slice(i, end);
    if ([...quote].length <= 480) matches.push({start:[...raw.slice(0,i)].length, quote});
    if (matches.length > 1) return null;
  }
  return matches[0] || null;
}

function diagramLabels(body, { x, y, w, h }) {
  const labels = new Set();
  for (const el of body.querySelectorAll("svg text, svg foreignObject .nodeLabel")) {
    const box = el.getBoundingClientRect();
    if (!box.width || !box.height || el.checkVisibility?.({ opacityProperty:true, visibilityProperty:true }) === false) continue;
    const dx = (2 * (box.left - x) + box.width) / w - 1;
    const dy = (2 * (box.top - y) + box.height) / h - 1;
    if (dx * dx + dy * dy > 1) continue;
    const label = el.textContent.trim().replace(/\s+/g, " ");
    if (label && [...label].length <= 80) labels.add(label);
    if (labels.size === 6) break;
  }
  return [...labels];
}
