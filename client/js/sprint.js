import { button, element } from "./elements.js";

// Keep one live plan per loaded course. The clock begins on the first task.
export function mountSprint(host, app, course) {
  if (host.course === course) return;
  host.course = course;
  host.active = null;
  host.stop?.();
  host.replaceChildren();
  const controls = element(host, "div");
  const label = element(controls, "label", "今天有 ");
  const minutes = element(label, "input");
  Object.assign(minutes, { type:"number", required:true, min:2, max:180, value:15 });
  label.append(" 分钟");
  const generate = button(controls, "安排复习", build);
  const timer = element(controls, "output");
  const stop = button(controls, "结束计时", () => {
    host.stop();
    pane.inert = true;
    timer.textContent = "计时已结束";
    generate.disabled = false;
  });
  stop.hidden = true;
  const pane = element(host, "div");
  const notice = element(host, "small");
  let interval, end, plan;
  host.stop = () => {
    clearInterval(interval);
    stop.hidden = true;
    minutes.disabled = false;
    end = 0;
  };
  host.notify = () => {
    const n = Object.values(host.frequencies || {}).reduce((a,b) => a+b, 0);
    notice.textContent = n ? `下次安排将参考已归类的 ${n} 道历年题。只使用各节题数。` : "可先在历年题分析中归类，按出题频次调整优先级。";
  };
  minutes.oninput = () => {
    pane.replaceChildren();
    timer.textContent = "";
  };
  host.frequencies = {};
  host.notify();
  function tick() {
    const remaining = Math.max(0, Math.ceil((end - Date.now())/1000));
    timer.textContent = `剩余 ${Math.floor(remaining/60)}:${String(remaining%60).padStart(2,"0")}`;
    if (!remaining) {
      host.stop();
      pane.inert = true;
      generate.disabled = false;
      timer.textContent = "时间到，可重新安排";
      app.toast("本轮时间已到，当前任务可继续完成");
    }
  }
  function start() {
    if (end) return;
    end = Date.now() + plan.minutes * 60000;
    generate.disabled = minutes.disabled = true;
    stop.hidden = false;
    tick();
    interval = setInterval(tick, 1000);
  }
  async function build() {
    if (!minutes.reportValidity()) return;
    generate.disabled = minutes.disabled = true;
    pane.inert = false;
    pane.textContent = "正在核对课件时长和练习记录…";
    timer.textContent = "";
    try {
      const res = await fetch(`/api/v1/courses/${course.course_id}/sprint`, {
        method:"POST", headers:{"Content-Type":"application/json"},
        body:JSON.stringify({minutes:Number(minutes.value), frequencies:host.frequencies}),
      });
      if (!res.ok) throw new Error("无法生成安排，请检查课件后重试");
      plan = await res.json();
      if (app.course !== course) return;
      pane.replaceChildren();
      element(pane, "b", `预计 ${plan.spent} / ${plan.minutes} 分钟 · ${plan.lessons.length} 节讲解 · ${plan.checks.length} 道自测`);
      element(pane, "small", "按课件原速估算，练习每题约 2 分钟。首项开始计时，互动和答疑可能延长。");
      const items = [...plan.checks.filter(q => q.transfer), ...plan.lessons, ...plan.checks.filter(q => !q.transfer)];
      if (!items.length) element(pane, "p", "时间不足以安排完整讲解，暂无可用短题。请增加时间或查看下面暂缓的小节。");
      for (const q of items) {
        const row = element(pane, "section");
        const text = element(row, "div");
        element(text, "strong", q.title);
        element(text, "small", q.minutes + " 分钟 · " + q.reason);
        if (q.transfer) row.dataset.transfer = q.transfer;
        const launch = button(row, q.transfer ? "换题" : q.sid ? "听讲" : "自测", async () => {
          try {
            if (q.transfer) {
              const target = document.querySelector(`.transfer section[data-event="${q.transfer}"]`);
              if (!target) { app.toast("复测记录已变化，请重新安排"); return; }
              start();
              target.closest("details").open = true;
              target.scrollIntoView({block:"center"});
              target.querySelector("button")?.focus({preventScroll:true});
            } else if (q.sid) {
              start();
              host.active = { sid:q.sid, launch };
              await app.startSession(q.sid, null, {skipEntry:true, level:"standard"});
            } else {
              await app.exercises.review(course.course_id, [q], () => {
                if (app.exercises.results.size) {
                  launch.disabled = true;
                  launch.textContent = "已练习";
                }
                app.openHome();
              });
              start();
            }
          } catch (e) { app.toast(e.message, true); }
        });
      }
      if (plan.deferred.length) {
        const more = element(pane, "details");
        element(more, "summary", "本轮暂缓 " + plan.deferred.length + " 节");
        for (const t of plan.deferred) element(more, "p", [t.title, t.minutes && t.minutes+" 分钟", t.reason].filter(Boolean).join(" · "));
      }
    } catch (e) { pane.textContent = e.message; }
    finally { generate.disabled = minutes.disabled = false; }
  }
  host.checked = event => {
    const launch = pane.querySelector(`[data-transfer="${event}"] button`);
    if (launch) { launch.disabled = true; launch.textContent = "已复测"; }
  };
  host.completed = sid => {
    if (host.active?.sid === sid) {
      host.active.launch.textContent = "已听完";
      host.active.launch.disabled = true;
      host.active = null;
    }
  };
}
