if(location.origin==="http://127.0.0.1:18777" && location.pathname==="/watch.html"){
  let enabled=false;
  document.addEventListener("click",event=>{
    if(event.isTrusted && event.target.id==="connect") enabled=true;
  },true);
  document.documentElement.dataset.companion="ready";
  window.addEventListener("message",async e=>{
    if(!enabled || e.source!==window || e.origin!==location.origin || e.data?.type!=="lesson-position") return;
    const {videoId,seek,seq}=e.data;
    try {
      const at=await chrome.runtime.sendMessage({videoId,seek});
      window.postMessage({type:"lesson-time",videoId,at,seq},location.origin);
    } catch { enabled=false; }
  });
}
