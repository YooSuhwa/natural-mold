/** Check the visible and walkable entrances on the Office Vite demo's actual scene. */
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
    "Usage: node scripts/rooms_verify/office_layout.mjs <office-dev-url> <output>",
  );

const browser = await chromium.launch(
  process.env.HEADED ? { headless: false, channel: "chrome" } : {},
);
try {
  const page = await browser.newPage({
    viewport: { width: 1440, height: 900 },
  });

  // Keep the first rendered frame's module versions when other checks rebuild Vite.
  await page.routeWebSocket(
    (socket) => socket.pathname.startsWith("/office/"),
    () => {},
  );

  // Observe the real app's room after construction, including all employees and cutaway walls.
  await page.route("**/src/scene/room.ts*", async (route) => {
    const source = new URL(route.request().url());
    if (source.searchParams.has("layout-source")) return route.continue();
    source.searchParams.set("layout-source", "1");
    const module = JSON.stringify(source.href);
    await route.fulfill({
      contentType: "text/javascript",
      body: `export * from ${module};
        import { createRoom as build } from ${module};
        export function createRoom(...args) {
          const room = build(...args);
          room.root.addEventListener("added", function capture() {
            const scene = room.root.parent;
            const afterRender = scene.onAfterRender;
            scene.onAfterRender = function(renderer, rendered, camera, ...rest) {
              afterRender.call(this, renderer, rendered, camera, ...rest);
              window.officeLayoutCheck = { room, camera };
            };
            room.root.removeEventListener("added", capture);
          });
          return room;
        }`,
    });
  });
  await page.goto(url);
  await page.waitForFunction(
    () =>
      window.officeLayoutCheck?.camera &&
      Math.abs(window.officeLayoutCheck.camera.aspect - 1) > 0.01,
  );
  const results = await page.evaluate(async () => {
    const { room, camera } = window.officeLayoutCheck;
    const three = performance
      .getEntriesByType("resource")
      .find((entry) => new URL(entry.name).pathname.endsWith("/three.js"));
    if (!three)
      throw Error("Could not locate the Office renderer's Three.js module");
    const load = (path) =>
      import(new URL("src/" + path + ".ts", location.href).href);
    const [
      { Raycaster, Vector3 },
      { bodyDimensions },
      { officeFloor },
      { bounds, clearPath, findRoute },
    ] = await Promise.all([
      import(three.name),
      load("characters/moldy/shape"),
      load("scene/office-floor"),
      load("scene/navigation"),
    ]);
    const entrance = room.glasshouse.point("entrance");
    const interior = room.glasshouse.point("approach");
    const forward = entrance.clone().sub(interior).setY(0).normalize();
    const sideways = new Vector3(-forward.z, 0, forward.x);
    const objects = [];
    room.root.traverseVisible((obj) => {
      if (obj.isMesh) objects.push(obj);
    });
    const ray = new Raycaster();
    const visibility = [];
    for (const offset of [-0.45, 0, 0.45]) {
      for (const height of [0.25, 0.95, 1.65]) {
        const target = entrance.clone().addScaledVector(sideways, offset);
        target.y += height;
        const projected = target.clone().project(camera);
        const direction = target.clone().sub(camera.position);
        ray.far = direction.length() - 0.03;
        ray.set(camera.position, direction.normalize());
        const hit = ray
          .intersectObjects(objects, false)
          .find(({ object, face }) => {
            const paint = Array.isArray(object.material)
              ? object.material[face.materialIndex]
              : object.material;
            return (
              paint.visible &&
              paint.colorWrite &&
              (!paint.transparent || paint.opacity >= 0.95)
            );
          });
        visibility.push({
          offset,
          height,
          inFrame:
            Math.abs(projected.x) < 1 &&
            Math.abs(projected.y) < 1 &&
            Math.abs(projected.z) < 1,
          blocker: hit
            ? {
                point: hit.point.toArray(),
                mesh: hit.object.name || hit.object.geometry.type,
                reception:
                  room.reception.group.getObjectById(hit.object.id) !==
                  undefined,
              }
            : null,
        });
      }
    }

    const floor = officeFloor(room);
    const routes = [];
    for (const shape of ["mini", "chubby"]) {
      const { radius } = bodyDimensions(shape);
      for (const desk of floor.desks) {
        const path = findRoute(
          desk.approach,
          entrance,
          radius,
          floor.boxes,
          floor.limits,
        );
        const through = clearPath(entrance, interior, radius, floor.boxes);
        routes.push({
          shape,
          desk: desk.id,
          reachesDoor: !!path,
          through,
          segments: path?.length ?? 0,
        });
      }
    }

    const table = bounds(room.pingPong.footprint().flat());
    const separation = Math.min(
      ...room.meeting.footprint().map((corners) => {
        const box = bounds(corners);
        const dx = Math.max(box.left - table.right, table.left - box.right, 0);
        const dz = Math.max(box.back - table.front, table.back - box.front, 0);
        return Math.hypot(dx, dz);
      }),
    );
    // Local +z is the control panel. The back edge is the pair of local -z corners.
    const cabinet = room.arcade;
    const corners = cabinet.footprint().flat();
    const back = corners
      .slice()
      .sort(
        (a, b) =>
          cabinet.group.worldToLocal(a.clone()).z -
          cabinet.group.worldToLocal(b.clone()).z,
      )
      .slice(0, 2);
    const eastWall = bounds(
      room.obstacles
        .find((item) => item.group === room.walls[1])
        .footprint()[0],
    ).left;
    const cabinetGap = eastWall - Math.max(...back.map((p) => p.x));
    const origin = cabinet.group.getWorldPosition(new Vector3());
    const facing = cabinet.group
      .localToWorld(new Vector3(0, 0, 1))
      .sub(origin)
      .normalize();
    const depth = Math.max(
      ...corners.map((p) => cabinet.group.worldToLocal(p.clone()).z),
    );
    const radius = bodyDimensions("chubby").radius;
    // Navigation uses axis-aligned bounds; find the nearest usable center along the panel normal.
    // A play spot must still be within one body diameter of the actual panel.
    let play = null;
    for (let extra = 0; extra <= radius; extra += 0.05) {
      const candidate = cabinet.group.localToWorld(
        new Vector3(0, 0, depth + radius + extra),
      );
      if (clearPath(candidate, candidate, radius, floor.boxes)) {
        play = candidate;
        break;
      }
    }
    const playRoute =
      play &&
      findRoute(
        floor.desks[0].approach,
        play,
        radius,
        floor.boxes,
        floor.limits,
      );
    return {
      visibility,
      routes,
      separation,
      largestDiameter: radius * 2,
      arcade: {
        play: play?.toArray(),
        backGap: cabinetGap,
        facesInward: facing.x < 0,
        reachable: !!playRoute,
      },
    };
  });
  mkdirSync(output, { recursive: true });
  writeFileSync(join(output, "layout.json"), JSON.stringify(results, null, 2));
  assert.ok(
    results.visibility.every((v) => v.inFrame && !v.blocker),
    "Default camera must see the greenhouse opening at all nine samples",
  );
  assert.ok(
    results.routes.every((p) => p.reachesDoor && p.through),
    "Each desk needs a body-clear route across the greenhouse threshold",
  );
  assert.ok(
    results.separation >= results.largestDiameter,
    "A large Moldy must fit between the meeting furniture and ping-pong table",
  );
  assert.ok(
    results.arcade.backGap >= -0.03 &&
      results.arcade.backGap <= results.largestDiameter / 2,
    "The rear of the arcade must clear and sit alongside the east wall",
  );
  assert.ok(
    results.arcade.facesInward && results.arcade.reachable,
    "The arcade controls must face a reachable play position inside the room",
  );
  console.log(
    "Passed greenhouse visibility and access, meeting aisle, and arcade placement",
  );
} finally {
  await browser.close();
}
