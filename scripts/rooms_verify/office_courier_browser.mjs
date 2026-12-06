/** Exercise the physical handoff on a mounted Vite scene with deterministic animation steps.
 * Reader authorization, new/replay filtering and identity revocation use the real-room browser journey.
 */
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";

const { chromium } = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
)("@playwright/test");
const [url, dir] = process.argv.slice(2);
if (!url || !dir)
  throw Error("Usage: office_courier_browser.mjs <office-dev-url> <output>");
mkdirSync(dir, { recursive: true });
const browser = await chromium.launch(
  process.env.HEADED ? { channel: "chrome", headless: false } : {},
);
try {
  const page = await browser.newPage({
    viewport: { width: 1280, height: 800 },
    locale: "ko-KR",
  });
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.routeWebSocket(
    (socket) => socket.pathname.startsWith("/office/"),
    () => {},
  );
  await page.route("**/src/scene/room.ts*", async (route) => {
    const source = new URL(route.request().url());
    if (source.searchParams.has("courier-original")) return route.continue();
    source.searchParams.set("courier-original", "1");
    const url = JSON.stringify(source.href);
    await route.fulfill({
      contentType: "text/javascript",
      body: `export * from ${url};
      import {createRoom as build} from ${url};
      export function createRoom(...args){
        const room = build(...args);
        const advance = room.reception.tick;
        room.reception.tick = () => {};
        window.courierTest = {room, advance};
        return room;
      }`,
    });
  });
  await page.goto(url);
  await page.getByRole("button", { name: "접수대", exact: true }).click();
  await page.waitForFunction(() => !!window.courierTest);
  const report = await page.evaluate(() => {
    const { room, advance } = window.courierTest;
    const counter = room.reception;
    const desk = room.workstations[1].point("delivery");
    const wing = room.root.getObjectByName("dispatch-wing");
    const beak = room.root.getObjectByName("courier-beak");
    const envelope = room.root.getObjectByName("dispatch-envelope");
    const paperPosition = envelope.position.clone();
    const paperRotation = envelope.quaternion.clone();
    function check(name, condition) {
      if (!condition) throw Error(name);
    }
    function restored() {
      return (
        envelope.parent === counter.group &&
        envelope.position.distanceTo(paperPosition) < 1e-8 &&
        envelope.quaternion.angleTo(paperRotation) < 1e-6 &&
        !counter.courierState().mailAtBeak
      );
    }
    const vector = () => envelope.position.clone();
    function contact() {
      const corner = envelope.localToWorld(vector().set(-0.17, 0.135, 0.019));
      return corner.distanceTo(beak.getWorldPosition(vector()));
    }
    const poses = [];
    function trace(label) {
      poses.push({ label, ...counter.courierState(), contact: contact() });
    }
    counter.retainDeliveries(new Set(["a", "b", "c"]));
    advance(12, 12);
    check(
      "A baseline should not dispatch",
      counter.courierState().started === 0 && restored(),
    );
    counter.dispatch("a", desk);
    counter.dispatch("a", desk);
    advance(0.6, 0.6);
    check("Envelope moved before grasp", restored());
    advance(0.65, 0.05);
    check(
      "Actual envelope is not attached to beak",
      envelope.parent === beak && contact() < 1e-6,
    );
    trace("grasp");
    advance(1.35, 0.7);
    const start = wing.getWorldPosition(vector());
    const end = wing.localToWorld(vector().set(0, 0, -1));
    const direction = end.sub(start).setY(0).normalize();
    const alignment = desk
      .clone()
      .sub(start)
      .setY(0)
      .normalize()
      .dot(direction);
    check("Open wing does not point to assigned desk", alignment > 0.86);
    check("Envelope lost contact when aiming", contact() < 1e-6);
    trace("point");
    for (const key of ["b", "c", "c"]) counter.dispatch(key, desk);
    check(
      "Duplicate pending cue",
      counter.courierState().pending.join(",") === "b,c",
    );
    window.finishCourierTest = () => {
      counter.retainDeliveries(new Set(["c"]));
      check(
        "Access loss left active pose or stale queue",
        restored() &&
          !counter.courierState().active &&
          counter.courierState().pending.join(",") === "c",
      );
      trace("revoke");
      advance(0.02, 0.02);
      check("Surviving cue not started", counter.courierState().active === "c");
      advance(2.1, 2.08);
      check(
        "Envelope lost contact in flight",
        counter.courierState().phase === "flying" && contact() < 1e-6,
      );
      trace("flight");
      advance(3.91, 1.81);
      const deposited = room.root.getObjectByName("delivered-work-envelope");
      check("Confirmed envelope did not land on the assigned desk", deposited &&
        deposited.getWorldPosition(vector()).distanceTo(desk) < 1e-7 &&
        deposited.userData.officeAssignmentId === "c" && counter.courierState().drops === 1);
      trace("drop");
      advance(5, 1.09);
      check("Courier did not return from the desk", counter.courierState().phase === "returning");
      advance(6.2, 1.2);
      check(
        "Envelope did not finish at counter",
        restored() && counter.courierState().phase === "idle",
      );
      check(
        "Incorrect number of reactions",
        counter.courierState().started === 2,
      );
      counter.dispatch("c", desk);
      check("An already deposited envelope was delivered again", counter.courierState().started === 2);
      counter.retainDeliveries(new Set());
      check("Revoked envelope remained on the desk", !deposited.parent);
      trace("idle");
      return poses;
    };
    return { alignment };
  });
  await page.evaluate(
    () =>
      new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))),
  );
  await page.screenshot({ path: join(dir, "courier-point.png") });
  report.poses = await page.evaluate(() => window.finishCourierTest());
  assert.deepEqual(errors, []);
  writeFileSync(
    join(dir, "courier-contacts.json"),
    JSON.stringify(report, null, 2),
  );
  console.log(
    "Passed courier pickup, flight, desk deposit, duplicate, revocation and return checks",
    report.alignment,
  );
} finally {
  await browser.close();
}
