import { SourceRail } from "./watch.js";
/**
 * Socratic Whiteboard client controller.
 *
 * Consumes the action stream over WebSocket, drives the board and the
 * audio clock, and sends acks / answers / interjections back.
 */
import { installVoice } from "./voice.js";
import { mountLabEditor } from "./lab-plan.js";
import { mountLabs } from "./lab-quiz.js";
import { showExam } from "./exam.js";
import { mountSprint } from "./sprint.js";
import { showStudy } from "./study.js";
import { showPapers } from "./papers.js";
import { showRecall } from "./recall.js";
import { installBoardSelection } from "./board-selection.js";
import { WhiteboardSocket } from "./ws.js";
import { AudioClock, charsAtMs } from "./audio-clock.js";
import { Whiteboard } from "./board.js";
import { renderMarkdownInto, escapeHtml } from "./markdown.js";
import { ExerciseView } from "./exercises.js";
import { initSettings, refreshCapsPill } from "./settings.js";
import { armImeGuard, imeBlocksSubmit } from "./ime.js";

const $ = (id) => document.getElementById(id);
const SPEEDS = [1.0, 1.25, 1.5, 2.0];
const ASK_HINT = "选择一项，或举手提问";

const BEAT_LABEL = { hook: "钩子", analogy: "类比", poe: "预测", define: "定义", derive: "推导", worked_example: "例题", contrast: "对比", counterexample: "反例", apply: "应用", recap: "回顾" };
const AXES = [["memory", "记忆"], ["comprehension", "理解"], ["structure", "结构"], ["application", "应用"]];
/** four short ink bars, one per axis; labelled when `wide` */
function masteryBars(scores, wide = false) {
  return `<span class="mastery${wide ? " wide" : ""}" title="${AXES.map(([k, l]) => `${l} ${Math.round(scores[k] || 0)}`).join(" · ")}">${AXES.map(([k, l]) =>
    `<i class="${k}" style="--v:${Math.round(scores[k] || 0)}%">${wide ? `<b>${l}</b>` : ""}</i>`).join("")}</span>`;
}

class App {
  constructor() {
    this.ws = new WhiteboardSocket();
    this.clock = new AudioClock();
    this.board = new Whiteboard($("whiteboardViewport"), $("whiteboardCanvas"));
    const dock = document.querySelector(".dock");
    new ResizeObserver(() => this.board.keepWidgetAbove(dock)).observe(dock);
    this.exercises = new ExerciseView();

    this.courses = [];
    this.course = null;
    this.sessions = [];
    this.sessionId = null;
    this.state = "idle";
    this.speed = 1.0;
    this.transcript = [];
    this.widgetControls = new Map();
    this.rawLog = [];
    this.activeTab = "transcript";
    this.firstBoardPending = false;
    this.zoom = 1;
    this.progress = JSON.parse(localStorage.getItem("hk_progress") || "{}"); // courseId/sessionId -> {started, finished, score}

    this.speakText = new Map();       // step_id -> text
    this.stepKinds = new Map();       // step_id -> Set of media kinds seen before its speak
    this.keypoints = [];
    this.pendingKinds = new Set();
    this.pendingDecos = new Map();    // during_step -> [decoration]
    this.currentStep = null;          // step_id of playing tts
    this.currentPlay = null;          // live utterance { stepId, start, finish }
    this.lastPlay = null;             // last utterance, for replay after it ends
    this.interject = null;            // { id, bubble, text, audioPlayed }

    this.initFeynman();
    this.bindUi();
    this.ws.onMessage = (m) => this.onMessage(m);
    this.ws.onOpen = () => {
      this.setConn(true);
      const resume = this.reconnect;
      this.reconnect = null;
      if (resume && this.course === resume.course && this.sessionId === resume.sid) {
        this.toast("已重连，从最近的讲解段继续");
        this.startSession(resume.sid, resume.step, { skipEntry: true, paused: resume.paused, level: resume.level });
      }
    };
    this.ws.onClose = () => {
      this.setConn(false);
      this.stopVoice();
      if (this.sessionId && !["idle", "finished"].includes(this.state)) {
        this.clock.stop();
        this.reconnect = { course: this.course, sid: this.sessionId, step: this.lastMainStep,
          paused: this.state === "paused" || !!this.suspended?.paused, level: this.sessionLevel };
        this.toast("连接断开，正在重连…", true);
      }
    };
    this.boot();
  }

  // ------------------------------------------------------------------ boot

  async boot() {
    const caps = await (await fetch("/api/v1/capabilities")).json();
    this.canEditLabs = caps.student_only === false;
    if (caps.student_only) {
      $("openSettings").hidden = true;
      $("openGenerate").hidden = true;
    }
    await this.ws.connect();
    $("capsPill").textContent = caps.llm.configured ? `LLM ${caps.llm.model} · TTS ${caps.tts.engine}` : `无 LLM · TTS ${caps.tts.engine}`;
    $("capsPill").classList.toggle("warn", !caps.llm.configured);
    this.rail = new SourceRail(this);
    $("toggleSource").onclick = () => this.showSource($("sourceRail").hidden);
    $("hideSource").onclick = () => this.showSource(false);
    for (const tab of document.querySelectorAll("#sourceRail [data-panel]")) {
      tab.onclick = () => this.showSource(true, tab.dataset.panel);
    }
    await this.refreshCourses();
    const params = new URLSearchParams(location.search);
    if (params.get("create") === "guided" && !caps.student_only) {
      $("genProfile").value = "guided";
      $("genProfile").onchange();
      $("generateModal").classList.add("open");
      if (this.courses.length) await this.loadCourse(this.courses[0].course_id, { home: false, preview: true });
      return;
    }
    const requested = params.get("course");
    const first = this.courses.find(c => c.course_id === requested) || this.courses[0];
    if (first) {
      const lesson = new URLSearchParams(location.search).get("lesson");
      await this.loadCourse(first.course_id, { lesson: first.course_id === requested ? lesson : null });
    }
  }

  async refreshCourses() {
    const data = await (await fetch("/api/v1/courses")).json();
    this.courses = data.courses;
    const sel = $("courseSelect");
    sel.innerHTML = "";
    for (const c of this.courses) {
      const o = document.createElement("option");
      o.value = c.course_id;
      o.textContent = `${c.title} (${c.total_sessions} 节 · ${c.generation_mode})`;
      sel.appendChild(o);
    }
  }

  showSource(open, panel = this.sourcePanel || "media") {
    this.sourcePanel = panel;
    $("sourceRail").hidden = !open;
    $("toggleSource").setAttribute("aria-expanded", String(open));
    for (const tab of document.querySelectorAll("#sourceRail [data-panel]")) {
      const active = tab.dataset.panel === panel;
      tab.setAttribute("aria-pressed", String(active));
      $(tab.dataset.panel).hidden = !active;
    }
    if (!open) this.rail.pause();
    else {
      $("sourceRail").scrollTop = 0;
      if (panel === "media" && this.rail.source?.format !== "paper") this.rail.highlight(true);
    }
  }

  async loadCourse(courseId, { home = true, lesson = null, preview = false } = {}) {
    this.showSource(false);
    $("toggleSource").hidden = true;
    document.body.classList.remove("with-source");
    this.course = await (await fetch(`/api/v1/courses/${courseId}`)).json();
    $("courseSelect").value = courseId;
    this.sessions = this.course.chapters.flatMap((ch) => ch.sessions.map((s) => ({ ...s, chapter: ch.title, unit: ch.unit || "" })));
    this.renderSidebar();
    $("sourceError").textContent = "";
    try {
      await this.rail.load(this.course.has_video_class ? courseId : null);
    } catch {
      $("sourceError").textContent = "原课资料加载失败，可继续使用白板。";
      this.toast($("sourceError").textContent, true);
    }
    if (preview) return;
    if (lesson && this.sessions.some(s => s.session_id === lesson)) await this.startSession(lesson);
    else if (home) this.openHome();
    else if (this.sessions.length) this.startSession(this.sessions[0].session_id);
  }

  setZoom(z) {
    this.zoom = Math.max(0.6, Math.min(2.0, Math.round(z * 10) / 10));
    $("whiteboardCanvas").style.zoom = this.zoom;
    $("zoomLabel").textContent = `${Math.round(this.zoom * 100)}%`;
  }

  // ------------------------------------------------------------------ course home

  progressOf(sessionId) {
    return this.progress[`${this.course.course_id}/${sessionId}`] || {};
  }

  markProgress(sessionId, patch) {
    const key = `${this.course.course_id}/${sessionId}`;
    this.progress[key] = { ...(this.progress[key] || {}), ...patch };
    localStorage.setItem("hk_progress", JSON.stringify(this.progress));
  }

  statusClass(p) {
    if (p.score != null && p.score >= 0.8) return "done";
    if (p.score != null) return "good";
    if (p.started) return "tried";
    return "todo";
  }

  async openHome(refreshOnly = false) {
    const c = this.course;
    if (!c) return;
    $("homeKicker").textContent = `${c.chapters.length} 讲 · ${this.sessions.length} 节 · ${c.generation_mode}`;
    $("homeTitle").textContent = c.title;
    if (!refreshOnly) {
      this.rail.pause();
      if (this.state === "teaching") this.togglePause();
    }
    const resume = $("continueLesson");
    resume.hidden = !c.has_video_class || !this.sessions.length;
    if (!resume.hidden) {
      const last = localStorage.getItem("lesson/" + c.course_id);
      const next = this.sessions.find(s => s.session_id === last && !this.progressOf(last).finished)
        || this.sessions.find(s => !this.progressOf(s.session_id).finished) || this.sessions[0];
      resume.textContent = (last ? "继续学习" : "开始学习") + "  ·  " + next.title + "  →";
      resume.onclick = () => this.startSession(next.session_id);
    }
    const units = $("homeUnits");
    if (c.has_video_class) $("homeMastery").after(units);
    else $("papers").after(units);
    $("homeOverview").textContent = c.overview || "";
    // four-axis mastery from the server (evidence: 提问回答 / 练习 / 讲给我听)
    const stamp = this.homeStamp = Symbol();
    this.mastery = {};
    try {
      const m = await (await fetch(`/api/v1/courses/${c.course_id}/mastery`)).json();
      if (this.course !== c || stamp !== this.homeStamp) return;
      (m.mastery || []).forEach((r) => { this.mastery[r.session_id] = r; });
      $("homeMastery").innerHTML = m.course ? `<span class="k">掌握度</span>${masteryBars(m.course, true)}<span class="n">综合 ${Math.round(m.composite)}</span>` : "";
    } catch (e) {
      if (this.course !== c || stamp !== this.homeStamp) return;
      $("homeMastery").innerHTML = "";
    }
    if (this.course !== c) return;
    if (refreshOnly && !$("courseHome").classList.contains("open")) return;
    mountLabs($("labs"), c, () => this.openHome(true));
    if (this.canEditLabs) mountLabEditor($("labEditor"), c, () => $("labs").refresh());
    showExam(this, c);
    mountSprint($("sprint"), this, c);
    showStudy($("study"), this, c);
    showRecall($("recall"), this, c);
    showPapers($("papers"), this, c);
    const box = $("homeUnits");
    box.innerHTML = "";
    $("chapterLinks").replaceChildren();
    const groups = [];
    c.chapters.forEach((ch, ci) => {
      const unit = ch.unit || "";
      let g = groups[groups.length - 1];
      if (!g || g.unit !== unit) { g = { unit, chapters: [] }; groups.push(g); }
      g.chapters.push({ ...ch, index: ci });
    });
    groups.forEach((g, gi) => {
      const u = document.createElement("div");
      u.className = "home-unit";
      if (g.unit) u.innerHTML = `<div class="u">UNIT ${String(gi + 1).padStart(2, "0")} · ${escapeHtml(g.unit)}</div>`;
      g.chapters.forEach((ch) => {
        const lec = document.createElement("div");
        lec.className = "home-lecture";
        if (c.has_video_class) {
          const link = document.createElement("button");
          link.className = "pill btn";
          link.textContent = (ch.index + 1) + " · " + ch.title + " (" + ch.sessions.length + ")";
          link.onclick = () => lec.scrollIntoView({ block: "start" });
          $("chapterLinks").append(link);
        }
        lec.innerHTML = `<h3>讲次 ${ch.index + 1}：${escapeHtml(ch.title)}</h3><div class="d">${escapeHtml(ch.description || "")}</div>`;
        ch.sessions.forEach((s) => {
          const p = this.progressOf(s.session_id);
          const row = document.createElement("div");
          row.className = "home-session";
          const tags = (s.tags || []).map((t) => `<span class="tag tag-${t}">${t}</span>`).join("");
          const m = this.mastery[s.session_id];
          row.innerHTML = `<div>${escapeHtml(s.title)}<span class="tags">${tags}</span>${m ? masteryBars(m.scores) : ""}<div class="meta" style="font-size:.76rem;color:#64748b">${escapeHtml(m && m.note ? m.note : s.learning_goal)}</div></div>`;
          const learn = document.createElement("button");
          learn.className = "pill btn learn" + (p.finished ? " secondary" : "");
          learn.textContent = p.finished ? "▶ 再学一遍" : "▶ 学习";
          learn.addEventListener("click", () => { $("courseHome").classList.remove("open"); this.startSession(s.session_id); });
          const practice = document.createElement("button");
          practice.className = "pill btn";
          practice.textContent = p.score != null ? `↻ 练习 ${Math.round(p.score * 100)}%` : "↻ 练习";
          practice.addEventListener("click", async () => {
            const ok = await this.exercises.open(c.course_id, s.session_id, { onDone: (score) => { this.markProgress(s.session_id, { score }); this.openHome(); } });
            if (!ok) this.toast("这一节还没有课后练习");
          });
          const feynman = document.createElement("button");
          feynman.className = "pill btn";
          feynman.textContent = "🎤 讲给我听";
          feynman.title = "费曼回合：用自己的话讲，同学只追问不纠错";
          feynman.addEventListener("click", () => this.feynmanOpen(c.course_id, s.session_id));
          const st = document.createElement("i");
          st.className = `st ${this.statusClass(p)}`;
          row.append(learn, practice, feynman, st);
          lec.appendChild(row);
        });
        u.appendChild(lec);
      });
      const quiz = document.createElement("div");
      quiz.className = "home-quiz";
      const label = g.unit ? "单元测验" : "综合测验";
      quiz.innerHTML = `<div><div class="t">${label}：${escapeHtml(g.unit || c.title)}</div><div class="d">把这一部分所有小节的课后题连起来做一遍</div></div>`;
      const btn = document.createElement("button");
      btn.className = "pill btn primary";
      btn.textContent = "开始测验";
      btn.addEventListener("click", async () => {
        const ids = g.chapters.flatMap((ch) => ch.sessions.map((s) => s.session_id));
        const ok = await this.exercises.openMany(c.course_id, ids, { onDone: (score) => { ids.forEach((id) => this.markProgress(id, { quiz: score })); this.openHome(); } });
        if (!ok) this.toast("这一部分还没有习题");
      });
      quiz.appendChild(btn);
      u.appendChild(quiz);
      box.appendChild(u);
    });
    $("courseHome").classList.add("open");
  }

  async startSession(sessionId, fromStep = null, { skipEntry = false, level = null, paused = false } = {}) {
    // a fresh start asks the server whether it needs a prerequisite check first; the level itself is
    // decided server-side from evidence unless the learner picked one (档位 button)
    if (fromStep == null && !skipEntry) {
      this.rail.pause();
      if (this.state === "teaching") this.togglePause();
      const entry = await this.fetchEntry(sessionId);
      if (entry && entry.needs_diagnosis && entry.questions.length) { this.openEntry(sessionId, entry); return; }
    }
    level = level || this.profileLevel || null;
    if (!this.ws.isOpen) { this.toast("正在重连，请稍后再试"); return; }
    this.stopVoice();
    this.lastMainStep = fromStep;
    this.sessionLevel = level;
    this.pauseOnReady = paused;
    this.currentPlay = this.lastPlay = null;
    this.sessionId = sessionId;
    const linked = this.rail.show(sessionId);
    document.body.classList.toggle("with-source", linked);
    $("toggleSource").hidden = !linked;
    if (linked) {
      const paper = this.rail.source.format === "paper";
      const textOnly = paper && !this.rail.source.pdf && !this.rail.source.url;
      document.querySelector('[data-panel="reading"]').hidden = textOnly;
      document.querySelector('[data-panel="media"]').textContent = textOnly ? "教材" : paper ? "原文" : "原课";
      $("toggleSource").textContent = textOnly ? "教材" : paper ? "论文" : "原课";
      localStorage.setItem("lesson/" + this.course.course_id, sessionId);
      $("sourceHeading").textContent = this.rail.source.title;
    }
    this.showSource(linked && !matchMedia("(max-width: 820px)").matches, "media");
    this.markProgress(sessionId, { started: true });
    $("courseHome").classList.remove("open");
    this.exercises.close();
    this.suspended = null;
    this.interject = null;
    this.clock.stop();
    this.resetSelection();
    $("interjectBox").classList.remove("open");
    this.board.clear();
    this.speakText.clear();
    this.pendingDecos.clear();
    this.widgetControls.clear();
    this.transcript = [];
    this.interject = null;
    this.currentStep = null;
    this.setSubtitle("");
    $("askRow").inert = false;
    $("askRow").innerHTML = "";
    $("nextSessionHint").style.display = "none";
    $("exerciseHint").style.display = "none";
    const idx = this.sessions.findIndex((s) => s.session_id === sessionId);
    $("sessionCounter").textContent = `${idx + 1} / ${this.sessions.length}`;
    $("sessionTitle").textContent = this.sessions[idx]?.title || "";
    this.ws.send({ type: "start_session", course_id: this.course.course_id, session_id: sessionId, from_step_id: fromStep, tts_speed: this.speed, level: level || null });
    this.renderSidebar();
  }

  // ------------------------------------------------------------------ adaptive entry (SYSTEM_DESIGN §10.2)
  async fetchEntry(sessionId) {
    try {
      const r = await fetch(`/api/v1/courses/${this.course.course_id}/sessions/${sessionId}/entry`);
      return r.ok ? await r.json() : null;
    } catch (e) { return null; }
  }

  openEntry(sessionId, entry) {
    const view = $("entryView");
    view.classList.add("open");
    $("entryNote").textContent = `这节课建立在「${entry.prereqs.map((p) => p.title).join("、")}」上。先做 ${entry.questions.length} 道小题，我好知道从哪讲起。`;
    const body = $("entryBody");
    body.innerHTML = "";
    let answered = 0;
    const done = () => { answered += 1; $("entryCounter").textContent = `${answered} / ${entry.questions.length}`; if (answered >= entry.questions.length) { $("entryDone").style.display = ""; $("entrySkip").style.display = "none"; } };
    entry.questions.forEach((q, i) => {
      const box = document.createElement("div");
      box.className = "entry-q";
      const stem = document.createElement("div"); stem.className = "stem";
      renderMarkdownInto(stem, `${i + 1}. ${q.stem}`);
      box.appendChild(stem);
      const fb = document.createElement("div"); fb.className = "fb";
      const grade = async (body) => {
        const r = await fetch("/api/v1/grade", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ course_id: q.course_id, session_id: q.session_id, exercise_id: q.exercise_id, ...body }) });
        return r.ok ? await r.json() : { correct: false, feedback: "" };
      };
      if (q.kind === "single_choice") {
        const opts = document.createElement("div"); opts.className = "opts";
        (q.options || []).forEach((o, j) => {
          const b = document.createElement("button"); renderMarkdownInto(b, o);
          b.addEventListener("click", async () => {
            if (opts.dataset.done) return; opts.dataset.done = "1";
            const res = await grade({ answer_index: j });
            b.classList.add(res.correct ? "correct" : "wrong");
            fb.textContent = res.correct ? "✓ 对" : `✗ 答案是「${res.answer || ""}」`;
            done();
          });
          opts.appendChild(b);
        });
        box.appendChild(opts);
      } else {
        const input = document.createElement("input"); input.placeholder = "填空，回车提交";
        armImeGuard(input);
        input.addEventListener("keydown", async (ev) => {
          if (ev.key !== "Enter" || input.disabled || imeBlocksSubmit(ev)) return;
          input.disabled = true;
          const res = await grade({ answer_text: input.value });
          fb.textContent = res.correct ? "✓ 对" : `✗ 答案是「${res.answer || ""}」`;
          done();
        });
        box.appendChild(input);
      }
      box.appendChild(fb);
      body.appendChild(box);
    });
    $("entryCounter").textContent = `0 / ${entry.questions.length}`;
    $("entryDone").style.display = "none";
    $("entrySkip").style.display = "";
    const close = () => { view.classList.remove("open"); $("entryDone").onclick = $("entrySkip").onclick = $("entryClose").onclick = null; };
    $("entryDone").onclick = () => { close(); this.startSession(sessionId, null, { skipEntry: true }); };
    $("entrySkip").onclick = $("entryClose").onclick = () => { close(); this.startSession(sessionId, null, { skipEntry: true }); };
  }

  on_level_update(m) {
    this.level = m.level;
    const btn = $("levelBtn");
    const label = { novice: "打基础", standard: "标准", fast: "快进" }[m.level] || m.level;
    btn.textContent = `档位 · ${label}`;
    btn.dataset.level = m.level;
    btn.title = m.reason ? `${m.reason}（点击切换：慢一点 / 标准 / 快一点 / 自动）` : "讲解档位";
    (m.skipped_steps || []).forEach((id) => { const k = this.keypoints.find((x) => x.step_id === id); if (k) k.skipped = true; });
    this.renderKeypoints(this.currentStep);
    if (m.reason) this.toast(`${label}：${m.reason}`);
  }

  async cycleLevel() {
    const order = [null, "novice", "standard", "fast"];
    const cur = this.profileLevel === undefined ? null : this.profileLevel;
    const next = order[(order.indexOf(cur) + 1) % order.length];
    this.profileLevel = next;
    await fetch(`/api/v1/courses/${this.course.course_id}/profile`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ level: next }) });
    const label = next ? { novice: "打基础", standard: "标准", fast: "快进" }[next] : "自动";
    $("levelBtn").textContent = `档位 · ${label}`;
    $("levelBtn").dataset.level = next || "";
    if (this.sessionId && this.state !== "idle") this.startSession(this.sessionId, null, { skipEntry: true, level: next || null });
  }

  skipStep() {
    const play = this.currentPlay;
    if (!play?.finish) return;
    if (this.state === "interjecting") {
      this.finishSpeech();
      return;
    }
    if (this.state !== "teaching") return;
    this.clock.stop();
    play.finish(true);
  }

  finishSpeech() {
    if (!this.currentPlay) return;
    if (this.clock.segment) this.clock.skipToEnd();
    else this.currentPlay.finish(false);
  }

  replaySegment() {
    const play = this.currentPlay || this.lastPlay;
    if (!play?.start) return;
    play.start(0);
  }

  seekForward(ms = 5000) {
    if (!this.clock.segment) return;
    this.clock.seekBy(ms);
  }

  syncTransportControls() {
    const live = !!this.currentPlay && !!this.clock.segment;
    const hasLast = !!(this.currentPlay || this.lastPlay);
    const replay = $("replayBtn");
    const finish = $("finishSpeechBtn");
    const ffwd = $("ffwdBtn");
    const skip = $("skipBtn");
    if (replay) replay.disabled = !hasLast;
    if (finish) finish.disabled = !live;
    if (ffwd) ffwd.disabled = !live;
    if (skip) skip.disabled = !live || (this.state !== "teaching" && this.state !== "interjecting");
  }

  // ------------------------------------------------------------------ feynman round

  initFeynman() {
    this.fm = { courseId: null, sessionId: null, round: 0, max: 4 };
    $("fmClose").addEventListener("click", () => $("feynmanView").classList.remove("open"));
    $("mapClose").addEventListener("click", () => $("mapView").classList.remove("open"));
    $("levelBtn").addEventListener("click", () => this.cycleLevel());
    $("skipBtn").addEventListener("click", () => this.skipStep());
    $("replayBtn").addEventListener("click", () => this.replaySegment());
    $("finishSpeechBtn").addEventListener("click", () => this.finishSpeech());
    $("ffwdBtn").addEventListener("click", () => this.seekForward(5000));
    $("openMap").addEventListener("click", () => this.openConceptMap());
    $("openCheatsheet").addEventListener("click", () => {
      if (this.course) window.open(`/api/v1/courses/${this.course.course_id}/cheatsheet`, "_blank");
    });
    $("fmSend").addEventListener("click", () => this.feynmanSend());
    $("fmDone").addEventListener("click", () => this.feynmanSummary());
  }

  async openConceptMap() {
    const c = this.course;
    if (!c) return;
    $("mapView").classList.add("open");
    $("mapMeta").textContent = "生成中…";
    $("mapCanvas").innerHTML = "";
    let map;
    try {
      const res = await fetch(`/api/v1/courses/${c.course_id}/concept_map`);
      if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
      map = await res.json();
    } catch (e) { $("mapMeta").textContent = ""; $("mapNote").textContent = `概念地图生成失败：${e.message}`; return; }
    const { renderConceptMap } = await import("./concept-map.js");
    const titles = Object.fromEntries(this.sessions.map((s) => [s.session_id, s.title]));
    $("mapMeta").textContent = `${map.nodes.length} 个概念 · ${map.edges.length} 条关系${map.source === "structure" ? " · 结构图（未配置模型）" : ""}`;
    $("mapNote").textContent = map.note || "";
    renderConceptMap($("mapCanvas"), map, {
      mastery: this.mastery || {},
      sessionTitle: (id) => titles[id],
      onOpen: (n) => {
        const sid = (n.sessions || [])[0];
        if (!sid) return;
        $("mapView").classList.remove("open");
        $("courseHome").classList.remove("open");
        this.startSession(sid);
      },
    });
  }

  async feynmanOpen(courseId, sessionId) {
    const res = await fetch(`/api/v1/courses/${courseId}/sessions/${sessionId}/feynman/start`, { method: "POST" });
    if (!res.ok) { this.toast((await res.json().catch(() => ({}))).detail || "无法开始费曼回合"); return; }
    const data = await res.json();
    if (data.llm === false) { this.toast("费曼回合需要配置 LLM；当前服务端没有模型 key"); return; }
    this.fm = { courseId, sessionId, round: 0, max: data.max_rounds };
    $("feynmanView").classList.add("open");
    $("fmInput").disabled = $("fmSend").disabled = $("fmDone").disabled = false;
    $("fmSend").style.display = $("fmInput").style.display = "";
    $("fmDone").style.display = "none";
    $("fmLog").innerHTML = "";
    $("fmVerdict").innerHTML = "";
    $("fmInput").value = "";
    $("fmRound").textContent = `0 / ${data.max_rounds}`;
    $("fmPrompt").innerHTML = `<b>${escapeHtml(this.course.title)}</b>`;
    this.fmAdd("buddy", data.prompt);
    $("fmInput").focus();
  }

  fmAdd(who, text) {
    const el = document.createElement("div");
    el.className = `turn ${who}`;
    el.textContent = text;
    $("fmLog").appendChild(el);
    el.scrollIntoView({ block: "nearest" });
  }

  async feynmanRequest(action, body) {
    const fm = this.fm;
    if (fm.busy) return;
    fm.busy = true;
    $("fmInput").disabled = $("fmSend").disabled = $("fmDone").disabled = true;
    try {
      const res = await fetch(`/api/v1/courses/${fm.courseId}/sessions/${fm.sessionId}/feynman/${action}`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      if (!res.ok) throw new Error("request failed");
      const data = await res.json();
      if (fm === this.fm) return data;
    } catch {
      if (fm === this.fm) this.toast("本次请求未完成，请重试", true);
    } finally {
      fm.busy = false;
      if (fm === this.fm) $("fmInput").disabled = $("fmSend").disabled = $("fmDone").disabled = false;
    }
  }

  async feynmanSend() {
    const text = $("fmInput").value.trim();
    if (!text) return;
    const data = await this.feynmanRequest("turn", { explanation: text });
    if (!data) return;
    $("fmInput").value = "";
    this.fmAdd("me", text);
    this.fm.round = data.round;
    $("fmRound").textContent = `${data.round} / ${data.max_rounds}`;
    if (!data.done && data.question) this.fmAdd("buddy", data.question);
    $("fmDone").style.display = "";
    if (data.done) $("fmSend").style.display = $("fmInput").style.display = "none";
  }

  async feynmanSummary() {
    const data = await this.feynmanRequest("summary");
    if (!data) return;
    const verdict = $("fmVerdict");
    verdict.textContent = data.summary;
    const labels = { correct: "讲对了", incorrect: "需要纠正", unclear: "还需说明" };
    const turns = $("fmLog").querySelectorAll(".me");
    for (const m of data.marks || []) {
      const button = document.createElement("button");
      button.className = "fm-mark " + m.status;
      button.textContent = `第 ${m.turn} 轮 · ${labels[m.status]}\n「${m.quote}」\n${m.note}`
        + (m.snippet ? "\n对照板书 · " + m.snippet : "");
      button.onclick = () => {
        const turn = turns[m.turn - 1];
        if (!turn) return;
        const chars = [...turn.textContent];
        const end = m.start + [...m.quote].length;
        if (chars.slice(m.start, end).join("") !== m.quote) return;
        turns.forEach(t => { t.textContent = t.textContent; });
        const hit = document.createElement("mark");
        hit.textContent = m.quote;
        turn.replaceChildren(chars.slice(0, m.start).join(""), hit, chars.slice(end).join(""));
        hit.scrollIntoView({ block: "nearest" });
      };
      verdict.append(button);
    }
    for (const gap of data.missing || []) {
      const item = document.createElement("div");
      item.textContent = "试着补充 · " + gap;
      verdict.append(item);
    }
    if (!data.marks?.length) verdict.append("（未获得可核对的原话批注）");
    this.markProgress(this.fm.sessionId, { feynman: true });
    $("fmDone").style.display = $("fmSend").style.display = $("fmInput").style.display = "none";
    const retry = document.createElement("button");
    retry.className = "pill btn";
    retry.textContent = "再讲一遍";
    retry.onclick = () => this.feynmanOpen(this.fm.courseId, this.fm.sessionId);
    verdict.append(retry);
  }

  // ------------------------------------------------------------------ ui

  bindUi() {
    $("courseSelect").addEventListener("change", (e) => this.loadCourse(e.target.value));
    $("prevSessionBtn").addEventListener("click", () => this.navigate(-1));
    $("nextSessionBtn").addEventListener("click", () => this.navigate(1));
    $("nextSessionHint").addEventListener("click", () => this.navigate(1));
    $("exerciseHint").addEventListener("click", () => this.exercises.open(this.course.course_id, this.sessionId));
    $("playPauseBtn").addEventListener("click", () => this.togglePause());
    $("speedBtn").addEventListener("click", () => this.cycleSpeed());
    this.selector = installBoardSelection(this.board.canvas, selection => {
      this.resetSelection();
      this.interject.selection = selection;
      $("boardQuote").textContent = "「" + [selection.quote, ...(selection.labels || [])].join(" · ") + "」 ×";
      $("boardQuote").hidden = false;
      $("interjectInput").placeholder = "直接发送，或补充你的问题";
      $("interjectInput").focus();
    }, message => this.toast(message, true));
    $("boardQuote").onclick = () => this.resetSelection();
    $("circleText").onclick = () => {
      const active = $("circleText").getAttribute("aria-pressed") === "true";
      this.resetSelection();
      if (active) return;
      this.selector.start();
      $("circleText").setAttribute("aria-pressed", "true");
      $("circleText").textContent = "取消圈选";
      this.toast("在同一行板书文字上拖出椭圆，圈住想问的部分");
    };
    this.stopVoice = installVoice(this, $("voiceBtn"), $("interjectInput"));
    $("interjectBtn").addEventListener("click", () => this.beginInterject());
    armImeGuard($("interjectInput"));
    $("interjectInput").addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !imeBlocksSubmit(e)) this.sendInterject();
      if (e.key === "Escape" && !imeBlocksSubmit(e)) this.cancelInterject();
    });
    $("interjectSend").addEventListener("click", () => this.sendInterject());
    $("interjectCancel").addEventListener("click", () => this.cancelInterject());
    for (const tab of ["transcript", "outline", "inspector"]) {
      $(`tab-${tab}`).addEventListener("click", () => { this.activeTab = tab; this.renderSidebar(); });
    }
    $("toggleSidebar").addEventListener("click", () => $("sidebar").classList.toggle("open"));
    $("openHome").addEventListener("click", () => this.openHome());
    $("closeHome").addEventListener("click", () => $("courseHome").classList.remove("open"));
    $("zoomIn").addEventListener("click", () => this.setZoom(this.zoom + 0.1));
    $("zoomOut").addEventListener("click", () => this.setZoom(this.zoom - 0.1));
    $("openGenerate").addEventListener("click", () => $("generateModal").classList.add("open"));
    $("closeGenerate").addEventListener("click", () => $("generateModal").classList.remove("open"));
    initSettings();
    $("addSource").onclick = () => {
      const row = document.createElement("div");
      row.className = "row2";
      row.innerHTML = '<label>授课素材<input type="file" accept=".json,.vtt,.srt,.ipynb,.py,.pdf,.txt,.md,.markdown"></label>' +
        '<label>原课链接（可选）<input type="url" placeholder="https://…"></label><button class="pill btn">移除</button>' +
        '<label class="supplement"><input type="checkbox">配给上一讲转写，按知识点对齐</label>';
      row.querySelector("button").onclick = () => row.remove();
      $("sourceRows").append(row);
    };
    $("genProfile").onchange = () => {
      const guided = $("genProfile").value === "guided";
      $("genSources").hidden = !guided;
      if (guided && !$("sourceRows").children.length) $("addSource").click();
      for (const id of ["singleFile", "singleText", "loadExample"]) $(id).style.display = guided ? "none" : "";
      $("genMode").disabled = guided;
      $("genMode").value = guided ? "llm" : "auto";
    };
    $("ingestBtn").addEventListener("click", () => this.ingestAndPlan());
    $("buildBtn").addEventListener("click", () => this.buildFromPlan());
    $("backToImport").addEventListener("click", () => this.showGenStep("import"));
    $("loadExample").addEventListener("click", () => {
      // a tiny synthetic sample — real lecture collections live in the private content repo
      $("genContent").value = [
        "# 我的讲义标题", "",
        "## 第一节：概念",
        "用一两段话讲清一个概念，公式用 $LaTeX$，例如 $f(x) = ax^2 + bx + c$。",
        "系统会把每个二级标题变成一节课，段落变成板书与讲解。", "",
        "## 第二节：应用",
        "给一个具体数字的例子，再留一个让学生先猜后验的问题，效果最好。", "",
      ].join("\n");
    });
    document.addEventListener("keydown", (e) => {
      if (e.target.closest("#sourceRail") || e.target.tagName === "INPUT" || e.target.tagName === "TEXTAREA") return;
      if (e.code === "Space") { e.preventDefault(); this.togglePause(); }
      else if (e.code === "ArrowRight" && e.shiftKey) { e.preventDefault(); this.seekForward(5000); }
      else if (e.code === "ArrowRight") { e.preventDefault(); this.finishSpeech(); }
      else if (e.code === "KeyR" || e.code === "ArrowLeft") { e.preventDefault(); this.replaySegment(); }
    });
    this.syncTransportControls();
  }

  setConn(ok) {
    $("connDot").classList.toggle("ok", ok);
    $("connDot").title = ok ? "已连接" : "连接断开，重连中…";
  }

  setState(state) {
    this.state = state;
    const labels = { idle: "空闲", teaching: "讲解中", awaiting_answer: "等待你的回答", interjecting: "答疑中", paused: "已暂停", finished: "本节完成" };
    $("stateBadge").textContent = labels[state] || state;
    $("stateBadge").dataset.state = state;
    $("playIcon").textContent = state === "paused" ? "▶" : "❚❚";
  }

  setSubtitle(text, cursor = false) {
    $("subtitleText").textContent = text;
    $("typingCursor").style.visibility = cursor ? "visible" : "hidden";
  }

  navigate(delta) {
    const idx = this.sessions.findIndex((s) => s.session_id === this.sessionId);
    const next = this.sessions[idx + delta];
    if (next) this.startSession(next.session_id);
  }

  togglePause() {
    if (this.state === "paused") {
      this.rail.pause();
      this.clock.resume();
      this.ws.send({ type: "resume_session" });
      this.setState(this.currentStep ? "teaching" : "teaching");
    } else if (this.state === "teaching" || this.state === "awaiting_answer") {
      this.clock.pause();
      this.ws.send({ type: "pause_session" });
      this.setState("paused");
    }
  }

  cycleSpeed() {
    this.speed = SPEEDS[(SPEEDS.indexOf(this.speed) + 1) % SPEEDS.length];
    $("speedBtn").textContent = `语速 ${this.speed}×`;
    this.clock.setRate(this.speed);
    this.ws.send({ type: "set_tts_config", speed: this.speed });
  }

  addBubble(role, text, opts = {}) {
    const entry = { role, text, streaming: !!opts.streaming, kind: opts.kind || null };
    this.transcript.push(entry);
    if (this.activeTab === "transcript") this.renderSidebar();
    return entry;
  }

  renderSidebar() {
    for (const tab of ["transcript", "outline", "inspector"]) $(`tab-${tab}`).classList.toggle("active", tab === this.activeTab);
    const box = $("sidebarContent");
    box.innerHTML = "";
    if (this.activeTab === "transcript") {
      for (const m of this.transcript) {
        const b = document.createElement("div");
        b.className = `bubble ${m.role}${m.streaming ? " streaming" : ""}`;
        b.innerHTML = `<span class="who">${m.kind ? `<span class="kind">${escapeHtml(m.kind)}</span>` : ""}${m.role === "tutor" ? "导师" : "你"}</span><div class="body">${escapeHtml(m.text)}</div>`;
        box.appendChild(b);
      }
      box.scrollTop = box.scrollHeight;
    } else if (this.activeTab === "outline") {
      let lastChapter = null;
      this.sessions.forEach((s, i) => {
        if (s.chapter !== lastChapter) {
          const h = document.createElement("div");
          h.className = "outline-chapter";
          h.textContent = s.chapter;
          box.appendChild(h);
          lastChapter = s.chapter;
        }
        const item = document.createElement("div");
        item.className = `outline-item${s.session_id === this.sessionId ? " active" : ""}`;
        item.innerHTML = `<div class="t">${i + 1}. ${escapeHtml(s.title)}</div><div class="g">${escapeHtml(s.learning_goal)}</div>${s.cognitive_hurdle ? `<div class="h">误区：${escapeHtml(s.cognitive_hurdle)}</div>` : ""}`;
        item.addEventListener("click", () => this.startSession(s.session_id));
        box.appendChild(item);
      });
    } else {
      const pre = document.createElement("pre");
      pre.textContent = this.rawLog.slice(-25).map((m) => JSON.stringify(m)).join("\n");
      box.appendChild(pre);
    }
  }

  // ------------------------------------------------------------------ messages

  onMessage(m) {
    const compact = m.type === "generated_animation" ? { ...m, html: `<${m.html.length} bytes>` }
      : m.type === "illustration" && m.svg ? { ...m, svg: `<${m.svg.length} bytes>` } : m;
    this.rawLog.push(compact);
    if (this.activeTab === "inspector") this.renderSidebar();
    const h = this[`on_${m.type}`];
    if (h) h.call(this, m);
  }

  ack(stepId) { this.ws.send({ type: "action_step_complete", step_id: stepId }); }

  on_connection_established() {}
  on_pong() {}
  on_error(m) { this.toast(m.message, true); }
  on_status(m) {
    this.setState(m.state);
    if (m.detail && m.detail.startsWith("variant:")) this.toast(m.detail === "variant:deeper" ? "换个讲法再讲一遍…" : "压缩成要点…");
    if (m.detail === "drawing") this.toast("正在画示意图…");
    if (m.detail === "illustration_failed") this.toast("示意图这次没画出来，先用板书讲", true);
    this.syncTransportControls();
  }

  on_session_ready(m) {
    $("sessionTitle").textContent = m.title;
    this.board.newPage(m.title);
    const title = $("whiteboardCanvas").querySelector(".wb-page-title");
    if (title && !$("toggleSource").hidden) {
      const link = document.createElement("button");
      link.className = "chip";
      const { start, page } = this.rail.unit;
      const paper = this.rail.source.format === "paper";
      link.textContent = paper ? (this.rail.source.pdf ? "原文 · 第 " + page + " 页" : "查看教材") :
        "▷ 原课 " + Math.floor(start / 60) + ":" + String(Math.floor(start % 60)).padStart(2, "0");
      link.onclick = () => { this.showSource(true, "media"); this.rail.seekLesson(); };
      title.append(link);
    }
    this.firstBoardPending = true;
    this.keypoints = m.keypoints || [];
    this.pendingKinds = new Set();
    this.stepKinds.clear();
    this.renderKeypoints(null);
    this.setState("teaching");
    if (this.pauseOnReady) { this.pauseOnReady = false; this.togglePause(); }
    this.addBubble("tutor", m.title, { kind: "课程开场" });
    if (m.learning_goal) this.addBubble("tutor", m.learning_goal, { kind: "学习目标" });
    this.stepTitles = new Map();
  }

  renderKeypoints(currentStepId) {
    const box = $("keypoints");
    box.innerHTML = "";
    if (!this.keypoints.length) return;
    const t = document.createElement("div");
    t.className = "kp-title";
    t.textContent = "课堂要点";
    box.appendChild(t);
    const idx = this.keypoints.findIndex((k) => k.step_id === currentStepId);
    this.keypoints.forEach((k, i) => {
      const el = document.createElement("div");
      el.className = "kp" + (k.detour ? " detour" : "") + (k.skipped ? " skipped" : "") + (i === idx ? " current" : i < idx || this.state === "finished" ? " done" : "");
      const beat = k.beat ? `<span class="beat">${escapeHtml(BEAT_LABEL[k.beat] || k.beat)}</span>` : "";
      el.innerHTML = `${beat}<span>${escapeHtml(k.title)}</span><span class="dot"></span>`;
      box.appendChild(el);
    });
  }

  noteKind(kind) { this.pendingKinds.add(kind); }

  on_new_page(m) { this.board.newPage(m.title); this.ack(m.step_id); }
  on_new_column() { this.board.newColumn(); }

  on_board(m) {
    // the session's own first board is the hook; live/review boards (ids ≥ 100000) keep their titles
    const isHook = this.firstBoardPending && m.step_id < 100000;
    this.noteKind(m.title && !isHook ? m.title : "板书");
    const card = this.board.addBoard({ uid: m.board_uid, title: m.title, markdown: m.board_content, layout: m.layout, gate: m.reveal_gate_step, hook: isHook });
    card.el.sourceBoard = m;
    if (m.step_id < 100000) this.firstBoardPending = false;
    this.zoom = 1;
    this.progress = JSON.parse(localStorage.getItem("hk_progress") || "{}"); // courseId/sessionId -> {started, finished, score}
    this.ack(m.step_id);
  }

  on_illustration(m) {
    this.noteKind("示意图");
    const card = this.board.addIllustration({ uid: m.board_uid, caption: m.caption, svg: m.svg, imageUrl: m.image_url, layout: m.layout, gate: m.reveal_gate_step });
    card.el.sourceBoard = m;
    this.ack(m.step_id);
  }

  async on_graph(m) {
    this.noteKind("流程图");
    const card = await this.board.addGraph({ uid: m.board_uid, title: m.title, mermaid: m.mermaid, layout: m.layout, gate: m.reveal_gate_step });
    card.el.sourceBoard = m;
    this.ack(m.step_id);
  }

  on_generated_animation(m) {
    // teacher controls fire on the audio clock of the speak step that reveals this widget
    if (m.controls && m.controls.length) this.widgetControls.set(m.reveal_gate_step ?? m.step_id, m.board_uid);
    this.noteKind("互动动画");
    this.board.addWidget({ uid: m.board_uid, title: m.title, html: m.html, layout: m.layout, gate: m.reveal_gate_step, controls: m.controls });
    this.ack(m.step_id);
  }

  on_animation_pending(m) { this.board.addPlaceholder({ uid: m.board_uid, text: `教具生成中：${m.task_preview}`, layout: m.layout }); }
  on_animation_failed(m) { this.toast(`教具生成失败，已跳过（${m.reason}）`); }

  on_speak(m) {
    this.speakText.set(m.step_id, m.spoken_text);
    const kinds = new Set(this.pendingKinds);
    if (this.speakText.size === 1 && !kinds.size) kinds.add("导引");
    this.stepKinds.set(m.step_id, kinds);
    this.pendingKinds = new Set();
  }

  on_highlight(m) { this.queueDecoration(m); }
  on_circle(m) { this.queueDecoration(m); }
  on_spotlight(m) { this.queueDecoration(m); }
  queueDecoration(m) {
    const key = m.during_step ?? this.currentStep ?? -1;
    if (this.stepKinds.has(key)) this.stepKinds.get(key).add("圈画");
    if (!this.pendingDecos.has(key)) this.pendingDecos.set(key, []);
    this.pendingDecos.get(key).push({ ...m, drawn: false });
    if (key === this.currentStep && this.clock.currentMs >= m.at_ms) this.drawNow(m);
  }
  drawNow(d) {
    d.drawn = true;
    this.board.decorate(d.target_board_uid, { kind: d.type, snippet: d.snippet, color: d.color });
  }

  on_tts_segment(m) {
    const text = this.speakText.get(m.step_id) || "";
    this.currentStep = m.step_id;
    if (!this.interject && m.step_id < 100000) this.lastMainStep = m.step_id;
    const kinds = [...(this.stepKinds.get(m.step_id) || [])];
    this.addBubble("tutor", text, { kind: kinds.length ? kinds[0] : (m.step_id >= 100000 ? "点评" : "讲解") });
    this.renderKeypoints(m.step_id);
    this.board.openGate(m.step_id, m.duration_ms);
    const decos = this.pendingDecos.get(m.step_id) || [];
    const controlUid = this.widgetControls.get(m.step_id);
    const chars = Array.from(text);
    let acked = false;
    // marks index the JS string by UTF-16 code units; map to code points for slicing
    const start = (startMs = 0) => this.clock.play({
      url: m.audio_url,
      durationMs: m.duration_ms,
      startMs,
      onTick: (progress, ms) => {
        const n = m.marks ? Math.min(chars.length, charsAtMs(m.marks, ms, text.length, m.duration_ms))
                          : Math.floor(progress * chars.length);
        this.setSubtitle(chars.slice(0, n).join(""), progress < 1);
        for (const d of decos) if (!d.drawn && ms >= d.at_ms) this.drawNow(d);
        if (controlUid != null) this.board.tickControls(controlUid, ms);
      },
      onEnded: () => finish(false),
    });
    const result = $("askRow").querySelector(".choice-result");
    const finish = (skipped) => {
      result?.remove();
      for (const d of decos) if (!d.drawn) this.drawNow(d);
      if (controlUid != null) this.board.tickControls(controlUid, Infinity);
      this.setSubtitle(text, false);
      if (this.currentPlay?.stepId === m.step_id) this.currentPlay = null;
      this.currentStep = null;
      this.syncTransportControls();
      if (acked) return;
      acked = true;
      if (skipped) this.ws.send({ type: "skip_step", step_id: m.step_id });
      else this.ack(m.step_id);
    };
    this.currentPlay = this.lastPlay = { stepId: m.step_id, start, finish };
    start(0);
    if (this.state === "paused") this.clock.pause();
    this.syncTransportControls();
  }

  on_ask(m) {
    const row = $("askRow");
    row.innerHTML = "";
    const q = document.createElement("div");
    q.className = "ask-question";
    row.dataset.step = String(m.step_id);
    q.textContent = (m.prediction ? "先猜一猜 · " : "") + m.question;
    row.appendChild(q);
    this.addBubble("tutor", `❓ ${m.question}`, { kind: m.prediction ? "预测" : "小测" });
    const finish = (payload, label) => {
      this.rail.pause();
      row.querySelectorAll("button, input").forEach((b) => (b.disabled = true));
      this.addBubble("student", label);
      this.ws.send({ type: "question_answers", step_id: m.step_id, ...payload });
      if (m.mode !== "choice") setTimeout(() => { if (row.contains(q)) row.replaceChildren(); }, 1200);
    };
    if (m.mode === "choice") {
      const hint = document.createElement("div");
      hint.className = "ask-hint";
      hint.textContent = m.prediction ? "预测不计分，选好后一起看结果" : ASK_HINT;
      m.options.forEach((opt, i) => {
        const chip = document.createElement("button");
        chip.className = "chip";
        chip.textContent = opt.text;
        chip.addEventListener("click", () => {
          chip.classList.add("chosen");
          finish({ answer_index: i }, opt.text);
        });
        row.appendChild(chip);
      });
      if (m.prediction) {
        const skip = document.createElement("button");
        skip.className = "pill btn";
        skip.textContent = "直接看结果";
        skip.onclick = () => finish({ skip_prediction: true }, "跳过预测");
        row.appendChild(skip);
      }
      row.appendChild(hint);
    } else {
      const input = document.createElement("input");
      input.className = "ask-input";
      input.placeholder = "写下你的想法，回车提交";
      armImeGuard(input);
      input.addEventListener("keydown", (e) => {
        if (e.key !== "Enter" || imeBlocksSubmit(e) || !input.value.trim()) return;
        finish({ answer_text: input.value.trim() }, input.value.trim());
      });
      row.appendChild(input);
      input.focus();
    }
  }

  on_choice_result(m) {
    const row = $("askRow");
    if (row.dataset.step !== String(m.step_id)) return;
    const result = document.createElement("div");
    result.className = "choice-result";
    result.setAttribute("role", "status");
    const title = document.createElement("strong");
    if (m.prediction) {
      const chosen = row.querySelector(".chosen");
      title.textContent = (chosen ? "你的预测 · " + chosen.textContent + "　" : "") + "实际结果 · " + m.reveal;
    } else {
      title.textContent = m.correct ? "答对了" : "再想一想";
      result.classList.add(m.correct ? "correct" : "retry");
    }
    result.append(title);
    if (m.feedback) result.append(document.createElement("br"), m.feedback);
    row.replaceChildren(result);
  }

  on_reward_user(m) {
    this.board.addReward({ title: m.master_concept_title, description: m.master_concept_description });
  }

  on_done() {}
  async on_response_complete() {
    this.setState("finished");
    this.markProgress(this.sessionId, { finished: true });
    $("sprint").completed?.(this.sessionId);
    this.renderKeypoints(null);
    this.addBubble("tutor", "本节课程内容已讲完。你可以做几道课后练习，进入下一课，或者退出当前课程。", { kind: "结课" });
    this.setSubtitle("本节课程内容已讲完。", false);
    const ex = await (await fetch(`/api/v1/courses/${this.course.course_id}/sessions/${this.sessionId}/exercises`)).json().catch(() => ({ exercises: [] }));
    if (ex.exercises?.length) {
      $("exerciseHint").textContent = `📝 课后练习（${ex.exercises.length} 题）`;
      $("exerciseHint").style.display = "";
    }
    const idx = this.sessions.findIndex((s) => s.session_id === this.sessionId);
    if (this.sessions[idx + 1]) {
      $("nextSessionHint").textContent = `▶ 下一节：${this.sessions[idx + 1].title}`;
      $("nextSessionHint").style.display = "";
    }
  }

  // ------------------------------------------------------------------ interjection

  resetSelection() {
    this.selector.clear();
    if (this.interject) delete this.interject.selection;
    $("circleText").setAttribute("aria-pressed", "false");
    $("circleText").textContent = "圈选板书";
    $("boardQuote").hidden = true;
    $("interjectInput").placeholder = "讲到这里有什么疑问？回车发送，Esc 取消";
  }

  beginInterject() {
    if (this.interject || this.state === "idle") return;
    this.rail.pause();
    const offset = Math.round(this.clock.currentMs);
    // Suspend the main narration; the detour is a mini lesson that reuses the same action handlers.
    this.suspended = this.currentPlay
      ? { start: this.currentPlay.start, ms: offset, paused: this.state === "paused", stepId: this.currentPlay.stepId, play: this.currentPlay }
      : null;
    this.clock.stop();
    $("askRow").inert = true;
    this.syncTransportControls();
    this.ws.send({ type: "interject_start", step_id: this.currentStep, offset_ms: offset });
    this.interject = { id: null, bubble: null, text: "", done: false };
    $("interjectBox").classList.add("open");
    $("interjectInput").value = "";
    $("interjectInput").focus();
  }

  sendInterject() {
    this.stopVoice();
    const selection = this.interject?.selection;
    const text = $("interjectInput").value.trim() || (selection ? "能解释一下圈出的这部分吗？" : "");
    if (!text || !this.interject) return;
    $("interjectBox").classList.remove("open");
    this.resetSelection();
    this.addBubble("student", selection ? "「" + [selection.quote, ...(selection.labels || [])].join(" · ") + "」" + text : text);
    this.interject.bubble = this.addBubble("tutor", "正在准备岔路讲解…", { streaming: true, kind: "岔路" });
    this.interject.question = text;
    // show the detour in the keypoints list as a sub-item of the current point
    const idx = this.keypoints.findIndex((k) => k.step_id === this.suspended?.stepId);
    this.keypoints.splice(idx + 1, 0, { step_id: -1, title: `岔路：${text.slice(0, 18)}`, detour: true });
    this.renderKeypoints(this.suspended?.stepId ?? null);
    this.setSubtitle("", false);
    this.ws.send({ type: "interject_question", text, selection });
  }

  cancelInterject() {
    this.stopVoice();
    this.resetSelection();
    $("interjectBox").classList.remove("open");
    if (!this.interject) return;
    this.interject = null;
    this.ws.send({ type: "interject_resume" });
    this.resumeSuspended();
  }

  on_interject_ready(m) { if (this.interject) this.interject.id = m.interject_id; }

  on_interject_text() {}
  on_interject_audio() {}

  on_interject_done(m) {
    if (!this.interject || (this.interject.id && this.interject.id !== m.interject_id)) return;
    const b = this.interject.bubble;
    if (b) {
      b.streaming = false;
      b.text = `岔路讲解结束，回到主线。`;
      if (m.price_incomplete) b.kind = `岔路 · ${m.seconds}s · 单价未配置 · ${m.tokens} tokens`;
      else if (m.cost_usd != null) b.kind = `岔路 · ${m.seconds}s · $${Number(m.cost_usd).toFixed(4)} · ${m.tokens} tokens`;
    }
    this.interject = null;
    this.ws.send({ type: "interject_resume" });
    this.resumeSuspended();
    this.renderSidebar();
  }

  resumeSuspended() {
    $("askRow").inert = false;
    const s = this.suspended;
    this.suspended = null;
    if (s) {
      this.currentStep = s.stepId;
      this.currentPlay = this.lastPlay = s.play || { stepId: s.stepId, start: s.start };
      this.renderKeypoints(s.stepId);
      s.start(s.ms);
      if (s.paused) this.clock.pause();
      this.syncTransportControls();
    } else if (this.state === "paused") this.clock.resume();
  }

  // ------------------------------------------------------------------ generation (ingest -> plan -> build)

  showGenStep(step) {
    $("panelImport").style.display = step === "import" ? "" : "none";
    $("panelPlan").style.display = step === "import" ? "none" : "";
    for (const [id, key] of [["stepImport", "import"], ["stepPlan", "plan"], ["stepBuild", "build"]]) $(id).classList.toggle("active", key === step);
  }

  async pollJob(jobId, log) {
    let job;
    do {
      await new Promise((r) => setTimeout(r, 1500));
      job = await (await fetch(`/api/v1/jobs/${jobId}`)).json();
      log.textContent = job.events.map((e) => `[${e.stage}] ${e.detail}`).join("\n");
      log.scrollTop = log.scrollHeight;
    } while (job.status === "running");
    if (job.status === "error") throw new Error(job.error);
    return job;
  }

  async ingestAndPlan() {
    const log = $("genLog");
    const file = $("genFile").files[0];
    const content = $("genContent").value;
    const title = $("genTitle").value.trim();
    const mode = $("genMode").value;
    const guided = $("genProfile").value === "guided";
    if (!guided && !file && !content.trim()) { log.textContent = "请上传 PDF / Markdown，或粘贴讲义内容"; return; }
    $("ingestBtn").disabled = true;
    log.textContent = "正在解析讲义…";
    try {
      const form = new FormData();
      if (guided) {
        const rows = $("sourceRows").children;
        if (!rows.length) throw new Error("请添加授课素材");
        for (const [i, row] of Array.from(rows).entries()) {
          if (row.querySelector("[type=checkbox]").checked) form.append("attachments", String(i));
          const source = row.querySelector("[type=file]").files[0];
          if (!source) throw new Error("请选择文件或移除空白行");
          form.append("sources", source);
          form.append("links", row.querySelector("[type=url]").value.trim());
        }
      } else if (file) form.append("file", file);
      else form.append("content", content);
      if (title) form.append("title", title);
      const res = await fetch("/api/v1/ingest", { method: "POST", body: form });
      if (!res.ok) throw new Error((await res.json()).detail || res.statusText);
      const doc = await res.json();
      this.genDoc = doc;
      $("docSummary").textContent = `《${doc.title}》：${doc.sections} 个小节${doc.pages ? `，${doc.pages} 页` : ""}，${doc.figures} 张教材图，约 ${doc.chars} 字`;
      log.textContent += "\n正在生成教案…";
      const pres = await fetch("/api/v1/plan", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ doc_key: doc.doc_key, mode }) });
      if (!pres.ok) throw new Error((await pres.json()).detail || pres.statusText);
      const job = await this.pollJob((await pres.json()).job_id, log);
      this.genPlan = job.plan;
      if (job.estimate) log.textContent += `\n💰 生成本课粗估 ≈ $${job.estimate.usd}（${job.estimate.segments} 段，${job.estimate.widgets} 教具，${job.estimate.figures} 图）；教案费用 ${job.cost?.unpriced_models?.length ? "单价未配置" : "$" + Number(job.cost?.cost_usd || 0).toFixed(4)}`;
      this.renderPlanTree();
      this.showGenStep("plan");
    } catch (e) {
      log.textContent += `\n失败：${e.message}`;
    } finally {
      $("ingestBtn").disabled = false;
    }
  }

  renderPlanTree() {
    const tree = $("planTree");
    tree.innerHTML = "";
    const MEDIA = { board: "板书", illustration: "示意图", explorable: "探针图", threejs: "3D", reference_figure: "教材原图", mermaid: "流程图" };
    const plan = this.genPlan;
    const locations = this.genDoc.locations;
    if (locations) {
      const covered = new Set(plan.chapters.flatMap(ch => ch.sessions.flatMap(s => s.source_sections)));
      $("planHint").textContent = `素材片段覆盖 ${covered.size}/${this.genDoc.sections}。逐节检查学习目标和出处，可修改目标后生成。`;
    } else $("planHint").textContent = "可调整每段使用的媒介和提问方式。";
    let lastUnit = null;
    plan.chapters.forEach((ch, ci) => {
      if (ch.unit && ch.unit !== lastUnit) {
        const u = document.createElement("div");
        u.className = "plan-unit";
        u.textContent = `UNIT · ${ch.unit}`;
        tree.appendChild(u);
        lastUnit = ch.unit;
      }
      const h = document.createElement("div");
      h.className = "plan-chapter";
      h.innerHTML = `<span class="lec">LECTURE ${String(ci + 1).padStart(2, "0")}</span> ${escapeHtml(ch.title)}${ch.description ? ` <span class="meta">· ${escapeHtml(ch.description)}</span>` : ""}`;
      tree.appendChild(h);
      ch.sessions.forEach((s) => {
        const box = document.createElement("div");
        box.className = "plan-session";
        const tags = (s.tags || []).map((t) => `<span class="tag tag-${t}">${t}</span>`).join("");
        box.innerHTML = `<div class="t">${escapeHtml(s.title)} <span class="meta">${s.estimated_duration_min} 分钟</span> ${tags}</div>
          <div class="meta">目标：${escapeHtml(s.learning_goal)}</div>
          <div class="meta"><b>误区：</b>${escapeHtml(s.cognitive_hurdle || "—")}</div>`;
        if (locations) {
          box.querySelector(".meta:not(span)")?.remove();
          const refs = document.createElement("div");
          refs.className = "meta";
          refs.textContent = s.source_sections.map(id => {
            const sec = this.genDoc.outline.find(r => r.id === id);
            return locations[id] + (sec.pages.length ? " · p." + sec.pages[0] : " · " + sec.heading);
          }).join(" / ");
          const goal = document.createElement("input");
          goal.value = s.learning_goal;
          goal.setAttribute("aria-label", "学习目标");
          goal.oninput = () => { s.learning_goal = goal.value; };
          box.append(refs, goal);
          const flow = document.createElement("div");
          flow.textContent = s.segments.map(g => g.title + (g.media === "explorable" ? "（实验）" : "")).join(" → ");
          box.append(flow);
          tree.appendChild(box);
          return;
        }
        const kind = document.createElement("select");
        kind.setAttribute("aria-label", "教学任务");
        for (const [key, label] of Object.entries({ "": "沿用教案", concept: "理解原理", problem: "独立解题",
          practice: "动手实践", history: "理解脉络", recall: "回忆应用" })) {
          kind.add(new Option(label, key, false, key === (s.lesson_kind || "")));
        }
        kind.onchange = () => { s.lesson_kind = kind.value || null; };
        box.append("教学任务 ", kind);
        s.segments.forEach((seg, i) => {
          const row = document.createElement("div");
          row.className = "plan-seg";
          const sel = document.createElement("select");
          for (const [k, label] of Object.entries(MEDIA)) {
            const o = document.createElement("option");
            o.value = k; o.textContent = label; o.selected = seg.media === k;
            sel.appendChild(o);
          }
          sel.className = `media-${seg.media}`;
          sel.addEventListener("change", () => { seg.media = sel.value; sel.className = `media-${seg.media}`; });
          const ask = document.createElement("label");
          const cb = document.createElement("input");
          cb.type = "checkbox"; cb.checked = !!seg.ask;
          cb.addEventListener("change", () => { seg.ask = cb.checked; });
          ask.append(cb, " 提问");
          const main = document.createElement("div");
          main.innerHTML = `<div>${escapeHtml(seg.title)}</div><div class="intent">${escapeHtml(seg.intent)}${seg.media_brief ? " · " + escapeHtml(seg.media_brief) : ""}</div>`;
          const n = document.createElement("span");
          n.className = "n"; n.textContent = `${i + 1}.`;
          row.append(n, main, sel, ask);
          box.appendChild(row);
        });
        tree.appendChild(box);
      });
    });
  }

  async buildFromPlan() {
    const log = $("genLog");
    const mode = $("genMode").value;
    $("buildBtn").disabled = true;
    this.showGenStep("build");
    log.textContent = "正在按教案生成课程（写稿、画图、教具、配音）…";
    try {
      const res = await fetch("/api/v1/build", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ doc_key: this.genDoc.doc_key, plan: this.genPlan, mode }) });
      if (!res.ok) throw new Error((await res.json()).detail || res.statusText);
      const job = await this.pollJob((await res.json()).job_id, log);
      if (job.cost?.unpriced_models?.length) this.toast("部分模型未配置单价，无法计算总费用");
      else if (job.cost) this.toast(`本课生成花费 ≈ $${Number(job.cost.cost_usd).toFixed(3)}，${job.cost.calls} 次调用`);
      await this.refreshCourses();
      $("generateModal").classList.remove("open");
      this.showGenStep("import");
      await this.loadCourse(job.course_id);
    } catch (e) {
      log.textContent += `\n生成失败：${e.message}`;
      this.showGenStep("plan");
    } finally {
      $("buildBtn").disabled = false;
    }
  }

  toast(text, isError = false) {
    const t = document.createElement("div");
    t.className = `toast${isError ? " error" : ""}`;
    t.textContent = text;
    $("toasts").appendChild(t);
    setTimeout(() => t.remove(), 5000);
  }
}

window.app = new App();
