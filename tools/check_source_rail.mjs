// NODE_PATH=$(npm root -g) node tools/check_source_rail.mjs
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
const { chromium } = createRequire(import.meta.url)("playwright");
const read = path => readFileSync(new URL("../client/" + path, import.meta.url), "utf8");
const browser = await chromium.launch({ channel: process.env.CHROME_CHANNEL || "chrome" });
try {
  const page = await browser.newPage();
  const notes = new Map();
  const units = ["first", "second"].map((sid, i) => ({sid, follow:true, start:i*10, reading:[]}));
  const source = { units, title:"Demo", url:"https://example.org/", format:"audio",
    cues:units.map(({start, sid}) => ({start, end:start+10, text:sid})) };
  const html = read("index.html").match(/<aside id="sourceRail"[^]*?<\/aside>/)[0];
  await page.route("**/*", async route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    if (path === "/") return route.fulfill({contentType:"text/html", body:html});
    if (["/js/watch.js","/js/elements.js"].includes(path))
      return route.fulfill({contentType:"text/javascript", body:read(path.slice(1))});
    if (path !== "/api/v1/courses/demo/watch") return route.abort();
    if (req.method() === "PUT") {
      const note = req.postDataJSON();
      notes.set(note.sid, note);
      return route.fulfill({json:{ok:true}});
    }
    return route.fulfill({json:{sources:[source], notes:[...notes.values()]}});
  });
  await page.goto("http://localhost/");
  await page.evaluate(async () => {
    const { SourceRail } = await import("/js/watch.js");
    const app = {sessions:[{session_id:"second",title:"Next"}], state:"teaching",
      togglePause() { this.state = "paused"; },
      startSession(sid) { window.rail.show(sid); }};
    window.rail = new SourceRail(app);
    await window.rail.load("demo");
    window.rail.show("first");
    document.querySelector("#sourceRail").hidden = false;
  });
  await page.click("#readAlong");
  assert.equal(await page.evaluate(() => window.rail.app.state), "paused");
  await page.click("#readAlong");
  await page.locator(".cue").last().click();
  await page.waitForSelector("#jumpSource");
  assert.equal(await page.evaluate(() => window.rail.unit.sid), "first");
  await page.evaluate(() => { document.querySelector("#note").value = "my reasoning"; });
  await page.click("#jumpSource");
  assert.equal(await page.evaluate(() => window.rail.unit.sid), "second");
  await page.evaluate(() => window.rail.show("first"));
  assert.equal(await page.inputValue("#note"), "my reasoning");
  assert.equal(await page.innerText("#elapsed"), "00:00:10");
  await page.click("#replay");
  assert.equal(await page.innerText("#elapsed"), "00:00:00");
  assert.equal(await page.evaluate(() => window.rail.show("unlinked")), false);
  console.log("Source rail playback, explicit navigation and notes passed");
} finally {
  await browser.close();
}
