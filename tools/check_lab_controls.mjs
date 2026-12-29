// NODE_PATH=$(npm root -g) node tools/check_lab_controls.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
const { chromium } = createRequire(import.meta.url)("playwright");
const read = path => readFileSync(new URL(path, import.meta.url), "utf8");
const template = read("../src/content/interactive_lab.html");
const browser = await chromium.launch({ channel: process.env.CHROME_CHANNEL || "chrome" });
try {
  const page = await browser.newPage();
  await page.route("**/*", route => route.abort());
  const origin = "http://localhost/";
  await page.route(origin, route => route.fulfill({contentType: "text/html", body: "<!doctype html><body></body>"}));
  await page.goto(origin);
  await page.addScriptTag({ type: "module", content: read("../client/js/widgets.js")
    + "\nwindow.mountWidget = createWidgetFrame;" });
  await page.waitForFunction(() => !!window.mountWidget);
  const mount = async (lab, commands) => {
    const html = template.replace("__LAB_CONFIG__", JSON.stringify(lab));
    await page.evaluate(({ html, commands }) => {
      const host = window.mountWidget({ html });
      document.body.replaceChildren(host);
      // Both commands predate iframe startup. Neither may disappear or run out of order.
      for (const change of commands) host.hkPost("set", change);
    }, { html, commands });
    await page.waitForSelector(".widget-frame iframe");
    return page.frameLocator("iframe");
  };
  const box = await mount({kind:"perimeter", perimeter:12, width:3}, [{width:1},{width:2}]);
  await box.getByText("面积 = 2 × 4 = 8 cm²").waitFor();
  await box.locator("#reset").click();
  await box.locator("#width").press("ArrowRight");
  assert.match(await box.locator("#readout").innerText(), /8\.75 cm²/);
  const circuit = await mount({kind:"ohm", voltage:6, resistance:12}, [{voltage:3},{resistance:30}]);
  await circuit.getByText("I = U / R = 3 / 30 = 0.1 A").waitFor();
  await circuit.locator("#reset").click();
  assert.match(await circuit.locator("#readout").innerText(), /0\.5 A/);
  await circuit.locator("#voltage").press("Home");
  assert.match(await circuit.locator("#readout").innerText(), /= 0 A/);
  const map = await mount({kind:"map_scale", distance:3, denominator:100000}, [{distance:5},{denominator:200000}]);
  await map.getByText("实地距离 = 5 × 200000 cm = 10 km").waitFor();
  await map.locator("#reset").click();
  assert.match(await map.locator("#readout").innerText(), /= 3 km/);
  for (const [config, changes, expected, original] of [
    [{kind:"wave", frequency:5, wavelength:7}, [{frequency:2},{wavelength:9}], "18 m/s", "35 m/s"],
    [{kind:"solution", mass:130, percent:7}, [{mass:250},{percent:15}], "37.5 g", "9.1 g"],
    [{kind:"sales", price:12, quantity:8}, [{price:20},{quantity:5}], "100 元", "96 元"],
  ]) {
    const lab = await mount(config, changes);
    await lab.locator("#readout").filter({hasText:"= " + expected}).waitFor();
    await lab.locator("#reset").click();
    assert.ok((await lab.locator("#readout").textContent()).endsWith("= " + original));
  }
  const bits = await mount({kind:"binary", number:13}, [{number:0},{number:255}]);
  await bits.getByText("11111111₂ = 255₁₀").waitFor();
  await bits.locator("#reset").click();
  assert.equal(await bits.locator("#weights").textContent(), "8 + 4 + 1 = 13");
  console.log("Lab input, reset and queued teacher controls passed.");
  await page.addScriptTag({ type: "module", content: read("../client/js/board-selection.js")
    + "\nwindow.installBoardSelection = installBoardSelection;" });
  await page.waitForFunction(() => !!window.installBoardSelection);
  await page.evaluate(() => {
    document.body.style.margin = "0";
    document.body.innerHTML = `<div class="wb-card revealed"><div class="figure">
      <svg width="400" height="200">
        <text x="80" y="100">电<tspan>源</tspan></text>
        <text x="80" y="110" opacity="0">隐藏</text>
        <text x="260" y="100">电阻</text>
      </svg></div></div>`;
    document.querySelector(".wb-card").sourceBoard = {
      board_uid: 1, step_id: 2, type: "illustration", caption: "电路"
    };
    window.installBoardSelection(document.body, selection => { window.hit = selection; },
      message => { throw Error(message); }).start();
  });
  await page.mouse.move(40, 50);
  await page.mouse.down();
  await page.mouse.move(160, 150);
  await page.mouse.up();
  const hit = await page.evaluate(() => window.hit);
  assert.deepEqual(hit.labels, ["电源"]);
  assert.deepEqual(hit.region, [10,25,40,75]);
  console.log("Diagram selection and visible text passed.");
  for (const file of ["lab-quiz.js", "elements.js", "widgets.js"]) {
    await page.route(origin + file, route => route.fulfill({
      contentType: "text/javascript", body: read("../client/js/" + file)
    }));
  }
  // Keep history pending while the student starts typing.
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  await page.route(origin + "api/v1/courses/demo/labs", async route => {
    if (route.request().method() === "GET") {
      await pending;
      return route.fulfill({ json: { items: [] } });
    }
    return route.fulfill({ json: {
      id: 1, kind: "ohm", inverse: false, question: "电流？", labels: ["6 V", "12 Ω", "? A"]
    } });
  });
  await page.evaluate(async () => {
    const { mountLabs } = await import("/lab-quiz.js");
    document.body.innerHTML = "<details><summary>实验</summary><div></div></details>";
    mountLabs(document.querySelector("details"), { course_id: "demo" });
  });
  await page.locator("summary").click();
  await page.getByText("出题").click();
  try {
    const field = page.getByLabel("实验答案");
    await field.fill("0.5");
    assert.equal(await field.inputValue(), "0.5");
  } finally {
    release();
  }
  console.log("Answer entry with pending history passed.");
} finally {
  await browser.close();
}
