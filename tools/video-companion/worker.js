async function query({videoId, seek, pause}) {
  if (!/^[a-zA-Z0-9_-]{11}$/.test(videoId)) return null;
  const tabs=await chrome.tabs.query({url:"https://www.youtube.com/watch*"});
  const matches=tabs.filter(t=>new URL(t.url).searchParams.get("v")===videoId);
  if(matches.length!==1) return null;
  const [answer]=await chrome.scripting.executeScript({
    target:{tabId:matches[0].id},
    args:[videoId,Number.isFinite(seek) && seek>=0 ? seek : null,pause===true],
    func:(id,time,stop)=>{
      const url=new URL(location.href);
      if(url.pathname!=="/watch" || url.searchParams.get("v")!==id) return null;
      const video=document.querySelector("#movie_player:not(.ad-showing) video");
      if(!video || !Number.isFinite(video.duration)) return null;
      if(time!==null && time<=video.duration) video.currentTime=time;
      if(stop) video.pause();
      return {at:video.currentTime,playing:!video.paused};
    }
  });
  return answer?.result ?? null;
}
chrome.runtime.onMessage.addListener((message,sender,reply)=>{
  if(!sender.url || new URL(sender.url).origin!=="http://127.0.0.1:18777" ||
     !["/", "/index.html"].includes(new URL(sender.url).pathname)) return;
  query(message).then(reply,()=>reply(null));
  return true;
});
