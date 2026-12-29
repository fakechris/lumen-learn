function parse(text) {
  const rows = new Map();
  text.split("\n").forEach((line, i) => {
    if (!line.trim()) return;
    const sep = line.search(/[|｜]/);
    const paper = line.slice(0, sep).trim(), question = line.slice(sep + 1).trim();
    if (sep < 1 || !paper || !question || question.length > 500) {
      throw new Error(`第 ${i + 1} 行请填写「试卷名 | 题干」，题干最多 500 字。`);
    }
    rows.set(JSON.stringify([paper, question]), { paper, question, sid: "" });
  });
  if (!rows.size || rows.size > 60) throw new Error("请输入 1 到 60 道题。");
  return [...rows.values()];
}

function add(parent, tag, text) {
  const el = document.createElement(tag);
  el.textContent = text;
  parent.append(el);
  return el;
}

export function showPapers(host, app, course) {
  if (host.course === course) return;
  host.course = course;
  host.open = false;
  const input = host.querySelector("textarea"), output = host.querySelector("[data-results]");
  const status = host.querySelector("[role=status]"), model = host.querySelector("[data-model]");
  const manual = host.querySelector("[data-manual]");
  const sessions = new Map(app.sessions.map(s => [s.session_id, s.title]));
  const sprint = document.getElementById("sprint");
  const reset = () => {
    sprint.frequencies = {};
    sprint.notify();
    host.stamp = Symbol();
    output.replaceChildren();
    status.textContent = "";
    model.disabled = manual.disabled = false;
  };
  input.value = "";
  input.oninput = reset;
  reset();

  function render(rows, mode) {
    output.replaceChildren();
    const groups = new Map();
    for (const row of rows) {
      if (!groups.has(row.sid)) groups.set(row.sid, []);
      groups.get(row.sid).push(row);
    }
    sprint.frequencies = Object.fromEntries([...groups].filter(([id]) => id).map(([id, group]) => [id, group.length]));
    sprint.notify();
    status.textContent = `${mode} · ${new Set(rows.map(r => r.paper)).size} 份试卷 · 去重后 ${rows.length} 题 · 可逐题修改归类`;
    for (const [sid, group] of [...groups].sort((a, b) => b[1].length - a[1].length)) {
      const section = add(output, "section", "");
      add(section, "strong", `${sessions.get(sid) || "未归类"} · ${group.length} 题 / ${new Set(group.map(r => r.paper)).size} 卷`);
      if (sid) {
        const study = add(section, "button", "学习本节");
        study.className = "pill btn";
        study.onclick = () => {
          document.getElementById("courseHome").classList.remove("open");
          app.startSession(sid);
        };
      }
      for (const row of group) {
        const label = add(section, "label", `${row.paper} · ${row.question}`);
        const select = add(label, "select", "");
        select.add(new Option("未归类", ""));
        for (const [id, title] of sessions) select.add(new Option(title, id));
        select.value = row.sid;
        select.onchange = () => { row.sid = select.value; render(rows, "人工调整"); };
      }
    }
  }

  const upload = host.querySelector("input[type=file]");
  upload.value = "";
  upload.onchange = async () => {
    const file = upload.files[0];
    if (!file) return;
    upload.value = "";
    const stamp = host.stamp = Symbol();
    status.textContent = "正在提取题目…";
    try {
      const form = new FormData();
      form.append("file", file);
      const res = await fetch("/api/v1/papers/import", { method: "POST", body: form });
      const data = await res.json();
      if (host.stamp !== stamp) return;
      if (!res.ok) throw new Error(data.detail);
      const name = file.name.replace(/\.pdf$/i, "").replace(/[|｜\r\n]/g, " ");
      input.value = [input.value.trim(), ...data.questions.map(q => name + " | " + q)].filter(Boolean).join("\n");
      reset();
      status.textContent = "已追加 " + data.questions.length + " 道题，请核对断行、题号与公式后再归类。";
    } catch (e) { if (host.stamp === stamp) status.textContent = e.message; }
  };

  async function analyze(useModel) {
    const stamp = host.stamp;
    try {
      const rows = parse(input.value);
      if (!useModel) return render(rows, "手动归类");
      model.disabled = manual.disabled = true;
      status.textContent = "正在匹配小节…";
      const res = await fetch(`/api/v1/courses/${course.course_id}/papers/analyze`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ questions: rows.map(r => r.question) }),
      });
      const data = await res.json();
      if (host.stamp !== stamp) return;
      if (!res.ok) throw new Error(data.detail || "匹配失败，请手动归类。");
      rows.forEach((r, i) => { r.sid = data.sessions[i] || ""; });
      render(rows, "模型建议");
    } catch (e) {
      if (host.stamp === stamp) status.textContent = e.message;
    } finally {
      if (host.stamp === stamp) model.disabled = manual.disabled = false;
    }
  }
  model.onclick = () => analyze(true);
  manual.onclick = () => analyze(false);
}
