import { officeStudioUrl } from "./office_studio_url.mjs";
import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";
const { chromium } = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
)("@playwright/test");
const [url, output] = process.argv.slice(2);
if (!url || !output)
  throw Error(
    "Usage: node scripts/rooms_verify/office_water.mjs <office-dev-url> <output>",
  );
const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  await page.routeWebSocket(
    (socket) => socket.pathname.startsWith("/office/"),
    () => {},
  );
  await page.goto(officeStudioUrl(url));
  const reports = await page.evaluate(async () => {
    const load = (path) =>
      import(new URL("/office/src/" + path + ".ts", location.href).href);
    const [
      { ModelKit },
      { createRoom },
      { officeFloor },
      { OfficeTraffic },
      { WaterBreak },
      { waterProps },
      { createEmployee },
      { bodyDimensions },
    ] = await Promise.all(
      [
        "scene/model",
        "scene/room",
        "scene/office-floor",
        "scene/traffic",
        "scene/water-break",
        "scene/water-props",
        "characters/moldy",
        "characters/moldy",
      ].map(load),
    );
    const { radiusAt } = await import(
      new URL("/office/src/characters/moldy.ts", location.href).href
    );
    const mouthY = 0.485;
    function bodyMesh(actor) {
      let body;
      actor.root.traverse((mesh) => {
        if (mesh.geometry?.type === "LatheGeometry" && mesh.material?.map)
          body = mesh;
      });
      return body;
    }
    function distanceFromMouthToRim(body, cup) {
      const mouth = body.localToWorld(
        body.position.clone().set(0, mouthY, radiusAt(mouthY)),
      );
      const vessel = cup.children.find((mesh) => mesh.material.vertexColors);
      const vertices = vessel.geometry.attributes.position;
      vessel.geometry.computeBoundingBox();
      const lipHeight = vessel.geometry.boundingBox.max.y;
      const point = mouth.clone();
      let closest = Infinity;
      for (let i = 0; i < vertices.count; i++) {
        if (vertices.getY(i) < lipHeight - 0.008) continue;
        point.fromBufferAttribute(vertices, i);
        closest = Math.min(closest, mouth.distanceTo(vessel.localToWorld(point)));
      }
      return closest;
    }
    const records = [];
    for (const shape of ["mini", "chubby"])
      for (const phase of ["approaching", "filling", "drinking"]) {
        const kit = new ModelKit(),
          room = createRoom(kit, "디스패처"),
          floor = officeFloor(room);
        const { radius, widthScale, heightScale } = bodyDimensions(shape);
        const traffic = new OfficeTraffic(floor, [
          { id: "a", radius },
          { id: "b", radius },
        ]);
        const cast = traffic.members.map((m) =>
          createEmployee(kit, room.root, m.id),
        );
        const bodies = cast.map(bodyMesh);
        const looks = cast.map((actor, i) => {
          const look = {
            tint: i ? "#81b4bf" : "#9cc895",
            shape,
            top: "sprout",
            head: "none",
            face: "none",
            neck: "none",
            hand: i ? "pencil" : "book",
          };
          actor.setAppearance(look);
          return look;
        });
        function checkHand(index, occupied) {
          const slot = cast[index].root.getObjectByName("wardrobe-hand");
          if (slot?.userData.item !== looks[index].hand || slot.visible === occupied)
            throw Error("The visible hand decoration does not match the employee's current outfit and cup");
          let meshes = 0;
          slot.traverse((part) => { if (part.isMesh) meshes++; });
          if (!meshes) throw Error("The selected hand decoration has no geometry");
        }
        const action = new WaterBreak(traffic),
          props = waterProps(room, cast);
        let maxButtonError = 0,
          maxNozzleError = 0,
          maxGripError = 0,
          gripSamples = 0,
          minWaitGap = Infinity,
          maxMouthGap = 0,
          sipSamples = 0,
          previousYaw = 0,
          interruptedSipTick = null,
          settledAfter = null,
          samples = 0,
          changedWhileHolding = false,
          secondPoured = false;
        try {
          if (action.request(0))
            throw Error("Leisure began with unknown assignments");
          action.updateWork(0, "idle");
          action.updateWork(1, "idle");
          action.request(0);
          action.request(1);
          let interrupted = false;
          for (let tick = 0; tick < 2000; tick++) {
            traffic.tick(0.04);
            action.tick(0.04);
            cast.forEach((actor, i) => {
              const m = traffic.members[i];
              actor.root.scale.set(widthScale, heightScale, widthScale);
              actor.root.position.copy(m.position);
              actor.root.rotation.y = m.heading;
              actor.update(tick * 0.04);
            });
            props.draw(action);
            const cup = room.root.getObjectByName("dispenser-cup"),
              stream = room.root.getObjectByName("dispenser-stream");
            if (
              room.root.children.filter((c) => c.name === "dispenser-cup")
                .length !== 1
            )
              throw Error("Duplicate cup");
            const hands = [];
            if (cup.visible && action.owner !== null)
              cast[action.owner].root.traverse((m) => {
                if (m.userData.character === traffic.members[action.owner].id)
                  hands.push(m);
              });
            const tip = (mesh) => {
              const points = mesh.geometry.attributes.position;
              return mesh.localToWorld(
                mesh.position
                  .clone()
                  .fromBufferAttribute(points, points.count - 1),
              );
            };
            if (hands.length === 2 && action.phase !== "approaching") {
              const gap = tip(hands[1]).distanceTo(
                cup.localToWorld(cup.position.clone().set(-0.09, 0.11, -0.035)),
              );
              if (action.phase === "drinking" || action.elapsed >= 2.36) {
                gripSamples++;
                maxGripError = Math.max(maxGripError, gap);
              } else if (action.elapsed < 1.82)
                minWaitGap = Math.min(minWaitGap, gap);
            }
            if (stream.visible) {
              samples++;
              if (hands.length !== 2)
                throw Error("Missing animated hand geometry");
              maxButtonError = Math.max(
                maxButtonError,
                tip(hands[0]).distanceTo(room.water.point("button")),
              );
              const nozzle = room.water.point("nozzle");
              maxNozzleError = Math.max(
                maxNozzleError,
                Math.hypot(
                  cup.position.x - nozzle.x,
                  cup.position.z - nozzle.z,
                ),
                Math.abs(stream.position.y + stream.scale.y / 2 - nozzle.y),
              );
              if (action.owner === 1) secondPoured = true;
            }
            if (!changedWhileHolding && action.owner === 0 && stream.visible) {
              checkHand(0, true);
              looks[0] = { ...looks[0], hand: "wrench" };
              cast[0].setAppearance(looks[0]);
              changedWhileHolding = true;
            }
            for (let i = 0; i < cast.length; i++)
              checkHand(i, cup.visible && action.owner === i);
            if (action.phase === "drinking" && action.elapsed >= 1) {
              sipSamples++;
              maxMouthGap = Math.max(
                maxMouthGap,
                distanceFromMouthToRim(bodies[action.owner], cup),
              );
            }
            if (interruptedSipTick !== null && settledAfter === null) {
              const yaw = bodies[0].parent.rotation.y;
              if (
                yaw > previousYaw ||
                previousYaw - yaw > 5 * 0.04 + 0.00001 ||
                cast[0].root.rotation.y !== traffic.members[0].heading
              )
                throw Error("Sip interruption changed walking heading or snapped the body");
              previousYaw = yaw;
              if (yaw === 0) settledAfter = (tick - interruptedSipTick) * 0.04;
            }
            if (
              !interrupted &&
              action.owner === 0 &&
              action.phase === phase &&
              (phase === "approaching" ? tick > 20 : action.elapsed > 1)
            ) {
              if (phase === "drinking") {
                interruptedSipTick = tick;
                previousYaw = bodies[0].parent.rotation.y;
                if (previousYaw < 1) throw Error("Employee did not turn to sip");
              }
              action.updateWork(0, "busy");
              props.draw(action);
              checkHand(0, false);
              interrupted = true;
              if (
                cup.visible ||
                stream.visible ||
                action.owner !== 1 ||
                traffic.members[0].target !== floor.desks[0]
              )
                throw Error("Assignment did not reclaim water break");
            }
            if (
              interrupted &&
              secondPoured &&
              action.owner === null &&
              traffic.members.every(
                (m, i) => m.occupied === floor.desks[i] && m.phase === "using",
              )
            )
              break;
          }
          if (
            !interrupted ||
            !secondPoured ||
            action.owner !== null ||
            !traffic.members.every((m, i) => m.occupied === floor.desks[i])
          )
            throw Error("Next employee or desk return failed");
          if (phase === "drinking" && (settledAfter === null || settledAfter > 0.52))
            throw Error("Employee did not finish turning back after interruption");
          if (changedWhileHolding !== (phase !== "approaching"))
            throw Error("The outfit-change scenario did not run at the intended phase");
          records.push({
            shape,
            phase,
            samples,
            maxButtonError,
            maxNozzleError,
            maxGripError,
            gripSamples,
            minWaitGap,
            maxMouthGap,
            sipSamples,
            settledAfter,
            changedWhileHolding,
            secondPoured,
          });
        } finally {
          props.dispose();
          cast.forEach((c) => c.dispose());
          room.dispose();
          kit.dispose();
        }
      }
    return records;
  });
  for (const r of reports)
    assert.ok(
      r.samples > 0 &&
        r.sipSamples > 0 &&
        r.gripSamples > 0 &&
        Number.isFinite(r.minWaitGap) &&
        r.minWaitGap > 0.2 &&
        r.maxMouthGap < 0.02 &&
        Math.max(r.maxButtonError, r.maxGripError, r.maxNozzleError) < 0.00001,
      JSON.stringify(r),
    );
  mkdirSync(output, { recursive: true });
  writeFileSync(
    join(output, "water-contacts.json"),
    JSON.stringify(reports, null, 2),
  );
  console.log(
    "Passed",
    reports.length,
    "interruption and physical contact checks",
  );
} finally {
  await browser.close();
}
