export function element(parent, tag, text = "") {
  const el = document.createElement(tag);
  el.textContent = text;
  parent.append(el);
  return el;
}

export function button(parent, text, handler) {
  const b = element(parent, "button", text);
  b.className = "pill btn";
  b.onclick = handler;
  return b;
}
