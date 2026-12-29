import {element,button} from "./elements.js";

const $ = id => document.getElementById(id);
const course = new URLSearchParams(location.search).get("course");
const root = "/api/v1/courses/" + encodeURIComponent(course);
const tabs = ["中文课堂","原始教材","自编练习","实验","笔记"];
let sources, units, source, unit, tab=0, position=0, player, local, blob, active, pending, youtube;
let readingClock=false, lastTick=0, linked=false, seq=0, lastResponse=0;
const notes = new Map(), titles = new Map();
const clock = n => [Math.floor(n/3600),Math.floor(n/60)%60,Math.floor(n)%60]
  .map(x=>String(x).padStart(2,"0")).join(":");
async function json(url, options) {
  const res = await fetch(url,options);
  if (!res.ok) throw new Error("请求失败 " + res.status);
  return res.json();
}
function write(url, data, method="POST") {
  return json(url,{method,headers:{"Content-Type":"application/json"},body:JSON.stringify(data),keepalive:true});
}
function save() {
  if (!unit) return;
  clearTimeout(pending);
  const item={sid:unit.sid,position,note:notes.get(unit.sid)?.note || ""};
  notes.set(item.sid,item);
  $("saved").textContent="保存中…";
  write(root+"/watch",item,"PUT").then(()=>{
    if (unit.sid===item.sid && notes.get(item.sid)===item) $("saved").textContent="已保存";
  }).catch(()=>{$("saved").textContent="保存失败，请重试";});
}
function highlight(force=false) {
  const cues=source.cues;
  let left=0,right=cues.length;
  while(left<right) {
    const mid=(left+right)>>1;
    if(cues[mid].start<=position) left=mid+1; else right=mid;
  }
  const hit=cues[left-1], row=hit && position<hit.end ? hit.node : null;
  if (row!==active || force) {
    active?.classList.remove("active");
    active=row;
    row?.classList.add("active");
    if (row && !row.hidden && (force || $("follow").checked)) {
      const box=$("cues");
      box.scrollTop+=row.getBoundingClientRect().top-box.getBoundingClientRect().top-box.clientHeight/3;
    }
  }
  $("elapsed").textContent=clock(position);
  $("scrub").value=position;
  const placeholder=$("player");
  if(placeholder && !player) placeholder.textContent=source.title+"\n"+clock(position);
  if(source.youtube) $("original").href="https://www.youtube.com/watch?v="+source.youtube+"&t="+Math.floor(position)+"s";
}
function seek(at) {
  position=at;
  if(linked) requestPosition(at);
  if(local) local.currentTime=at;
  if(player?.seekTo) player.seekTo(at,true);
  highlight(true);
}
function tick(at) {
  if (!Number.isFinite(at)) return;
  position=at;
  highlight();
  if (!$("follow").checked || tab!==0) return;
  const match=source.anchors.filter(x=>x.start<=at).at(-1);
  if(match && match!==unit) select(match,at,true);
}
function requestPosition(seek) {
  window.postMessage({type:"lesson-position",videoId:source.youtube,seek,seq:++seq},location.origin);
}
window.addEventListener("message",e=>{
  if(!linked || e.source!==window || e.origin!==location.origin || e.data?.type!=="lesson-time" ||
     e.data.videoId!==source.youtube || e.data.seq<lastResponse || e.data.seq!==seq) return;
  lastResponse=e.data.seq;
  const ok=Number.isFinite(e.data.at);
  $("notice").textContent=ok?"已连接原课，点击字幕可定位。":"等待原课。请在同一浏览器打开唯一对应的 YouTube 页面并开始播放。";
  if(ok) tick(e.data.at);
});
function stop() {
  linked=false;readingClock=false;
  $("screen").hidden=source?.format==="paper";
  $("connect").textContent="连接原课标签页";
  $("readAlong").textContent="▶ 时间轴跟读";
  player?.destroy?.(); player=null;
  local?.pause(); local=null;
  if(blob) URL.revokeObjectURL(blob);
  blob=null;
  $("screen").replaceChildren();
  $("notice").textContent="";
}
function placeholder() {
  const el=element($("screen"),"div",source.title+"\n"+clock(position));
  el.id="player";
  if(source.youtube) {
    el.tabIndex=0;
    el.setAttribute("role","button");
    el.setAttribute("aria-label","载入视频");
    el.onclick=online;
    el.onkeydown=e=>{if(e.key==="Enter")online();};
  }
}
function loadYT() {
  if(window.YT?.Player) return Promise.resolve();
  if(!youtube) youtube=new Promise((resolve,reject)=>{
    window.onYouTubeIframeAPIReady=resolve;
    const script=document.createElement("script");
    script.src="https://www.youtube.com/iframe_api";
    script.onerror=reject;
    document.head.append(script);
  });
  return youtube;
}
async function online() {
  const current=source;
  stop();
  const target=element($("screen"),"div");
  const fail=()=>{if(source===current && !local && !linked && !readingClock) $("notice").textContent="播放器未就绪。可打开原课或选择本地视频，讲解和题目仍可使用。";};
  $("notice").textContent="连接 YouTube…";
  const timeout=setTimeout(fail,10000);
  try {
    await loadYT();
    if(source!==current || !target.isConnected) {clearTimeout(timeout);return;}
    player=new YT.Player(target,{videoId:source.youtube,playerVars:{start:Math.floor(position),playsinline:1,origin:location.origin},
      events:{onReady:e=>{clearTimeout(timeout);if(e.target===player){$("notice").textContent="";e.target.seekTo(position,true);}},
              onError:()=>{clearTimeout(timeout);fail();}}});
  } catch { clearTimeout(timeout);youtube=null;fail(); }
}
function switchSource(s) {
  stop();
  source=s;
  $("search").value="";
  const paper=s.format==="paper";
  for(const id of ["screen","start","file","sync","timeline"]) $(id).hidden=paper;
  $("file").parentElement.hidden=paper;
  $("parallel").hidden=paper;
  $("connect").hidden=!s.youtube || !document.documentElement.dataset.companion;
  $("scrub").max=s.cues.at(-1)?.end || Math.max(...s.units.map(u=>u.start))+60;
  $("start").hidden=!s.youtube || s.external_only;
  $("podLabel").hidden=paper;
  $("pdf").hidden=!paper || !s.pdf;
  $("pdf").href=root+"/watch/paper#page=4";
  $("timeline").hidden=paper || !s.cues.length;
  $("credit").textContent=s.override ? "本机载入的 Lumen Pod 转写 · 刷新后恢复课程时间轴" : s.credit;
  $("original").href=s.url;
  $("original").textContent=paper?"打开论文 ↗":"原课 ↗";
  $("paper").replaceChildren();
  if(!paper) placeholder();
  if(s.external_only){
    $("screen").hidden=true;
    $("notice").textContent="原课不允许站外播放。打开原课后，点击时间轴跟读，或用同步扩展连接原课标签页。";
  }
  renderCues(s);
  [...$("chapters").children].forEach((b,i)=>b.setAttribute("aria-pressed",sources[i]===s));
}
function renderCues(s) {
  $("cues").replaceChildren();
  for (const cue of s.cues) {
    const row=button($("cues"),"",()=>{seek(cue.start);tick(cue.start);});
    row.className="cue";
    element(row,"time",clock(cue.start));
    element(row,"span",[cue.speaker,cue.text,cue.translation].filter(Boolean).join("\n"));
    cue.node=row;
  }
}
$("pod").onchange=async e=>{
  const file=e.target.files[0],current=source;
  if(!file) return;
  e.target.value="";
  try {
    const data=JSON.parse(await file.text()),doc=data.transcript||data;
    const lang=Object.keys(doc.translations||{}).find(k=>/^zh/i.test(k));
    const lines=[];
    for(const p of doc.paragraphs) for(const sentence of p.sentences) {
      if(!sentence.words.length) continue;
      const start=sentence.words[0].start, end=sentence.words.at(-1).end;
      if(!Number.isFinite(start)||!Number.isFinite(end)||start<0||end<=start||!sentence.text) throw Error();
      lines.push({start,end,speaker:p.speaker,text:sentence.text,
        translation:doc.translations?.[lang]?.[sentence.id]?.text});
    }
    if(!lines.length) throw Error();
    if(current!==source) return;
    source.cues=lines.sort((a,b)=>a.start-b.start);
    source.override=true;
    $("scrub").max=source.cues.at(-1).end;
    $("search").value="";
    $("credit").textContent="本机载入的 Lumen Pod 转写 · 刷新后恢复课程时间轴";
    $("timeline").hidden=false;
    renderCues(source);highlight(true);
  } catch {if(source===current) $("notice").textContent="未识别有效的 Pod 词级时间轴，保留当前字幕。";}
};
function select(next, at=next.start, synced=false) {
  if(unit && !synced) save();
  unit=next;
  position=at;
  if(source!==unit.source) switchSource(unit.source);
  if(!synced) {
    tab=0;
    $("follow").checked=unit.follow;
    seek(at);
  }
  const i=units.indexOf(unit);
  $("units").value=unit.sid;
  $("prev").disabled=!i;
  $("next").disabled=i===units.length-1;
  $("replay").hidden=source.format==="paper";
  $("replay").textContent="↺ "+clock(unit.start);
  $("saved").textContent="";
  $("state").textContent=(i+1)+" / "+units.length+" 节";
  history.replaceState(null,"","#"+unit.sid);
  if(source.format==="paper") reading($("paper"));
  draw();
}
function reading(host) {
  host.replaceChildren();
  for(const item of unit.reading){
    element(host,"h3",item.title);
    element(host,"pre",item.text);
    if(item.image) Object.assign(element(host,"img"),{src:item.image,alt:item.title});
  }
  if(!unit.reading.length) element(host,"p","本节请从原课链接阅读教材。");
}
async function quizzes(host) {
  const sid=unit.sid;
  try {
    const data=await json(root+"/sessions/"+encodeURIComponent(sid)+"/exercises");
    for(const ex of data.exercises.filter(e=>e.kind==="single_choice")) {
      const row=element(host,"div");row.className="question";
      element(row,"b",ex.stem);
      const choices=element(row,"div"),result=element(row,"p");
      ex.options.forEach((label,i)=>{
        const b=button(choices,label,async()=>{
          choices.inert=true;
          try{
            const grade=await write("/api/v1/grade",{course_id:course,session_id:sid,exercise_id:ex.exercise_id,answer_index:i});
            b.classList.add("chosen");
            result.textContent=(grade.correct?"答对了":"再想一步 · 正确答案 "+grade.answer)+"\n"+grade.explanation;
            choices.querySelectorAll("button").forEach(x=>x.disabled=true);
          }catch{result.textContent="未能判题，请重试";} finally{choices.inert=false;}
        });
      });
    }
    if(!host.children.length) element(host,"p","本节没有选择题，可返回课程查看其他练习。");
  }catch{element(host,"p","练习读取失败");}
}
function lab(host) {
  const spec={
    gradient:["有限差分 · y = x² + x","输入 x",-5,5,3,x=>"解析梯度 "+(2*x+1)+"\n向前扰动 0.1 的斜率 "+(((x+.1)**2+x+.1-x*x-x)/.1).toFixed(2)],
    counts:["计数行 [2, 0, 3] 的加法平滑","每格增加",0,10,1,x=>"原零项的概率 "+(x/(5+3*x)).toFixed(4)+"\n对应 NLL "+(x?(-Math.log(x/(5+3*x))).toFixed(4):"∞")],
    attention:["因果注意力 · 原始分数 [2, 0, 8]，每头维度 4","可见位置数",1,3,2,n=>{
      const weights=[2,0,8].map((v,i)=>i<n?Math.exp(v/2):0);
      return "归一化权重\n"+weights.map(x=>(x/weights.reduce((a,b)=>a+b)).toFixed(4)).join("　");
    }],
    memory:["显式分数矩阵 · B=2，H=4，bf16","序列长度指数 2ⁿ",5,14,7,n=>"T = "+2**n+"\n单份矩阵 "+16*4**n/1024+" KiB（不含其他张量）"]
  }[unit.lab];
  if(!spec) return;
  const [title,label,min,max,value,calc]=spec;
  element(host,"h3",title);
  const line=element(host,"label",label);line.className="slider";
  const slider=element(line,"input");
  Object.assign(slider,{type:"range",min,max,value});
  const num=element(line,"b"),out=element(host,"output");
  slider.oninput=()=>{num.textContent=slider.value;out.textContent=calc(+slider.value);};
  slider.oninput();
}
function draw() {
  const article=$("body");article.replaceChildren();
  const host=element(article,"div");
  [...$("tabs").children].forEach((b,i)=>b.setAttribute("aria-pressed",i===tab));
  element(host,"h1",titles.get(unit.sid));
  if(tab===0) {
    element(host,"p",unit.lead);
    element(host,"pre",unit.board);
    element(host,"p",unit.explanation);
    button(host,"先试一道题 →",()=>change(2));
  } else if(tab===1) {
    if(source.format==="paper") element(host,"p","原文导读与公式在对照栏，点击「打开论文」查看原版。");
    else reading(element(host,"div"));
  } else if(tab===2) quizzes(element(host,"div"));
  else if(tab===3) {
    lab(host);
    element(host,"p",unit.challenge);
    const box=element(host,"details");element(box,"summary","做完再看 · 自查");element(box,"p",unit.check);
  } else {
    element(host,"p","记录你的预测、实测值与偏差原因，随小节和视频位置保存。");
    const note=element(host,"textarea");note.maxLength=10000;note.value=notes.get(unit.sid)?.note||"";
    note.setAttribute("aria-label","我的笔记");
    note.oninput=()=>{notes.set(unit.sid,{note:note.value,position});clearTimeout(pending);pending=setTimeout(save,650);};
  }
}
function change(i) {
  if(i!==0) {player?.pauseVideo?.();local?.pause();if(readingClock) toggleClock();}
  tab=i;draw();
}
$("file").onchange=e=>{
  const file=e.target.files[0];if(!file) return;
  stop();blob=URL.createObjectURL(file);
  const v=local=element($("screen"),"video");
  v.controls=true;v.playsInline=true;
  v.onloadedmetadata=()=>{if(local===v)v.currentTime=position;};
  v.ontimeupdate=()=>{if(local===v && v.readyState>=2)tick(v.currentTime);};
  v.onerror=()=>{$("notice").textContent="本机无法播放这个格式，请换用浏览器支持的音视频文件。";};
  v.src=blob;e.target.value="";
};
$("start").onclick=online;
function toggleClock(){
  if(readingClock){
    readingClock=false;
    $("readAlong").textContent="▶ 时间轴跟读";
    return;
  }
  stop();
  $("screen").hidden=true;
  readingClock=true;
  lastTick=performance.now();
  $("readAlong").textContent="Ⅱ 暂停跟读";
  $("notice").textContent="独立计时，无音视频。可在另一窗口同步播放原课，拖动滑块校准时间。";
}
$("readAlong").onclick=toggleClock;
$("scrub").oninput=e=>{seek(+e.target.value);tick(position);};
$("back").onclick=()=>{seek(Math.max(0,position-10));tick(position);};
$("connect").onclick=()=>{
  const start=!linked;
  stop();linked=start;
  $("screen").hidden=true;
  if(linked){$("connect").textContent="断开原课";requestPosition();}
};
setInterval(()=>{
  if(linked) requestPosition();
  if(!readingClock) return;
  const now=performance.now(), end=+$("scrub").max;
  tick(Math.min(end,position+(now-lastTick)/1000));lastTick=now;
  if(position>=end) toggleClock();
},500);
$("save").onclick=save;
$("locate").onclick=()=>{$("search").value="";$("search").oninput();highlight(true);};
$("search").oninput=()=>{
  const q=$("search").value.trim().toLowerCase();
  for(const cue of source.cues) cue.node.hidden=!cue.node.textContent.toLowerCase().includes(q);
};
$("units").onchange=e=>select(units.find(x=>x.sid===e.target.value));
$("prev").onclick=()=>select(units[units.indexOf(unit)-1]);
$("next").onclick=()=>select(units[units.indexOf(unit)+1]);
$("replay").onclick=()=>seek(unit.start);
setInterval(()=>{if(player?.getPlayerState?.()===1)tick(player.getCurrentTime());},300);
setInterval(()=>{if(readingClock || linked || local && !local.paused || player?.getPlayerState?.()===1)save();},12000);
window.addEventListener("pagehide",save);
async function boot() {
  const data=await json(root+"/watch");
  const c=await json(root);
  for(const ch of c.chapters) for(const s of ch.sessions) titles.set(s.session_id,s.title);
  $("home").href="/?course="+encodeURIComponent(course);
  document.title=$("title").textContent=data.title;
  sources=data.sources;
  units=sources.flatMap((s,i)=>{
    s.anchors=s.units.filter(u=>u.follow).sort((a,b)=>a.start-b.start);
    button($("chapters"),(i+1)+"　"+s.title,()=>select(s.units[0]));
    return s.units.map(u=>Object.assign(u,{source:s}));
  });
  tabs.forEach((t,i)=>button($("tabs"),t,()=>change(i)));
  units.forEach((u,i)=>$("units").add(new Option((i+1)+" · "+titles.get(u.sid),u.sid)));
  data.notes.forEach(r=>notes.set(r.sid,r));
  const deep=units.find(x=>x.sid===location.hash.slice(1));
  const initial=deep || units.find(x=>x.sid===data.notes[0]?.sid) || units[0];
  document.querySelector("main").hidden=false;
  select(initial,notes.get(initial.sid)?.position);
}
boot().catch(e=>{$("state").textContent="无法载入课件 · "+e.message;});
