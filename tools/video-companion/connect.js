if (location.origin === "http://127.0.0.1:18777" && ["/", "/index.html"].includes(location.pathname)) {
  let enabled = false;
  document.addEventListener("click", event => {
    if (event.isTrusted && event.target.id === "connect") enabled = true;
  }, true);
  document.documentElement.dataset.companion = "ready";
  window.dispatchEvent(new Event("companion-ready"));
  window.addEventListener("message", async e => {
    if (!enabled || e.source !== window || e.origin !== location.origin || e.data?.type !== "lesson-position") return;
    const {videoId, seek, seq, pause, disconnect} = e.data;
    if (disconnect) enabled = false;
    let status;
    try {
      status = await chrome.runtime.sendMessage({videoId, seek, pause});
    } catch {
      enabled = false;
    }
    window.postMessage({type: "lesson-time", videoId, at: status?.at, playing: status?.playing, seq}, location.origin);
  });
}
