import { element, button } from "./elements.js";

async function post(url, body) {
  const res = await fetch(url, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
  const data = await res.json();
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "请检查输入");
  return data;
}

export function showExam(app, course) {
  const panel = document.querySelector("#exam > div");
  if (panel.course === course) return;
  panel.course = course;
  panel.replaceChildren();
  element(panel, "p", "抽取课后单选题，薄弱题和到期题优先。题库不足时按实际题量出卷。模拟成绩单独保存。");
  const scope = element(panel, "details");
  element(scope, "summary", "选择小节（默认全课）");
  for (const s of app.sessions) {
    const label = element(scope, "label");
    const box = element(label, "input");
    box.type = "checkbox";
    box.value = s.session_id;
    label.append(s.title);
  }
  const count = element(element(panel, "label", "题量 "), "input");
  Object.assign(count, { type: "number", min: 1, max: 30, value: 10, required: true });
  const build = button(panel, "开始组卷", async () => {
    if (!count.reportValidity()) return;
    const sessions = [...scope.querySelectorAll(":checked")].map(el => el.value);
    build.disabled = true;
    try {
      const data = await post(`/api/v1/courses/${course.course_id}/exam`, {sessions, count: Number(count.value)});
      result.replaceChildren();
      renderExam(result, data.ref, data, () => app.openHome());
    } catch (e) { result.textContent = e.message; }
    finally { build.disabled = false; }
  });
  const result = element(panel, "div");
}

export function renderExam(host, ref, data, done) {
  host.replaceChildren();
  const form = element(host, "form");
  element(form, "h4", data.results ? `得分 ${data.score} / ${data.items.length}` : `共 ${data.items.length} 道 · 全部作答后交卷`);
  data.items.forEach((q, i) => {
    const row = element(form, "fieldset"), r = data.results?.[i];
    element(row, "legend", `${i+1}. ${q.title} · ${q.reason}`);
    element(row, "p", q.stem);
    q.options.forEach((option, index) => {
      const label = element(row, "label");
      const input = element(label, "input");
      Object.assign(input, {type:"radio", name:"q"+i, value:index, required:true, disabled:!!r, checked:r?.choice===index});
      label.append(option);
    });
    if (r) element(row, "p", (r.correct ? "答对了" : "正确答案：" + q.options[r.answer]) + " · " + r.explanation);
  });
  if (data.results) return;
  const submit = element(form, "button", "交卷");
  submit.className = "pill btn";
  const message = element(form, "p");
  form.onsubmit = async e => {
    e.preventDefault();
    submit.disabled = true;
    try {
      const values = new FormData(form);
      const choices = data.items.map((_, i) => Number(values.get("q"+i)));
      const result = await post(`/api/v1/exams/${ref}/submit`, {choices});
      renderExam(host, ref, result);
      done?.();
    } catch (err) { message.textContent = err.message; submit.disabled = false; }
  };
}
