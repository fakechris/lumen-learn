import { element, button } from "./elements.js";
import { createWidgetFrame } from "./widgets.js";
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
  element(box, "p", "间隔复习按每人每档首次作答统计，跨章迁移按每人首次挑战统计。仅含本版内新出的题。");
  for (const [i, step] of data.steps.entries()) {
    const row = element(box, "section");
    element(row, "b", label(step));
    element(row, "p", `已作答 ${step.started} 人 · 完成复测 ${step.paired} 人`);
    const evidence = data.outcomes[i];
    if (evidence.transfers) element(row, "p", `跨章迁移答对 ${evidence.passed}/${evidence.transfers} 人`);
    for (const interval of evidence.intervals) {
      element(row, "p", `间隔 ${interval.days} 天答对 ${interval.hits}/${interval.tested} 人`);
    }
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
  const editor = element(host, "div"), previews = element(host, "div"), viewer = element(host, "div");
  let draft = [], revision = null;

  async function generate() {
    host.inert = true;
    status.textContent = "正在按课程生成实验…";
    try {
      const res = await fetch(url + "/draft");
      if (!res.ok) throw new Error("生成实验失败");
      const {experiments} = await res.json();
      if (panel.course !== course) return;
      previews.replaceChildren();
      if (!experiments.length) {
        status.textContent = "没有匹配的实验。可手动选择主题，或在小节中设置 lab_topics。";
        return;
      }
      element(previews, "b", "按课程规则生成 · 预览参数仅供试做，学生作答时重新抽取");
      for (const item of experiments) {
        const card = element(previews, "details");
        const name = topics[item.steps[0].kind][0];
        element(card, "summary", name + " · " + item.chapter + " / " + item.lesson);
        element(card, "p", item.basis);
        for (const step of item.steps) {
          element(card, "p", step.labels.join(" · ") + "　" + step.question);
          element(card, "p", step.explanation);
        }
        card.ontoggle = () => {
          if (card.open && !card.querySelector("iframe")) {
            card.append(createWidgetFrame({html:item.html, title:name, height:360}));
          }
        };
      }
      button(previews, "追加到草稿并跳过重复项", () => {
        const size = draft.length;
        for (const {kind, inverse, instruction} of experiments.flatMap(item => item.steps)) {
          if (!draft.some(s => s.kind === kind && s.inverse === inverse)) draft.push({kind,inverse,instruction});
        }
        render();
        status.textContent = "已追加 " + (draft.length - size) + " 项，请检查后发布";
      });
      status.textContent = "已生成 " + experiments.length + " 组实验，尚未加入草稿";
    } catch (e) {
      if (panel.course === course) status.textContent = e.message;
    } finally {
      if (panel.course === course) host.inert = false;
    }
  }

  function render() {
    editor.replaceChildren();
    element(editor, "b", "任务草稿 · 当前版本 " + revision);
    element(editor, "p", "按顺序添加实验。发布会创建新版本，原版报告保留。移除全部项目再发布可暂停任务。");
    button(editor, "按课程生成实验", generate);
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
