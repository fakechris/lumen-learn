// One utterance per gesture. A stale recognizer must never submit to a new lesson.
export function installVoice(app, button, input) {
  const Recognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  let active;
  const stop = () => {
    const old = active;
    active = null;
    button.textContent = "🎙";
    button.setAttribute("aria-pressed", "false");
    old?.abort();
  };
  button.onclick = () => {
    if (active) { stop(); return; }
    if (!Recognition) { app.toast("当前浏览器不支持语音识别，请用文字提问", true); return; }
    if (!app.ws.isOpen || !["teaching","paused","awaiting_answer"].includes(app.state) && !app.interject) {
      app.toast("请在课堂中使用语音提问"); return;
    }
    if (app.interject?.question) return;
    if (!app.voiceConsent) {
      if (!window.confirm("浏览器可能将语音发送到其识别服务。识别完成后将自动提交问题，点击麦克风可停止。继续吗？")) return;
      app.voiceConsent = true;
    }
    const opened = !app.interject;
    if (opened) app.beginInterject();
    const turn = app.interject;
    if (!turn) return;
    const prefix = input.value;
    const fail = () => {
      stop();
      app.toast("未能完成语音识别，请检查麦克风权限或输入文字", true);
      if (opened && !input.value) app.cancelInterject();
    };
    try {
      const rec = active = new Recognition();
      button.textContent = "停止";
      button.setAttribute("aria-pressed", "true");
      rec.lang = "zh-CN";
      rec.interimResults = true;
      rec.continuous = false;
      rec.onresult = e => {
        if (rec !== active || app.interject !== turn) return;
        const results = Array.from(e.results);
        input.value = prefix + results.map(r => r[0].transcript).join("");
        if (results.every(r => r.isFinal) && input.value.trim()) {
          stop();
          app.sendInterject();
        }
      };
      rec.onerror = rec.onend = () => { if (active === rec) fail(); };
      rec.start();
    } catch { fail(); }
  };
  input.addEventListener("input", () => { if (active) stop(); });
  return stop;
}
