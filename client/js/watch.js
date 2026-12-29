import {element, button} from "./elements.js";

const $ = id => document.getElementById(id);
const clock = n => [Math.floor(n/3600), Math.floor(n/60)%60, Math.floor(n)%60]
  .map(x => String(x).padStart(2, "0")).join(":");

let youtube;
function loadYT() {
  if (window.YT?.Player) return Promise.resolve();
  if (!youtube) youtube = new Promise((resolve, reject) => {
    window.onYouTubeIframeAPIReady = resolve;
    const script = document.createElement("script");
    script.src = "https://www.youtube.com/iframe_api";
    script.onerror = reject;
    document.head.append(script);
  });
  return youtube;
}

function renderReading(host, reading) {
  host.replaceChildren();
  for (const item of reading) {
    element(host, "h3", item.title);
    element(host, "pre", item.text);
    if (item.image) Object.assign(element(host, "img"), {src:item.image, alt:item.title});
  }
  if (!reading.length) element(host, "p", "本节请从原课链接阅读教材。");
  host.scrollTop = 0;
}

function podCues(data) {
  const doc = data.transcript || data;
  const lang = Object.keys(doc.translations || {}).find(k => /^zh/i.test(k));
  const lines = [];
  for (const p of doc.paragraphs) for (const sentence of p.sentences) {
    if (!sentence.words.length) continue;
    const start = sentence.words[0].start, end = sentence.words.at(-1).end;
    if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || end <= start || !sentence.text) throw Error();
    lines.push({start, end, speaker:p.speaker, text:sentence.text,
      translation:doc.translations?.[lang]?.[sentence.id]?.text});
  }
  if (!lines.length) throw Error();
  return lines.sort((a,b) => a.start-b.start);
}

// Source playback can suggest another lesson. Only an explicit click changes the board.
export class SourceRail {
  constructor(app) {
    this.app = app;
    this.seq = 0;
    this.units = new Map();
    this.notes = new Map();
    this.position = 0;
    $("start").onclick = () => this.online();
    $("readAlong").onclick = () => this.toggleClock();
    $("scrub").oninput = e => this.seek(+e.target.value);
    $("back").onclick = () => this.seek(Math.max(0, this.position-10));
    $("replay").onclick = () => this.seekLesson();
    $("connect").onclick = () => {
      const link = !this.linked;
      this.stop();
      this.linked = link;
      $("screen").hidden = true;
      if (link) {
        $("connect").textContent = "断开原课";
        this.requestPosition();
      }
    };
    $("file").onchange = e => this.localFile(e.target);
    $("pod").onchange = e => this.importPod(e.target);
    $("save").onclick = () => this.save();
    $("note").oninput = () => {
      clearTimeout(this.pending);
      this.pending = setTimeout(() => this.save(), 650);
      $("saved").textContent = "未保存";
    };
    $("locate").onclick = () => {
      $("search").value = "";
      $("search").oninput();
      this.highlight(true);
    };
    $("search").oninput = () => {
      const q = $("search").value.trim().toLowerCase();
      for (const cue of this.source.cues) cue.node.hidden = !cue.node.textContent.toLowerCase().includes(q);
    };
    window.addEventListener("message", e => this.receivePosition(e));
    window.addEventListener("companion-ready", () => { $("connect").hidden = !this.source?.youtube; });
    window.addEventListener("pagehide", () => this.save());
    setInterval(() => this.poll(), 400);
    setInterval(() => {
      if (this.readingClock || this.linked || this.local && !this.local.paused || this.player?.getPlayerState?.() === 1) this.save();
    }, 12000);
  }

  async load(courseId) {
    this.save();
    this.stop();
    this.unit = this.source = null;
    this.units.clear();
    this.notes = new Map();
    $("note").value = "";
    $("reading").replaceChildren();
    $("paper").replaceChildren();
    $("cues").replaceChildren();
    const ticket = this.ticket = {};
    if (!courseId) return false;
    this.url = "/api/v1/courses/" + encodeURIComponent(courseId) + "/watch";
    const res = await fetch(this.url);
    if (!res.ok) throw new Error("原课读取失败 " + res.status);
    const data = await res.json();
    if (ticket !== this.ticket) return false;
    for (const s of data.sources) {
      s.anchors = s.units.filter(u => u.follow).sort((a,b) => a.start-b.start);
      for (const unit of s.units) this.units.set(unit.sid, {unit, source:s});
    }
    for (const note of data.notes) this.notes.set(note.sid, note);
    return true;
  }

  show(sid) {
    const next = this.units.get(sid);
    if (this.unit && next?.unit === this.unit) {
      this.pause();
      return true;
    }
    this.save();
    this.pause();
    if (!next || this.source !== next.source) this.stop();
    this.unit = next?.unit;
    if (!next) {
      this.source = null;
      return false;
    }
    const {unit, source} = next;
    const saved = this.notes.get(sid);
    this.position = saved?.position ?? unit.start;
    if (this.source !== source) this.switchSource(source);
    $("note").value = saved?.note || "";
    $("saved").textContent = "";
    $("replay").hidden = source.format === "paper";
    $("replay").textContent = "↺ " + clock(unit.start);
    renderReading($("reading"), unit.reading);
    $("sourceRail").scrollTop = 0;
    if (source.format === "paper") {
      const query = source.pdf_index ? "?index=" + source.pdf_index : "";
      $("pdf").href = this.url + "/paper" + query + "#page=" + unit.page;
      $("original").href = source.url.split("#")[0] + "#page=" + unit.page;
      $("paper").replaceChildren();
      if (source.pdf) {
        const frame = element($("paper"), "iframe");
        frame.title = source.title;
        frame.src = $("pdf").href;
      } else renderReading($("paper"), unit.reading);
      $("jumpSource").hidden = true;
    } else {
      this.seek(this.position, true);
    }
    return true;
  }

  async save() {
    clearTimeout(this.pending);
    if (!this.unit) return;
    const item = {sid:this.unit.sid, position:this.position, note:$("note").value};
    this.notes.set(item.sid, item);
    $("saved").textContent = "保存中…";
    const current = () => this.unit?.sid === item.sid && this.notes.get(item.sid) === item && $("note").value === item.note;
    try {
      const res = await fetch(this.url, {method:"PUT", headers:{"Content-Type":"application/json"},
        body:JSON.stringify(item), keepalive:true});
      if (!res.ok) throw Error();
      if (current()) $("saved").textContent = "已保存";
    } catch {
      if (current()) $("saved").textContent = "保存失败，请重试";
    }
  }

  takeAudio() {
    if (this.app.state === "teaching") this.app.togglePause();
  }

  pause() {
    this.player?.pauseVideo?.();
    this.local?.pause();
    if (this.readingClock) this.toggleClock();
    if (this.linked) this.requestPosition({pause:true});
  }

  stop() {
    if (this.linked) this.requestPosition({pause:true, disconnect:true});
    this.linked = this.readingClock = false;
    $("connect").textContent = "连接原课标签页";
    $("readAlong").textContent = "▶ 时间轴跟读";
    this.player?.destroy?.();
    this.player = null;
    this.local?.pause();
    this.local = null;
    if (this.blob) URL.revokeObjectURL(this.blob);
    this.blob = null;
    clearTimeout(this.timeout);
    $("screen").replaceChildren();
    $("screen").hidden = false;
    $("notice").textContent = "";
  }

  switchSource(s) {
    this.source = s;
    $("search").value = "";
    const paper = s.format === "paper";
    for (const id of ["screen","sync","parallel","podLabel"]) $(id).hidden = paper;
    $("file").parentElement.hidden = paper;
    $("connect").hidden = !s.youtube || !document.documentElement.dataset.companion;
    $("start").hidden = !s.youtube || s.external_only || paper;
    $("pdf").hidden = !paper || !s.pdf;
    $("original").hidden = !s.url && !s.youtube;
    $("original").href = s.url;
    $("original").textContent = paper ? "打开论文 ↗" : "原课 ↗";
    $("paper").replaceChildren();
    if (s.external_only && !paper) {
      $("screen").hidden = true;
      $("notice").textContent = "原课不允许站外播放。打开原课后，点击时间轴跟读，或用同步扩展连接原课标签页。";
    } else if (!paper) {
      const el = element($("screen"), "div");
      el.id = "player";
      if (!s.youtube) $("screen").hidden = true;
      if (s.youtube) {
        el.tabIndex = 0;
        el.setAttribute("role", "button");
        el.setAttribute("aria-label", "载入视频");
        el.onclick = () => this.online();
        el.onkeydown = e => { if (e.key === "Enter") this.online(); };
      }
    }
    this.renderCues();
  }

  renderCues() {
    const s = this.source;
    this.active = null;
    $("credit").textContent = s.override ? "本机载入的 Lumen Pod 转写 · 刷新后恢复课程时间轴" : s.credit;
    $("timeline").hidden = s.format === "paper" || !s.cues.length;
    $("scrub").max = Math.max(s.cues.at(-1)?.end || 0, ...s.units.map(u => u.start + 60));
    $("cues").replaceChildren();
    for (const cue of s.cues) {
      const row = button($("cues"), "", () => this.seek(cue.start));
      row.className = "cue";
      element(row, "time", clock(cue.start));
      element(row, "span", [cue.speaker, cue.text, cue.translation].filter(Boolean).join("\n"));
      cue.node = row;
    }
  }

  highlight(force = false) {
    const {source, position} = this;
    const cues = source.cues;
    let left = 0, right = cues.length;
    while (left < right) {
      const mid = (left+right)>>1;
      if (cues[mid].start <= position) left = mid+1;
      else right = mid;
    }
    const hit = cues[left-1], row = hit && position < hit.end ? hit.node : null;
    if (row !== this.active || force) {
      this.active?.classList.remove("active");
      this.active = row;
      row?.classList.add("active");
      if (row && !row.hidden && (force || $("follow").checked)) {
        const box = $("cues");
        box.scrollTop += row.getBoundingClientRect().top-box.getBoundingClientRect().top-box.clientHeight/3;
      }
    }
    $("elapsed").textContent = clock(position);
    $("scrub").value = position;
    const placeholder = $("player");
    if (placeholder && !this.player) placeholder.textContent = (source.youtube ? "▶  " : "") + source.title + "\n" + clock(position);
    if (source.youtube) $("original").href = "https://www.youtube.com/watch?v=" + source.youtube + "&t=" + Math.floor(position) + "s";
    const match = source.anchors.filter(x => x.start <= position).at(-1);
    const stillHere = !this.unit.follow && this.unit.start <= position && match?.start <= this.unit.start;
    const jump = $("jumpSource");
    jump.hidden = !match || match === this.unit || stillHere;
    if (!jump.hidden) {
      const lesson = this.app.sessions.find(s => s.session_id === match.sid);
      jump.textContent = "前往白板 · " + (lesson?.title || match.sid);
      jump.onclick = () => {
        this.pause();
        this.app.startSession(match.sid);
      };
    }
  }

  seekLesson() {
    if (!this.unit) return;
    if (this.source.format === "paper") {
      $("sourceRail").scrollTop = 0;
      const frame = $("paper").querySelector("iframe");
      if (frame) frame.src = $("pdf").href;
    }
    else this.seek(this.unit.start);
  }

  seek(at, paused = false) {
    this.position = at;
    if (this.linked) this.requestPosition({seek:at, pause:paused});
    if (this.local) this.local.currentTime = at;
    this.player?.seekTo?.(at, true);
    if (paused) this.player?.pauseVideo?.();
    this.highlight(true);
  }

  requestPosition(command = {}) {
    window.postMessage({type:"lesson-position", videoId:this.source.youtube, seq:++this.seq, ...command}, location.origin);
  }

  receivePosition(e) {
    if (!this.linked || e.source !== window || e.origin !== location.origin || e.data?.type !== "lesson-time" ||
        e.data.videoId !== this.source.youtube || e.data.seq !== this.seq) return;
    const ok = Number.isFinite(e.data.at) && e.data.at >= 0;
    $("notice").textContent = ok ? "已连接原课，点击字幕可定位。" : "等待原课。请在同一浏览器打开唯一对应的 YouTube 页面并开始播放。";
    if (ok) {
      if (e.data.playing) this.takeAudio();
      this.position = e.data.at;
      this.highlight();
    }
  }

  poll() {
    if (!this.unit) return;
    if (this.linked) this.requestPosition();
    if (this.player?.getPlayerState?.() === 1) {
      if (!this.wasPlaying) this.takeAudio();
      this.wasPlaying = true;
      this.position = this.player.getCurrentTime();
      this.highlight();
    } else this.wasPlaying = false;
    if (this.readingClock) {
      const now = performance.now(), end = +$("scrub").max;
      this.position = Math.min(end, this.position+(now-this.lastTick)/1000);
      this.lastTick = now;
      this.highlight();
      if (this.position >= end) this.toggleClock();
    }
  }

  toggleClock() {
    if (this.readingClock) {
      this.readingClock = false;
      $("readAlong").textContent = "▶ 时间轴跟读";
      return;
    }
    this.stop();
    this.takeAudio();
    $("screen").hidden = true;
    this.readingClock = true;
    this.lastTick = performance.now();
    $("readAlong").textContent = "Ⅱ 暂停跟读";
    $("notice").textContent = "独立计时，无音视频。可在另一窗口同步播放原课，拖动滑块校准时间。";
  }

  async online() {
    this.stop();
    const target = element($("screen"), "div");
    const fail = () => { $("notice").textContent = "播放器未就绪。可打开原课或选择本地视频，白板仍可使用。"; };
    $("notice").textContent = "连接 YouTube…";
    this.timeout = setTimeout(fail, 10000);
    try {
      await loadYT();
      if (!target.isConnected) return;
      this.player = new YT.Player(target, {videoId:this.source.youtube,
        playerVars:{start:Math.floor(this.position), playsinline:1, origin:location.origin},
        events:{
          onReady:e => {
            if (e.target !== this.player) return;
            clearTimeout(this.timeout);
            $("notice").textContent = "";
          },
          onError:e => { if (e.target === this.player) { clearTimeout(this.timeout); fail(); } }
        }});
    } catch {
      youtube = null;
      if (target.isConnected) { clearTimeout(this.timeout); fail(); }
    }
  }

  localFile(input) {
    const file = input.files[0];
    if (!file) return;
    this.stop();
    this.blob = URL.createObjectURL(file);
    const v = this.local = element($("screen"), "video");
    v.controls = v.playsInline = true;
    v.onplay = () => { if (this.local === v) this.takeAudio(); };
    v.onloadedmetadata = () => { if (this.local === v) v.currentTime = this.position; };
    v.ontimeupdate = () => {
      if (this.local === v && v.readyState >= 2) {
        this.position = v.currentTime;
        this.highlight();
      }
    };
    v.onerror = () => { if (this.local === v) $("notice").textContent = "本机无法播放这个格式，请换用浏览器支持的音视频文件。"; };
    v.src = this.blob;
    input.value = "";
  }

  async importPod(input) {
    const file = input.files[0], current = this.source;
    if (!file) return;
    input.value = "";
    try {
      const lines = podCues(JSON.parse(await file.text()));
      if (current !== this.source) return;
      current.cues = lines;
      current.override = true;
      $("search").value = "";
      this.renderCues();
      this.highlight(true);
    } catch {
      if (this.source === current) $("notice").textContent = "未识别有效的 Pod 词级时间轴，保留当前字幕。";
    }
  }
}
