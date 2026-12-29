import { button, element } from "./elements.js";
import { createWidgetFrame } from "./widgets.js";

const topics = {
  ohm: ["欧姆定律", "电源电压，单位为伏特", "电阻，单位为欧姆", "串联电路中的电流，单位为安培"],
  perimeter: ["矩形面积", "四条边的长度之和", "较长的一边", "较短的一边"],
  map_scale: ["地图比例尺", "图上的线段长度", "图上与实地距离的比，使用相同单位", "两地的实际距离"],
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
  const toolbar = element(body,"div");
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
  let revision = 0;
  function show(item) {
    stage.replaceChildren();
    topic.value=item.kind;
    mode.value=item.inverse?"1":"0";
    element(stage,"small",item.concept ? "出题时关联知识点 · " + item.concept : "独立实验 · 不计入小节掌握度");
    element(stage,"strong",item.question);
    if (item.html) {
      start.disabled = false;
      start.textContent = "换参数再练";
      element(stage,"p", (item.correct ? "答对了" : "再核对一次") + " · 你的答案 " + item.response);
      element(stage,"p",item.explanation);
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
  async function recent() {
    const current=++revision;
    try {
      const res=await fetch(url);
      if (!res.ok) throw new Error("记录加载失败");
      const {items}=await res.json();
      if (panel.course!==course || current!==revision) return;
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
  panel.ontoggle=()=>{if(panel.open) recent();};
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
