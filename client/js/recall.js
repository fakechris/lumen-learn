import { addDiagnosis } from "./study.js";
export async function showRecall(host, app, course) {
  const stamp = Symbol();
  host.request = stamp;
  host.hidden = true;
  host.replaceChildren();
  try {
    const res = await fetch(`/api/v1/courses/${course.course_id}/recall`);
    if (!res.ok) throw new Error("复习记录加载失败");
    const plan = await res.json();
    if (host.request !== stamp || !plan.cards.length) return;
    const due = plan.cards.filter(c => c.ready);
    const weak = plan.cards.filter(c => c.weak && c.review_id);
    const make = (parent, tag, text) => {
      const el = document.createElement(tag);
      el.textContent = text;
      parent.append(el);
      return el;
    };
    const action = (parent, title, cards) => {
      const btn = make(parent, "button", title);
      btn.className = "pill btn";
      btn.onclick = async () => {
        btn.disabled = true;
        try {
          await app.exercises.review(course.course_id, cards, () => app.openHome());
        } catch (e) { app.toast(e.message, true); }
        finally { btn.disabled = false; }
      };
    };
    const row = make(host, "header", "");
    const label = make(row, "div", "");
    label.className = "recall-heading";
    make(label, "small", "原题复习");
    make(label, "b", `到期 ${plan.due} 题 · 薄弱 ${plan.weak} 题`);
    if (due.length) action(row, "开始复习", due);
    if (weak.length && weak.some(c => !c.ready)) action(row, "重练薄弱题", weak);
    const details = make(host, "details", "");
    const next = plan.cards.map(c => c.due).sort()[0];
    make(details, "summary", due.length ? "查看题目和上次作答" : `下次复习 ${next} · 查看安排`);
    for (const card of plan.cards) {
      const line = make(details, "div", "");
      const content = make(line, "div", "");
      make(content, "small", `${card.title} · ${card.last_day} ${card.reason} · 累计错 ${card.misses} 次`);
      make(content, "p", card.stem);
      if (card.reason === "上次答错") addDiagnosis(content, card);
      if (card.review_id) action(line, card.ready ? "复习" : "重练", [card]);
      else make(line, "small", card.due);
    }
    host.hidden = false;
  } catch (e) {
    if (host.request === stamp) { host.textContent = e.message; host.hidden = false; }
  }
}
