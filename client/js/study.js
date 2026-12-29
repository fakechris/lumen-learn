import { showLabProgress } from "./lab-quiz.js";
import { showTransfers } from "./transfer.js";
import { renderExam } from "./exam.js";

import { element, button } from "./elements.js";

async function post(path) {
  const res = await fetch(path, { method: "POST" });
  const data = await res.json();
  if (!res.ok) throw new Error(data.detail || "请求失败");
  return data;
}

function drill(host, { ref, data }) {
  element(host, "b", "模型推测 · " + data.category);
  element(host, "p", `原题：${data.source} · 你的回答：${data.response}`);
  element(host, "p", data.reason);
  element(host, "p", data.hint);
  element(host, "strong", "变式自测（不计分） · " + data.stem);
  const choices = element(host, "div"), feedback = element(host, "p");
  data.options.forEach((text, i) => button(choices, text, async () => {
    choices.inert = true;
    try {
      const d = await post(`/api/v1/mistakes/${ref}/check?choice=${i}`);
      feedback.textContent = (d.correct ? "答对了 · " : "再想想 · ") + d.explanation;
    } catch (e) { feedback.textContent = e.message; }
    finally { choices.inert = false; }
  }));
}

export function addDiagnosis(parent, card) {
  const box = element(parent, "div");
  const b = button(box, "用模型分析错因与出题", async () => {
    b.disabled = true;
    try {
      const note = await post(`/api/v1/mistakes/${card.event_id}/drill`);
      box.replaceChildren();
      drill(box, note);
    } catch (e) {
      b.disabled = false;
      b.textContent = e.message + " · 重试";
    }
  });
}

export async function showStudy(host, app, course) {
  host.replaceChildren();
  const stamp = host.stamp = Symbol();
  try {
    const res = await fetch(`/api/v1/courses/${course.course_id}/study`);
    if (!res.ok) throw new Error("学习记录读取失败");
    const { path, history, transfers, can_generate, labs } = await res.json();
    if (host.stamp !== stamp || !path.length) return;
    const start = (s) => app.startSession(s.sid, null, { level: s.level, skipEntry: s.level !== "standard" });
    const names = { novice: "补讲", standard: "学习", fast: "快进" };
    const top = path[0];
    element(host, "b", `下一步 · ${top.title}`);
    button(host, names[top.level], () => start(top));
    element(host, "small", top.reason);
    showLabProgress(host, labs, document.getElementById("labs"));
    showTransfers(host, transfers, can_generate, app, course);
    const report = element(host, "details");
    element(report, "summary", "学习报告与推荐顺序");
    element(report, "p", "优先补弱，再按课程顺序学习新内容。最近十次课后练习从左到右，✓ 表示独立答对，○ 表示答错或用过提示。");
    for (const row of path) {
      const line = element(report, "section");
      button(line, names[row.level], () => start(row));
      element(line, "strong", row.title);
      const stats = row.count ? `课后练习独立答对 ${row.independent}/${row.count} 次` : "尚无课后练习记录";
      element(line, "p", `${row.concept || ""} · ${row.reason} · ${stats}`);
      element(line, "span", row.recent.map(ok => ok ? "✓" : "○").join(" "));
    }
    if (!history.length) return;
    const notes = element(host, "details");
    element(notes, "summary", "跨课程学习记录 · 最近 " + history.length + " 条");
    for (const note of history) {
      const entry = element(notes, "details"), d = note.data;
      const date = new Date(note.updated * 1000).toLocaleDateString();
      element(entry, "summary", [date, note.course_id, d.title, note.kind === "exam" ? (d.results ? "模拟成绩 " + d.score + "/" + d.items.length : "继续考试") : note.kind === "drill" ? "错因" : "复述"].join(" · "));
      if (note.kind === "exam") {
        entry.addEventListener("toggle", () => {
          if (entry.open && !entry.querySelector("form")) renderExam(element(entry, "div"), note.ref, d, () => app.openHome());
        });
      } else if (note.kind === "drill") drill(entry, note);
      else {
        for (const r of d.rounds) {
          element(entry, "p", "我说 · " + r.text);
          if (r.gap || r.question) element(entry, "p", [r.gap, r.question].filter(Boolean).join(" · "));
        }
        if (d.summary) element(entry, "strong", d.summary);
        for (const m of d.feedback.marks || []) element(entry, "p", `「${m.quote}」${m.note}`);
        for (const gap of d.feedback.missing || []) element(entry, "p", "待补充 · " + gap);
      }
    }
  } catch (e) { if (host.stamp === stamp) host.textContent = e.message; }
}
