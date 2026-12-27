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
  const bits = await mount({kind:"binary", number:13}, [{number:0},{number:255}]);
  await bits.getByText("11111111₂ = 255₁₀").waitFor();
  await bits.locator("#reset").click();
  assert.equal(await bits.locator("#weights").textContent(), "8 + 4 + 1 = 13");
  console.log("Lab input, reset and queued teacher controls passed.");
} finally {
  await browser.close();
}
