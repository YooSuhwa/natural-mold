/** Check the visible and walkable entrances on the Office Vite demo's actual scene. */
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
  await page.goto(officeStudioUrl(url));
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
      import(new URL("/office/src/" + path + ".ts", location.href).href);
    const [
      { Box3, Raycaster, Vector3 },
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
    function entranceSightlines() {
      const samples = [];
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
          samples.push({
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
                  greenhouseDoor:
                    room.doors.greenhouse.group.getObjectById(hit.object.id) !==
                    undefined,
                  reception:
                    room.reception.group.getObjectById(hit.object.id) !==
                    undefined,
                }
              : null,
          });
        }
      }

      return samples;
    }
    // Test the closed entrance as seen on first load, then move its two real
    // leaves aside to check the aperture. Furniture and foliage remain present.
    const closedDoor = entranceSightlines();
    room.doors.greenhouse.setOpen(1);
    room.root.updateMatrixWorld(true);
    const visibility = entranceSightlines();
    room.doors.greenhouse.setOpen(0);
    room.root.updateMatrixWorld(true);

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
    const radius = bodyDimensions("chubby").radius;
    const canReach = (target, bodyRadius = radius) =>
      !!findRoute(
        floor.desks[0].approach,
        target,
        bodyRadius,
        floor.boxes,
        floor.limits,
      );
    const modelBounds = (item) => new Box3().setFromObject(item.group, true);
    const eastWall = bounds(
      room.obstacles
        .find((item) => item.group === room.walls[1])
        .footprint()[0],
    ).left;
    const aquariumBack = modelBounds(room.aquarium).max.x;
    // Local +z is the operating face on both devices. Check the rendered back
    // as well as the fixture's axis: a single close corner is not a flush back.
    const wallEquipment = [room.arcade, room.water].map((item) => {
      const forward = item.group
        .localToWorld(new Vector3(0, 0, 1))
        .sub(item.group.getWorldPosition(new Vector3()))
        .normalize();
      const back = modelBounds(item).max.x;
      const depth = Math.max(
        ...item
          .footprint()
          .flat()
          .map((p) => item.group.worldToLocal(p).z),
      );
      const use =
        item === room.water
          ? room.water.point("approach")
          : item.group.localToWorld(new Vector3(0, 0, depth + radius + 0.08));
      return {
        name: item === room.water ? "water" : "arcade",
        backGap: eastWall - back,
        aquariumOffset: back - aquariumBack,
        frontNormal: forward.toArray(),
        usableFrom: use.toArray(),
        reachable: canReach(use),
      };
    });

    const brew = room.coffee.point("approach"),
      handle = room.coffee.point("handle");
    const cup = room.coffee.point("cup"),
      spout = room.coffee.point("spout");
    const hand = brew.clone().setY(handle.y),
      reach = handle.clone().sub(hand);
    ray.far = reach.length() - 0.045;
    ray.set(hand, reach.clone().normalize());
    const handBlocker = ray.intersectObjects(objects, false)[0];
    const [seat, , tableFootprint] = room.lounge.footprint().map(bounds);
    const midpoint = (box) => (box.left + box.right) / 2;
    const rack = modelBounds(room.server);
    const parquet = room.root.getObjectByName("office-parquet");
    ray.far = 10;
    ray.set(rack.getCenter(new Vector3()), new Vector3(0, -1, 0));
    const floorBelowRack = ray.intersectObject(parquet)[0].point.y;
    const rackFootprint = bounds(room.server.footprint()[0]);
    const clearOfFurniture = room.obstacles
      .filter((obstacle) => obstacle !== room.server)
      .flatMap((item) => item.footprint().map(bounds))
      .every(
        (box) =>
          box.right <= rackFootprint.left ||
          box.left >= rackFootprint.right ||
          box.front <= rackFootprint.back ||
          box.back >= rackFootprint.front,
      );
    return {
      visibility,
      closedDoor,
      routes,
      separation,
      largestDiameter: radius * 2,
      wallEquipment,
      coffee: {
        reachable: canReach(brew),
        handReach: reach.length(),
        handAligned: Math.abs(brew.x - handle.x),
        spoutOffset: Math.hypot(cup.x - spout.x, cup.z - spout.z),
        blocker: handBlocker ? handBlocker.object.geometry.type : null,
      },
      lounge: {
        centerOffset: midpoint(tableFootprint) - midpoint(seat),
        gap: tableFootprint.back - seat.front,
        reachable: canReach(room.lounge.point("sofaApproach")),
      },
      server: {
        floorGap: rack.min.y - floorBelowRack,
        clearOfFurniture,
        hasObstacle: room.obstacles.includes(room.server),
      },
    };
  });
  mkdirSync(output, { recursive: true });
  writeFileSync(join(output, "layout.json"), JSON.stringify(results, null, 2));
  assert.ok(
    results.closedDoor.every(
      (v) => v.inFrame && (!v.blocker || v.blocker.greenhouseDoor),
    ),
    "Approach to the closed greenhouse door must be visible past furniture and foliage",
  );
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
  for (const device of results.wallEquipment) {
    assert.ok(
      device.backGap >= 0 &&
        device.backGap < 0.12 &&
        Math.abs(device.aquariumOffset) < 0.035,
      device.name + " must align with the aquarium against the east wall",
    );
    assert.ok(
      device.frontNormal[0] < -0.9999 && device.reachable,
      device.name +
        " needs a parallel back and controls accessible from the room",
    );
  }
  assert.ok(
    results.coffee.reachable &&
      !results.coffee.blocker &&
      results.coffee.handAligned < 0.02 &&
      results.coffee.handReach < 1.25 &&
      results.coffee.spoutOffset < 0.01,
    "The barista must reach the cup handle beneath the spout without passing through foliage",
  );
  assert.ok(
    Math.abs(results.lounge.centerOffset) < 0.02 &&
      results.lounge.gap >= 0.45 &&
      results.lounge.gap <= 1.0 &&
      results.lounge.reachable,
    "The coffee table must be centered and leave sofa access",
  );
  assert.ok(
    Math.abs(results.server.floorGap) < 0.005 &&
      results.server.clearOfFurniture &&
      results.server.hasObstacle,
    "The rack must rest on the finished floor and occupy its own footprint",
  );
  console.log(
    "Passed greenhouse, meeting aisle, wall equipment, coffee, lounge, and server placement",
  );
} finally {
  await browser.close();
}
