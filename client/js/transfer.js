import { button, element } from "./elements.js";

async function request(path) {
  const res = await fetch("/api/v1/" + path, { method:"POST" });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || "请求失败");
  return data;
}

function verdict(host, item) {
  element(host, "strong", item.correct ? "新题答对了" : "这次还没答对");
  element(host, "p", "你的选择 · " + item.options[item.choice]);
  if (!item.correct) element(host, "p", "正确选项 · " + item.options[item.answer]);
  element(host, "p", item.explanation);
}

function present(host, item, app, course) {
  host.replaceChildren();
  element(host, "p", item.stem);
  const choices = element(host, "div");
  const status = element(host, "p", "模型出题并复核 · 只记录首次选择，结果与原题分开。");
  item.options.forEach((o, i) => button(choices, o, async () => {
    choices.inert = true;
    try {
      const result = await request(`transfer/${item.id}/submit?choice=${i}`);
      if (!host.isConnected) return;
      choices.remove();
      status.remove();
      verdict(host, result);
      if (!result.correct) {
        element(host, "p", "明天可再试一道不同的新题。");
      }
      document.getElementById("sprint").checked?.(host.closest("section").dataset.event);
      button(host, "更新学习报告", () => {
        if (app.course === course) app.openHome();
      });
    } catch (e) { status.textContent = e.message; choices.inert = false; }
  }));
}

export function showTransfers(parent, cards, enabled, app, course) {
  if (!cards.length) return;
  const list = element(parent, "details");
  list.className = "transfer";
  const ready = cards.filter(c => c.status === "ready").length;
  const passed = cards.filter(c => c.status === "passed").length;
  element(list, "summary", `隔天换题 · 可测 ${ready} · 已答对新题 ${passed}/${cards.length}`);
  list.open = ready > 0;
  element(list, "p", "换个场景再试，看看能否用上同一个方法。新题不会覆盖原题记录。");
  for (const card of cards) {
    const row = element(list, "section");
    row.dataset.event = card.event;
    element(row, "strong", card.title);
    const last = card.attempts.at(-1);
    const exercise = element(row, "div");
    if (card.status === "ready") {
      if (last && !last.answered) present(exercise, last, app, course);
      else if (!enabled) element(exercise, "p", "生成新题需要配置模型。");
      else {
        const status = element(exercise, "p", "将题目材料发送给当前模型，两次调用分别出题和独立求解。");
        const launch = button(exercise, "生成并复核新题", async () => {
          launch.disabled = true;
          status.textContent = "正在出题并复核答案…";
          try {
            const item = await request(`mistakes/${card.event}/transfer`);
            present(exercise, item, app, course);
          } catch (e) { status.textContent = e.message; launch.disabled = false; }
        });
      }
    } else if (card.status === "passed") element(row, "p", last.answered + " · 换题答对");
    else element(row, "p", card.due + " 可复测");
    const trail = element(row, "details");
    element(trail, "summary", "查看原错题与复测记录");
    element(trail, "p", card.source);
    for (const result of card.attempts.filter(a => a.answered)) {
      element(trail, "p", result.answered + " · " + result.stem);
      verdict(trail, result);
    }
  }
}
