import assert from "node:assert/strict";
import { createRequire } from "node:module";

const { chromium } = createRequire(new URL("../../frontend/package.json", import.meta.url))("@playwright/test");
const url = new URL("/office/", process.argv[2]);
const browser = await chromium.launch({ args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader"] });
try {
  const page = await browser.newPage({ reducedMotion: "no-preference" });
  await page.route(url.href, (route) => route.fulfill({
    contentType: "text/html",
    body: '<script>window.process={env:{}}</script><canvas style="height:300px;width:500px"></canvas>',
  }));
  await page.route("**/office/src/scene/view.ts*", async (route) => {
    const response = await route.fetch();
    const body = (await response.text())
      .replaceAll("renderer.setAnimationLoop(", "window.captureLoop(")
      .replaceAll("renderer.render(scene, shot)", "window.observeEmployees(cast)");
    await route.fulfill({ response, body });
  });
  await page.goto(url.href);
  const result = await page.evaluate(async () => {
    const { mountOffice } = await import("/office/src/scene/view.ts");
    const { LeisureDirector } = await import("/office/src/scene/leisure.ts");
    const { saveManner } = await import("/office/src/manner.ts");
    LeisureDirector.prototype.choose = () => {};
    const id = "gear-desk";
    const appearance = { tint: "#5fd6b4", shape: "normal", neck: "none", head: "crown", face: "glasses", hand: "mug", top: "flower" };
    const state = { synchronized: true, autoLeisure: true, employees: [{ id, name: id, appearance, work: "idle" }] };
    const events = [];
    let tick, previous, frame = 0;
    window.captureLoop = (callback) => { tick = callback; };
    window.observeEmployees = (cast) => {
      const actor = cast.find((a) => a.root.userData.employeeId === id);
      if (!actor) return;
      const slot = (name) => actor.root.getObjectByName(`wardrobe-${name}`);
      const moved = (value) => Math.abs(value) > 0.001;
      const kind = moved(slot("head").children[0].rotation.z) ? "crown"
        : moved(slot("face").children[0].position.y) ? "glasses"
        : moved(slot("hand").children[0].position.x) ? "mug"
        : moved(slot("top").rotation.z) ? "personality" : null;
      if (kind && kind !== previous) events.push(kind);
      previous = kind;
    };
    saveManner(id, "tidy");
    const room = mountOffice(document.querySelector("canvas"), () => {}, id, null, state);
    const advance = (until) => {
      if (!tick) throw Error("Missing office frame loop");
      for (; frame <= until * 20; frame++) tick(1000 + frame * 50);
      return events.splice(0);
    };
    const edit = (style) => {
      room.setEmployeeEditing(id, true);
      saveManner(id, style);
      room.setEmployeeEditing(id, false);
    };
    try {
      const first = advance(9);
      edit("off");
      const off = advance(17);
      edit("bouncy");
      const resumed = advance(71);
      room.setRoomState({ ...state, autoLeisure: false });
      const stopped = advance(92);
      const explicit = room.playEmployeeHabit(id, "hand");
      const manual = advance(95);
      return { first, off, resumed, stopped, explicit, manual };
    } finally {
      room.dispose();
    }
  });
  console.log(result);
  assert.deepEqual(result.first, ["personality"]);
  assert.deepEqual(result.off, []);
  assert.deepEqual(result.resumed.slice(0, 6), ["personality", "crown", "personality", "glasses", "personality", "mug"]);
  assert.deepEqual(result.stopped, []);
  assert.equal(result.explicit, "mug");
  assert.deepEqual(result.manual, ["mug"]);
} finally {
  await browser.close();
}
