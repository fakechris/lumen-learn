import { button, element } from "./elements.js";
import { createWidgetFrame } from "./widgets.js";

export const topics = {
  ohm: ["欧姆定律", "电源电压，单位为伏特", "电阻，单位为欧姆", "串联电路中的电流，单位为安培"],
  perimeter: ["矩形面积", "四条边的长度之和", "较长的一边", "较短的一边"],
  map_scale: ["地图比例尺", "图上的线段长度", "图上与实地距离的比，使用相同单位", "两地的实际距离"],
  solution: ["溶液质量分数", "溶液总质量", "溶质质量占溶液总质量的百分比", "溶质质量"],
  wave: ["波速", "每秒振动次数", "相邻波峰之间的距离", "波每秒传播的距离"],
  sales: ["销售额", "每件商品的价格", "售出件数", "单价乘以售出件数"],
  binary: ["八位二进制", "对应的十进制数", "每一格是一位，从左往右位权逐次减半"],
};

function diagram(host, item) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 380 184");
  host.append(svg);
  const hint = element(host, "small", "点图中标记查看含义 · 图形仅作示意");
  function node(tag, attrs, text) {
    const n = document.createElementNS(svg.namespaceURI, tag);
    for (const [key, val] of Object.entries(attrs)) n.setAttribute(key, val);
    if (text != null) n.textContent = text;
    svg.append(n);
    return n;
  }
  function mark(i, x, y, text=item.labels[i], info=topics[item.kind][i+1]) {
    const t = node("text", {x,y,tabindex:0,role:"button","aria-label":text + " · " + info}, text);
    const show = () => {
      svg.querySelector(".active")?.classList.remove("active");
      t.classList.add("active");
      hint.textContent = text + " · " + info;
    };
    t.onclick = show;
    t.onkeydown = e => { if (["Enter"," "].includes(e.key)) { e.preventDefault(); show(); } };
  }
  if (item.kind === "ohm") {
    node("path", {d:"M90 85V48H158M222 48H300V144H90V105M66 85H114M78 105H102"});
    node("rect", {x:158,y:37,width:64,height:22});
    node("path", {d:"M210 144H170L179 136M170 144L179 152"});
    mark(0,42,102); mark(1,190,26); mark(2,190,174);
  } else if (item.kind === "perimeter") {
    node("rect", {x:54,y:49,width:210,height:100});
    mark(0,160,105); mark(1,160,33); mark(2,320,105);
  } else if (item.kind === "map_scale") {
    node("path", {d:"M55 82H325M55 72V92M325 72V92"});
    node("text", {x:55,y:114},"甲"); node("text",{x:325,y:114},"乙");
    mark(0,190,64); mark(1,190,29); mark(2,190,151);
  } else if (item.kind === "solution") {
    node("path",{d:"M135 28V135H245V28M135 69H245M135 85H150M135 102H150M135 119H150"});
    mark(0,74,90); mark(1,190,105); mark(2,305,90);
    node("text",{x:74,y:63},"溶液"); node("text",{x:305,y:63},"溶质");
    node("text",{x:190,y:163},"质量分数");
  } else if (item.kind === "wave") {
    node("path",{d:"M30 94Q70 18 110 94T190 94T270 94T350 94M70 51V42H230V51"});
    mark(0,86,166); mark(1,150,30); mark(2,290,166);
  } else if (item.kind === "sales") {
    for (let i=0;i<3;i++) node("rect",{x:135+i*39,y:65,width:34,height:40});
    node("text",{x:61,y:64},"单价"); node("text",{x:315,y:64},"销售额");
    mark(0,61,94); mark(1,190,139); mark(2,315,94);
  } else {
    node("text", {x:190,y:34}, "十进制");
    mark(0,190,63);
    [...item.labels[1]].forEach((digit,i) => {
      const x=36+44*i;
      node("rect",{x:x-18,y:86,width:36,height:42});
      node("text",{x,y:155},2**(7-i));
      mark(1,x,114,digit,`第 ${i+1} 格，位权为 ${2**(7-i)}`);
    });
  }
}

export function mountLabs(panel, course, onAnswer) {
  if (panel.course === course) return;
  panel.course = course;
  panel.open = false;
  const body = panel.querySelector("div");
  body.replaceChildren();
  const summary = panel.querySelector("summary");
  const title = summary.dataset.title ||= summary.textContent;
  summary.textContent = title;
  const planBox = element(body,"section");
  const pathways = element(body,"section");
  pathways.className = "lab-paths";
  const toolbar = element(body,"div");
  toolbar.className = "lab-toolbar";
  const topic = element(toolbar,"select"), mode = element(toolbar,"select");
  topic.setAttribute("aria-label","实验主题");
  mode.setAttribute("aria-label","实验方向");
  for (const [key,[name]] of Object.entries(topics)) topic.add(new Option(name,key));
  mode.add(new Option("读图计算","0"));
  mode.add(new Option("反求参数","1"));
  const url = "/api/v1/courses/" + course.course_id + "/labs";
  const start = button(toolbar,"出题",()=>send(url,{kind:topic.value,inverse:mode.value==="1"}));
  const message = element(body,"p","先独立作答，再调整参数验证。只计首次提交，关联小节的实验会计入掌握度。");
  message.setAttribute("role","status");
  const stage = element(body,"div"), history = element(body,"details");
  history.className = "lab-history";
  let revision = 0;
  function show(item) {
    stage.replaceChildren();
    topic.value=item.kind;
    mode.value=item.inverse?"1":"0";
    element(stage,"small",item.concept ? "出题时关联知识点 · " + item.concept : "独立实验 · 不计入小节掌握度");
    if (item.bridge) {
      element(stage, "p", "跨章迁移 · " + item.bridge.origin + " → " + item.bridge.destination +
        " · 来源题 #" + item.bridge.source_id);
    }
    element(stage,"strong",item.question);
    if (item.html) {
      start.disabled = false;
      start.textContent = "换参数再练";
      element(stage,"p", (item.correct ? "答对了" : "再核对一次") + " · 你的答案 " + item.response);
      element(stage,"p",item.explanation);
      if (item.connection) element(stage, "p", item.connection);
      element(stage,"small","拖动滑块改变条件，点「复位」回到原题。");
      stage.append(createWidgetFrame({html:item.html,title:topics[item.kind][0],height:360}));
      return;
    }
    start.textContent = "作答中";
    start.disabled = true;
    diagram(stage,item);
    const form = element(stage,"form"), field = element(form,"input");
    Object.assign(field,{required:true,inputMode:"decimal",maxLength:32,placeholder:"填写数字，不带单位"});
    field.setAttribute("aria-label","实验答案");
    element(form,"button","提交答案").className="pill btn";
    form.onsubmit=e=>{
      e.preventDefault();
      send("/api/v1/labs/"+item.id+"/answer",{value:field.value});
    };
  }
  topic.onchange=mode.onchange=()=>{stage.replaceChildren();start.disabled=false;start.textContent="出题";};
  function showPlan(plan) {
    planBox.replaceChildren();
    summary.textContent = title;
    if (!plan?.steps.length) return;
    const done = plan.steps.filter(s => s.count >= 2).length;
    summary.textContent = title + " · 教师任务已复测 " + done + "/" + plan.steps.length;
    element(planBox, "strong", `教师任务 · 第 ${plan.revision} 版 · 已复测 ${done}/${plan.steps.length}`);
    element(planBox, "small", "按顺序练习，每项换参数做两次。只统计本版发布后新出的题，发布前的未完成题可先做完。");
    for (const [i, step] of plan.steps.entries()) {
      const row = element(planBox, "div");
      const state = !step.count ? "开始" : step.count === 1 ? "换参数复测" : "再练";
      const name = topics[step.kind][0] + (step.inverse ? " · 反求" : " · 读图");
      button(row, (i+1) + ". " + name + " · " + state, async () => {
        await send(url, {kind:step.kind, inverse:step.inverse});
        if (panel.course === course) stage.scrollIntoView({block:"nearest"});
      });
      if (step.count) element(row, "span", ` 共 ${step.count} 次 · 最近答${step.latest ? "对" : "错"}`);
      if (step.instruction) element(row, "small", step.instruction);
    }
  }
  function showPaths(reviews, bridges) {
    pathways.replaceChildren();
    if (bridges.length) {
      element(pathways, "strong", "跨章迁移 · 换一个情境反求参数");
      for (const b of bridges) {
        const line = element(pathways, "div");
        element(line, "small", b.origin + " · " + topics[b.source][0] + " → " + b.destination);
        button(line, "挑战" + topics[b.kind][0], async () => {
          await send(url, {kind:b.kind, inverse:true, source_id:b.source_id});
          if (panel.course === course) stage.scrollIntoView({block:"nearest"});
        });
      }
    }
    if (!reviews.length) return;
    const ready = reviews.filter(r => r.ready).length;
    if (ready) summary.textContent += " · 到期 " + ready + " 项";
    const box = element(pathways, "details");
    box.open = ready > 0;
    element(box, "summary", "间隔复习 · 到期 " + ready + " 项");
    element(box, "small", "答对后按 1、3、7、14、30 天复习。提前练习会重新计时，答错后从头开始。到期后新出的题才算间隔复习。");
    for (const r of reviews) {
      const line = element(box,"div");
      const name = topics[r.kind][0] + (r.inverse ? " · 反求" : " · 读图");
      const next = r.restart ? "请先纠错，答对后重新计时" : r.due ? r.days + " 天档 · " + new Date(r.due*1000).toLocaleString() : "已完成全部间隔";
      element(line,"p", name + " · " + next + (r.tested ? " · 间隔答对 " + r.hits + "/" + r.tested : ""));
      if (r.ready || r.restart) button(line, r.pending ? "继续未提交的题" : r.restart ? "重新练习" : "开始间隔复习", async () => {
        await send(url,{kind:r.kind,inverse:r.inverse});
        if (panel.course === course) stage.scrollIntoView({block:"nearest"});
      });
    }
  }
  async function recent() {
    const current=++revision;
    try {
      const res=await fetch(url);
      if (!res.ok) throw new Error("记录加载失败");
      const {items,plan,reviews=[],bridges=[]}=await res.json();
      if (panel.course!==course || current!==revision) return;
      showPlan(plan);
      showPaths(reviews, bridges);
      history.replaceChildren();
      if (!items.length) return;
      element(history,"summary","最近的实验 · "+items.length+" 题");
      for (const item of items) {
        const result=item.correct!==null?(item.correct?"正确":"错误"):"未提交";
        button(history,[topics[item.kind][0],item.inverse?"反求":"读图",result,"#"+item.id].join(" · "),()=>send("/api/v1/labs/"+item.id));
      }
    } catch (e) {
      if (panel.course===course && current===revision) {
        history.replaceChildren();
        element(history,"summary",e.message);
      }
    }
  }
  async function send(path,data) {
    if (body.inert) return;
    body.inert=true;
    message.textContent="正在加载…";
    try {
      const res=await fetch(path,data ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)} : {});
      const item=await res.json();
      if (panel.course!==course) return;
      if (!res.ok) throw new Error(item.detail || "提交失败");
      message.textContent="每题仅记录首次有效作答";
      show(item);
      if (data) void recent();
      if (data && item.html) onAnswer?.();
    } catch (e) { if (panel.course===course) message.textContent=e.message; }
    finally { if (panel.course===course) body.inert=false; }
  }
  body.inert=false;
  panel.review = (item, retry) => {
    panel.open = true;
    if (retry) send(url, { kind:item.kind, inverse:item.inverse });
    else send("/api/v1/labs/" + item.id);
    panel.scrollIntoView({block:"start"});
  };
  panel.refresh = recent;
  panel.ontoggle=()=>{if(panel.open) recent();};
  void recent();
}

export function showLabProgress(host, labs, panel) {
  if (!labs?.length) return;
  const weak = labs.filter(lab => !lab.correct);
  const list = element(host, "details");
  list.className = "transfer";
  list.open = weak.length > 0;
  element(list, "summary", "实验错题与进度 · " + weak.length + " 项待纠正");
  element(list, "p", "按主题和方向分别记录。换参数独立答对后，移出待纠正列表，保留原有记录。");
  for (const item of [...weak, ...labs.filter(lab => lab.correct)]) {
    const row = element(list, "section");
    const name = topics[item.kind][0] + (item.inverse ? " · 反求参数" : " · 读图计算");
    element(row, "strong", name + (item.correct ? " · 最近答对" : " · 待纠正"));
    element(row, "p", (item.concept || "独立实验") + " · 累计答对 " + item.hits + "/" + item.attempts);
    button(row, "回看第 " + item.id + " 题", () => panel.review(item, false));
    if (item.correct && item.mistake) {
      button(row, "回看上次错题", () => panel.review({id:item.mistake}, false));
    }
    if (!item.correct) button(row, "换参数纠错", () => panel.review(item, true));
  }
}
