import { element, button } from "./elements.js";
import { topics } from "./lab-quiz.js";

const label = step => topics[step.kind][0] + (step.inverse ? " · 反求参数" : " · 读图计算");

function report(box, data) {
  box.replaceChildren();
  if (!data.steps.length) {
    element(box, "p", data.revision ? "此版本已暂停任务。" : "尚未发布任务。");
    return;
  }
  element(box, "strong", "第 " + data.revision + " 版 · 同一批学生的前两次作答");
  element(box, "p", "按学习身份配对，访客按浏览器记录。同一主题和方向仅比较前两题。只答一题的账号不参与两次正确率计算。含自由练习和教师试做，不能据此推断教学效果或长期记忆。");
  for (const step of data.steps) {
    const row = element(box, "section");
    element(row, "b", label(step));
    element(row, "p", `已作答 ${step.started} 人 · 完成复测 ${step.paired} 人`);
    if (!step.paired) continue;
    const rate = n => Math.round(100 * n / step.paired) + "%";
    element(row, "p", `首次正确率 ${rate(step.initial)} → 复测 ${rate(step.retest)} · 错转对 ${step.recovered} 人 · 对转错 ${step.regressed} 人`);
  }
}

export function mountLabEditor(panel, course, refresh) {
  if (panel.course === course) return;
  panel.course = course;
  panel.hidden = false;
  panel.open = false;
  const host = panel.querySelector("div");
  host.replaceChildren();
  const url = "/api/v1/courses/" + course.course_id + "/lab-plan";
  const status = element(host, "p");
  status.setAttribute("role", "status");
  const editor = element(host, "div"), viewer = element(host, "div");
  let draft = [], revision = null;

  function render() {
    editor.replaceChildren();
    element(editor, "b", "任务草稿 · 当前版本 " + revision);
    element(editor, "p", "按顺序添加实验。发布会创建新版本，原版报告保留。移除全部项目再发布可暂停任务。");
    draft.forEach((step, i) => {
      const row = element(editor, "section");
      element(row, "strong", (i+1) + ". " + label(step));
      const note = element(row, "input");
      Object.assign(note, {value:step.instruction, maxLength:120, placeholder:"练习提示（可选）"});
      note.setAttribute("aria-label", "第 " + (i+1) + " 项提示");
      note.oninput = () => { step.instruction = note.value; };
      for (const [text, delta] of [["上移",-1],["下移",1]]) {
        const j = i + delta;
        button(row, text, () => {
          [draft[i],draft[j]] = [draft[j],draft[i]];
          render();
        }).disabled = j < 0 || j >= draft.length;
      }
      button(row, "移除", () => { draft.splice(i,1); render(); });
    });
    const choices = element(editor, "select");
    choices.setAttribute("aria-label", "选择实验任务");
    const available = Object.keys(topics).flatMap(kind =>
      [false,true].map(inverse => ({kind,inverse,instruction:""}))
    ).filter(s => !draft.some(t => t.kind === s.kind && t.inverse === s.inverse));
    available.forEach((s,i) => choices.add(new Option(label(s),String(i))));
    button(editor, "添加", () => { draft.push(available[choices.value]); render(); }).disabled = !available.length;
    button(editor, draft.length ? "发布新版本" : "暂停任务", () => load(true)).disabled = !revision && !draft.length;
    button(editor, "重新载入并放弃草稿", () => load()).classList.add("secondary");
  }

  async function load(publish=false, version=null) {
    if (host.inert) return;
    host.inert = true;
    status.textContent = "正在加载…";
    try {
      if (publish) {
        const saved = await fetch(url, {method:"PUT",headers:{"Content-Type":"application/json"},
          body:JSON.stringify({revision,steps:draft})});
        if (!saved.ok) throw new Error(saved.status === 409 ? "版本冲突，请重新载入后再编辑" : "发布失败");
        if (panel.course !== course) return;
        refresh();
      }
      const res = await fetch(version == null ? url : url + "?revision=" + version);
      if (!res.ok) throw new Error(publish ? "已发布，报告读取失败，请重新载入" : "版本读取失败");
      const data = await res.json();
      if (panel.course !== course) return;
      if (version == null) {
        revision = data.revision;
        draft = data.steps.map(({kind,inverse,instruction}) => ({kind,inverse,instruction}));
        render();
      }
      viewer.replaceChildren();
      if (revision) {
        const input = element(viewer, "input");
        Object.assign(input,{type:"number",min:1,max:revision,value:data.revision});
        input.setAttribute("aria-label","报告版本");
        button(viewer,"查看或刷新报告",()=>{ if (input.reportValidity()) load(false,input.value); });
      }
      report(element(viewer,"div"),data);
      status.textContent = publish ? "已发布第 " + revision + " 版" : "";
    } catch (e) {
      if (panel.course === course) status.textContent = e.message;
    } finally {
      if (panel.course === course) host.inert = false;
    }
  }
  host.inert = false;
  panel.ontoggle = () => { if (panel.open && revision == null) load(); };
}
