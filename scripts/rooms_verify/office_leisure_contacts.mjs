import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { join } from "node:path";

const { chromium, request } = createRequire(
  new URL("../../frontend/package.json", import.meta.url),
)("@playwright/test");
const [sceneUrl, fixtureDir, output] = process.argv.slice(2);
if (!sceneUrl || !fixtureDir || !output)
  throw Error(
    "Usage: office_leisure_contacts.mjs <office-dev-url> <fixture-directory> <output-directory>",
  );
const fixture = JSON.parse(
  readFileSync(join(fixtureDir, "ready.json"), "utf8"),
);
const api = await request.newContext({
  baseURL: fixture.app_url,
  storageState: join(fixtureDir, "manager.state.json"),
});
const saved = [];
try {
  for (const id of fixture.agent_ids.slice(0, 2)) {
    const response = await api.get(
      "/api/rooms/" + fixture.room_id + "/agents/" + id + "/appearance",
    );
    assert.equal(
      response.status(),
      200,
      "Could not read the saved agent appearance",
    );
    const record = await response.json();
    assert.equal(record.agent_id, id);
    assert.ok(record.version > 0 && record.appearance.hand !== "none");
    saved.push({ id, appearance: record.appearance, version: record.version });
  }
} finally {
  await api.dispose();
}
assert.deepEqual(saved.map((record) => record.appearance.shape).sort(), [
  "chubby",
  "mini",
]);
assert.notEqual(saved[0].appearance.hand, saved[1].appearance.hand);

async function inspectScene({ saved, key, actorSlot, interrupt }) {
  const load = (name) =>
    import(new URL("/office/src/" + name + ".ts", location.href).href);
  const [
    { ModelKit },
    { createRoom },
    { officeFloor },
    { OfficeTraffic },
    { WaterBreak },
    { waterProps },
    { createEmployee },
    { bodyDimensions },
    { LeisureDirector },
    { soloLeisureArt },
    { pairLeisureArt },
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
      "scene/leisure",
      "scene/leisure-solo",
      "scene/leisure-pair",
    ].map(load),
  );
  const { radiusAt } = await import(
    new URL("/office/src/characters/moldy.ts", location.href).href
  );
  const kit = new ModelKit(),
    room = createRoom(kit, "디스패처"),
    floor = officeFloor(room);
  const records = new Map([
    [0, saved[0]],
    [2, saved[1]],
  ]);
  const ids = floor.desks.map(
    (_, i) => records.get(i)?.id ?? "studio-contact-" + i,
  );
  const otherShapes = [
    "normal",
    "normal",
    "normal",
    "chubby",
    "tall",
    "normal",
  ];
  const sizes = ids.map((_, i) =>
    bodyDimensions(records.get(i)?.appearance.shape ?? otherShapes[i]),
  );
  const cast = ids.map((id, i) =>
    createEmployee(kit, room.root, id, records.get(i)?.appearance),
  );
  const traffic = new OfficeTraffic(
    floor,
    ids.map((id, i) => ({ id, radius: sizes[i].radius })),
  );
  const water = new WaterBreak(traffic),
    waterArt = waterProps(room, cast);
  const leisure = new LeisureDirector(traffic, water);
  const solo = soloLeisureArt(room, cast),
    pair = pairLeisureArt(room, cast);
  const other = actorSlot === 0 ? 2 : 0;
  const contacts = {},
    seen = new Set();
  const vector = room.root.position.clone();
  function object(name) {
    const node = room.root.getObjectByName(name);
    if (!node) throw Error("Missing actual scene object " + name);
    return node;
  }
  function visible(node) {
    for (; node; node = node.parent) if (!node.visible) return false;
    return true;
  }
  function position(node) {
    return node.getWorldPosition(vector.clone());
  }
  function measure(name, distance, tolerance) {
    if (!Number.isFinite(distance))
      throw Error(name + ": nonfinite scene coordinate");
    const range = (contacts[name] ??= { samples: 0, maxError: 0, tolerance });
    range.samples++;
    range.maxError = Math.max(range.maxError, distance);
  }
  const handMeshes = cast.map((actor, i) => {
    const hands = [];
    actor.root.traverse((node) => {
      if (node.userData.character === ids[i]) hands.push(node);
    });
    if (hands.length !== 2) throw Error("Missing visible hand meshes at " + i);
    return hands;
  });
  function tip(i, side) {
    const hand = handMeshes[i][side],
      vertices = hand.geometry.attributes.position;
    return hand.localToWorld(
      vector.clone().fromBufferAttribute(vertices, vertices.count - 1),
    );
  }
  function handDecoration(i, hidden) {
    const slot = cast[i].root.getObjectByName("wardrobe-hand");
    if (
      !slot ||
      slot.userData.item !== records.get(i).appearance.hand ||
      visible(slot) === hidden
    )
      throw Error(
        "Saved hand decoration has the wrong item or visibility at " + i,
      );
  }
  function draw(tick) {
    const dt = 0.04;
    traffic.tick(dt);
    leisure.tick(dt, "noon");
    for (const [i, actor] of cast.entries()) {
      const m = traffic.members[i],
        size = sizes[i];
      actor.root.scale.set(size.widthScale, size.heightScale, size.widthScale);
      actor.root.position.copy(m.position);
      actor.root.rotation.y = m.heading;
      actor.update(tick * dt);
    }
    const runs = leisure.views();
    solo.release(runs);
    pair.release(runs);
    waterArt.draw(water);
    room.aquarium.swim(tick * dt);
    solo.draw(runs);
    pair.draw(runs);
    room.root.updateMatrixWorld(true);
    return runs;
  }
  function inWorld(node, x, y, z) {
    return node.localToWorld(vector.clone().set(x, y, z));
  }
  function trackTip(label, index, side, target) {
    measure(label, tip(index, side).distanceTo(target), 0.00001);
  }
  function streamEnds(name, upstream, downstream, label = name) {
    const stream = object(name);
    if (!visible(stream)) return;
    const a = inWorld(stream, 0, 0.5, 0),
      b = inWorld(stream, 0, -0.5, 0);
    const direct = Math.max(a.distanceTo(upstream), b.distanceTo(downstream));
    const reversed = Math.max(b.distanceTo(upstream), a.distanceTo(downstream));
    measure(label, Math.min(direct, reversed), 0.012);
  }
  const fish = object("aquarium-fish-a"),
    fishRest = fish.position.clone();
  const initial = [];
  room.root.traverse((node) => {
    if (
      node.userData.readingKind ||
      [
        "coffee-cup",
        "leisure-can",
        "pingpong-ball",
        "pingpong-paddle-0",
        "sofa-pillow-left",
        "massage-back-hinge",
        "massage-foot-hinge",
      ].includes(node.name)
    ) {
      initial.push({
        node,
        parent: node.parent,
        position: node.position.clone(),
        rotation: node.quaternion.clone(),
        scale: node.scale.clone(),
      });
    }
  });
  let maxFishTravel = 0,
    turnMin = Infinity,
    turnMax = -Infinity;
  function bodyGroup(i) {
    return handMeshes[i][0].parent.parent;
  }
  function checkBodyClearance(i, prop, label, seconds) {
    if (Math.round(seconds * 25) % 8) return;
    const inverse = bodyGroup(i).matrixWorld.clone().invert();
    const vertex = vector.clone(),
      transform = inverse.clone();
    let penetration = 0,
      meshType;
    prop.traverse((part) => {
      if (!part.isMesh || !visible(part)) return;
      const vertices = part.geometry.attributes.position;
      transform.multiplyMatrices(inverse, part.matrixWorld);
      for (let n = 0; n < vertices.count; n++) {
        vertex.fromBufferAttribute(vertices, n).applyMatrix4(transform);
        if (vertex.y <= 0 || vertex.y >= 1) continue;
        const overlap = radiusAt(vertex.y) - Math.hypot(vertex.x, vertex.z);
        if (overlap * sizes[i].widthScale > penetration) {
          penetration = overlap * sizes[i].widthScale;
          meshType = part.name || part.geometry.type;
        }
      }
    });
    const name = label + " body penetration";
    const previous = contacts[name]?.maxError ?? -1;
    measure(name, penetration, 0.012);
    if (penetration > previous)
      Object.assign(contacts[name], { seconds, meshType });
  }
  room.root.updateMatrixWorld(true);
  const table = room.pingPong.group;
  const tabletop = table.children
    .filter((part) => {
      if (!part.isMesh) return false;
      part.geometry.computeBoundingBox();
      const size = part.geometry.boundingBox.getSize(vector.clone());
      return size.x > 1.6 && size.z > 1.8 && size.y < 0.08;
    })
    .map((part) => part.geometry.boundingBox.clone().applyMatrix4(part.matrix));
  if (
    tabletop.length !== 2 ||
    tabletop.some((leaf) => Math.abs(leaf.max.y - 1.054) > 0.003)
  )
    throw Error(
      "Could not locate the two tabletop leaves " + JSON.stringify(tabletop),
    );
  function checkTableClearance(prop, label, seconds) {
    const inverse = table.matrixWorld.clone().invert(),
      transform = inverse.clone(),
      v = vector.clone();
    let blocked = 0,
      witness;
    prop.traverse((part) => {
      if (!part.isMesh || !visible(part)) return;
      const vertices = part.geometry.attributes.position;
      transform.multiplyMatrices(inverse, part.matrixWorld);
      for (let n = 0; n < vertices.count; n++) {
        v.fromBufferAttribute(vertices, n).applyMatrix4(transform);
        for (const leaf of tabletop) {
          if (
            v.x <= leaf.min.x + 0.012 ||
            v.x >= leaf.max.x - 0.012 ||
            v.z <= leaf.min.z + 0.012 ||
            v.z >= leaf.max.z - 0.012
          )
            continue;
          if (leaf.max.y - v.y > blocked) {
            blocked = leaf.max.y - v.y;
            witness = v.toArray();
          }
        }
      }
    });
    const name = label + " blocked by tabletop",
      previous = contacts[name]?.maxError ?? -1;
    measure(name, blocked, 0.006);
    if (blocked > previous)
      Object.assign(contacts[name], { seconds, tabletopPoint: witness });
  }
  function bodyPitch(i) {
    const body = bodyGroup(i),
      root = cast[i].root;
    const up = root
      .worldToLocal(inWorld(body, 0, 1, 0))
      .sub(root.worldToLocal(position(body)));
    return Math.atan2(up.z, up.y);
  }
  function bodyRoll(i) {
    const body = bodyGroup(i),
      root = cast[i].root;
    const up = root
      .worldToLocal(inWorld(body, 0, 1, 0))
      .sub(root.worldToLocal(position(body)));
    return Math.atan2(up.x, up.y);
  }
  function faceError(i, target) {
    const root = cast[i].root,
      at = position(root),
      expected = target.clone().sub(at);
    expected.y = 0;
    const front = inWorld(root, 0, 0, 1).sub(at);
    return front.normalize().distanceTo(expected.normalize());
  }
  const previousDirections = new Map();
  function checkHands(actor, peer) {
    for (const [side, hand] of handMeshes[actor].entries()) {
      const body = hand.parent.parent;
      const transform = body.matrixWorld.clone().invert().multiply(hand.matrixWorld);
      const vertices = hand.geometry.attributes.position;
      const point = vector.clone();
      if (peer !== undefined) {
        const toPeer = bodyGroup(peer).matrixWorld.clone().invert().multiply(hand.matrixWorld);
        let overlap = 0;
        for (let i = 0; i < vertices.count; i++) {
          point.fromBufferAttribute(vertices, i).applyMatrix4(toPeer);
          if (point.y > 0 && point.y < 1)
            overlap = Math.max(overlap, radiusAt(point.y) - Math.hypot(point.x, point.z));
        }
        measure("arm inside partner", overlap * sizes[peer].widthScale, 0.001);
      }
      let exposed = false;
      for (let i = vertices.count - 1; i >= 0; i--) {
        point.fromBufferAttribute(vertices, i).applyMatrix4(transform);
        if (point.y <= 0 || point.y >= 1 ||
            Math.hypot(point.x, point.z) > radiusAt(point.y)) {
          exposed = true;
          break;
        }
      }
      measure("fully hidden hand", exposed ? 0 : 1, 0);
      const width = sizes[actor].widthScale;
      const end = tip(actor, side);
      const start = position(hand);
      const anchor = body.worldToLocal(start.clone());
      const joint = vector.clone().set(side ? 0.34 : -0.34, 0.44, 0.276);
      measure("shoulder drift", anchor.distanceTo(joint), 1e-6);
      const steps = 24, sides = 16;
      const at = (i) => hand.localToWorld(vector.clone().fromBufferAttribute(vertices, i));
      const span = Math.min(0.70, Math.max(0.26, 1.1 * start.distanceTo(end) / width + 0.03));
      let length = 0, prior = start;
      for (let row = 1; row < steps; row++) {
        const index = 1 + (row - 1) * sides;
        const a = at(index), b = at(index + sides / 2);
        const t = row / steps;
        const diameter = 0.192 + 0.036 * t * t * (3 - 2 * t);
        if (span * t > 0.14 && span * (1 - t) > diameter / 2) {
          const w = at(index + 4).distanceTo(at(index + 12)) / width;
          measure("palm width drift", Math.max(Math.abs(a.distanceTo(b) / width - diameter),
            Math.abs(w - diameter)), 1e-5);
        }
        const center = a.lerp(b, 0.5);
        length += center.distanceTo(prior);
        prior = center;
      }
      length = (length + end.distanceTo(prior)) / width;
      measure("palm length drift", Math.abs(length - span), 0.002);
      const direction = body.worldToLocal(end.clone()).sub(anchor).normalize();
      const previous = previousDirections.get(hand);
      if (previous) measure("palm turn in degrees", previous.angleTo(direction) * 180 / Math.PI, 100);
      previousDirections.set(hand, direction);
    }
  }
  function checkUsing(run) {
    const [i, j] = run.actors;
    checkHands(i, j);
    if (j !== undefined) checkHands(j, i);
    seen.add(run.step);
    if (j !== undefined) {
      const a = cast[i].root.position,
        b = cast[j].root.position;
      const separation = Math.hypot(a.x - b.x, a.z - b.z);
      measure(
        "body overlap",
        Math.max(0, sizes[i].radius + sizes[j].radius - separation),
        0.005,
      );
    }
    if (key === "coffee") {
      const cup = object("coffee-cup");
      handDecoration(i, true);
      checkBodyClearance(i, cup, "coffee cup " + run.step, run.seconds);
      const handle = position(cup.getObjectByName("coffee-grip"));
      const brewing = run.step === "brewing";
      if (!brewing || run.progress >= 0.7) trackTip("cup handle", i, 1, handle);
      else if (run.progress < 0.51)
        measure(
          "cup waits on the machine",
          Math.max(0, 0.2 - tip(i, 1).distanceTo(handle)),
          0.00001,
        );
      if (brewing && run.progress >= 0.08 && run.progress < 0.24)
        trackTip("coffee switch", i, 0, position(object("coffee-switch")));
      if (run.step === "brewing") {
        const nozzle = position(object("coffee-spout")),
          liquid = position(cup.getObjectByName("coffee-liquid"));
        streamEnds("coffee-stream", nozzle, liquid);
        if (visible(object("coffee-stream")))
          measure(
            "extraction above cup",
            Math.hypot(nozzle.x - liquid.x, nozzle.z - liquid.z),
            0.012,
          );
      }
      if (run.step === "sipping" && Math.abs(run.progress - 0.5) < 0.006) {
        const mouth = cast[i].mouthPoint(vector.clone());
        measure(
          "cup rim at lips",
          position(cup.getObjectByName("coffee-rim")).distanceTo(mouth),
          0.015,
        );
      }
    }
    if (key === "water") {
      handDecoration(i, true);
      const cup = object("dispenser-cup");
      const grip = inWorld(cup, -0.09, 0.11, -0.035);
      const filling = run.step === "filling";
      if (!filling || run.seconds >= 2.36) trackTip("water cup", i, 1, grip);
      else if (run.seconds < 1.82)
        measure(
          "cup waits on the tray",
          Math.max(0, 0.2 - tip(i, 1).distanceTo(grip)),
          0.00001,
        );
      if (filling && run.seconds >= 0.32)
        trackTip("water button", i, 0, room.water.point("button"));
    }
    if (key === "plant") {
      handDecoration(i, true);
      trackTip(
        "watering can handle",
        i,
        1,
        position(object("leisure-can-grip")),
      );
      if (run.step === "filling" && visible(object("leisure-can-stream")))
        trackTip("can filling switch", i, 0, room.water.point("button"));
      if (run.step === "filling")
        streamEnds(
          "leisure-can-stream",
          room.water.point("nozzle"),
          position(object("leisure-can-inlet")),
          "outlet to can",
        );
      if (run.step === "watering")
        streamEnds(
          "leisure-can-stream",
          position(object("leisure-can-spout")),
          room.loungePlant.point("soil"),
          "can to soil",
        );
    }
    if (key === "read" || key === "magazine") {
      let book;
      room.root.traverse((node) => {
        if (node.userData.readerRunId === run.id) book = node;
      });
      if (book) {
        handDecoration(i, true);
        if (run.step === "reading") {
          const angle = book.getObjectByName("turning-page").rotation.z;
          turnMin = Math.min(angle, turnMin);
          turnMax = Math.max(angle, turnMax);
        }
        for (const [index, name] of ["left-grip", "right-grip"].entries())
          trackTip(
            "book " + name,
            i,
            index,
            position(book.getObjectByName(name)),
          );
      }
    }
    if (key === "window") {
      measure(
        "window facing",
        faceError(i, room.westWindow.point("pane")),
        0.00001,
      );
      if (run.seconds > 3 && run.seconds < 5) {
        const hand = bodyGroup(i).worldToLocal(tip(i, 1));
        measure("window raised hand", Math.max(0, 0.88 - hand.y), 0.01);
      }
    }
    if (key === "stretch" && Math.abs(run.progress - 0.5) < 0.02) {
      for (const [side, label] of ["left", "right"].entries()) {
        const hand = bodyGroup(i).worldToLocal(tip(i, side));
        measure(label + " palm above crown", Math.max(0, 1.03 - hand.y), 0.01);
      }
    }
    if (key === "nap" && run.progress > 0.3 && run.progress < 0.7) {
      const desk = room.workstations[i].point("paper");
      for (const side of [0, 1])
        measure(
          "palms resting on desk",
          Math.abs(tip(i, side).y - desk.y),
          0.03,
        );
      measure(
        "head resting to one side",
        Math.max(0, 0.15 - Math.abs(bodyRoll(i))),
        0.01,
      );
    }
    if (key === "nap" && run.step === "sleeping") {
      const desk = room.workstations[i].group;
      for (const x of [-0.2, 0.2])
        measure(
          "sleepy eyes above keyboard",
          Math.max(
            0,
            1.29 - desk.worldToLocal(cast[i].bodyPoint(vector.clone().set(x, 0.6, 0.44))).y,
          ),
          0.00001,
        );
    }
    if (key === "fishtank") {
      handDecoration(i, false);
      measure("facing moving fish", faceError(i, position(fish)), 0.00001);
      maxFishTravel = Math.max(
        maxFishTravel,
        fish.position.distanceTo(fishRest),
      );
    }
    if (key === "massage" && run.progress > 0.3 && run.progress < 0.7) {
      const back = object("massage-back-hinge"),
        foot = object("massage-foot-hinge");
      measure(
        "backrest reclines",
        Math.max(0, 0.15 - Math.abs(back.rotation.x)),
        0.01,
      );
      measure(
        "footrest extends",
        Math.max(0, 0.15 - Math.abs(foot.rotation.x)),
        0.01,
      );
      measure("body reclines", Math.max(0, 0.2 + bodyPitch(i)), 0.01);
      for (const [side, sign] of [-1, 1].entries()) {
        const hand = room.lounge.group.worldToLocal(tip(i, side));
        const pad = object(sign < 0 ? "massage-left-armrest" : "massage-right-armrest");
        const target = room.lounge.group.worldToLocal(
          pad.localToWorld(vector.clone().set(sign * 0.016, 0.313, 0.26)),
        );
        if (sign * (hand.x - 2.35) < 0.70) throw Error("Palm inside recliner");
        measure("armrest " + side, hand.distanceTo(target), 0.015);
      }
    }
    if (key === "jukebox") {
      if (run.seconds < 1) {
        handDecoration(i, true);
        trackTip("jukebox button", i, 1, room.jukebox.point("button"));
      }
      if (run.seconds > 1.5 && run.seconds < 5) {
        handDecoration(i, false);
        if (!visible(object("jukebox-playing")))
          throw Error("Jukebox lights off during playback");
      }
    }
    if (key === "pingpong") {
      const ball = object("pingpong-ball");
      for (const [index, actor] of run.actors.entries()) {
        handDecoration(actor, true);
        const paddle = object("pingpong-paddle-" + index);
        checkBodyClearance(actor, paddle, "racket " + index, run.seconds);
        checkTableClearance(paddle, "racket " + index, run.seconds);
        checkTableClearance(
          handMeshes[actor][1],
          "right hand " + index,
          run.seconds,
        );
        trackTip(
          "paddle grip " + index,
          actor,
          1,
          position(paddle.getObjectByName("racket-grip")),
        );
      }
      const leg = Math.round(run.seconds);
      if (Math.abs(run.seconds - leg) < 0.000001 && leg >= 1) {
        const pad = object("pingpong-paddle-" + (leg % 2));
        const face = position(pad.getObjectByName("racket-face")),
          center = position(ball);
        const radius = ball.getWorldScale(vector.clone()).x;
        measure(
          "rubber to ball surface",
          Math.abs(face.distanceTo(center) - radius),
          0.008,
        );
      }
      const offset = run.seconds - Math.floor(run.seconds);
      if (Math.abs(offset - 0.72) < 0.000001) {
        const center = room.pingPong.group.worldToLocal(position(ball));
        measure(
          "ball bottom at tabletop",
          Math.abs(center.y - 0.047 - 1.054),
          0.006,
        );
      }
    }
    if (key === "arcade" && run.progress < 0.8) {
      handDecoration(i, false);
      handDecoration(j, true);
      const knob = object("arcade-stick-tip");
      trackTip("joystick", i, 0, position(knob));
      const button = object(
        "arcade-button-" + (Math.floor(run.seconds * 3) % 2),
      );
      trackTip("arcade button", j, 1, inWorld(button, 0, 0.0165, 0));
    }
    if (key === "sofaChat" || key === "pantryChat") {
      for (const actor of run.actors) {
        const mug = object("pair-mug-" + actor);
        if (!visible(mug)) {
          const pillow = object("sofa-pillow-left");
          handDecoration(actor, true);
          trackTip(
            "sofa cushion left",
            actor,
            0,
            inWorld(pillow, -0.245, 0, 0),
          );
          trackTip(
            "sofa cushion right",
            actor,
            1,
            inWorld(pillow, 0.245, 0, 0),
          );
          continue;
        }
        handDecoration(actor, true);
        checkBodyClearance(
          actor,
          mug,
          "conversation cup " + actor,
          run.seconds,
        );
        trackTip(
          "conversation cup " + actor,
          actor,
          1,
          position(mug.getObjectByName("mug-grip")),
        );
      }
    }
    if (key === "visit" && run.progress < 0.2) {
      handDecoration(j, true);
      const book = object("visit-book-" + j);
      trackTip("bookmark", j, 1, position(book.getObjectByName("bookmark")));
    }
  }
  try {
    handDecoration(actorSlot, false);
    handDecoration(other, false);
    leisure.updateWork(actorSlot, "idle");
    leisure.updateWork(other, "idle");
    if (!leisure.request(key, actorSlot, other))
      throw Error("Could not request " + key);
    let interrupted = false,
      returned = false,
      tick = 1;
    for (; tick < 3000; tick++) {
      const [run] = draw(tick);
      if (run?.phase === "using") {
        checkUsing(run);
        if (interrupt && run.actors.length === 2 && run.seconds > 3) {
          leisure.updateWork(run.actors[1], "busy");
          interrupted = true;
        }
      }
      if (
        !run &&
        [...records.keys()].every(
          (i) =>
            traffic.members[i].occupied === floor.desks[i] &&
            traffic.members[i].target === floor.desks[i] &&
            traffic.members[i].phase === "using",
        )
      ) {
        returned = true;
        break;
      }
    }
    if (!returned || interrupted !== interrupt || seen.size === 0)
      throw Error(
        "Could not exercise/return " +
          key +
          ": " +
          JSON.stringify(leisure.snapshot()),
      );
    handDecoration(actorSlot, false);
    handDecoration(other, false);
    if (
      leisure.snapshot().claims.length ||
      water.owner !== null ||
      water.waiting.length
    )
      throw Error("Equipment reservation remained after " + key);
    if (key === "fishtank") {
      measure("fish swims", Math.max(0, 0.15 - maxFishTravel), 0.01);
      const afterDeparture = fish.position.clone();
      for (let idle = 1; idle <= 90; idle++) draw(tick + idle);
      measure(
        "fish keeps swimming after the observer leaves",
        Math.max(0, 0.15 - fish.position.distanceTo(afterDeparture)),
        0.01,
      );
    }
    if (key === "read" || key === "magazine")
      measure("turning page moves", Math.max(0, 1 - (turnMax - turnMin)), 0.01);
    for (const { node, parent, position: rest, rotation, scale } of initial) {
      if (
        node.parent !== parent ||
        node.userData.readerRunId !== undefined ||
        node.position.distanceTo(rest) > 0.00001 ||
        node.scale.distanceTo(scale) > 0.00001 ||
        node.quaternion.angleTo(rotation) > 0.00001
      )
        throw Error(
          key + " did not return " + node.name + " to its original place",
        );
    }
    const pairState = pair.snapshot();
    if (
      pairState.heldPaddles ||
      pairState.playingBall ||
      pairState.heldCups ||
      pairState.visibleBooks
    )
      throw Error("Pair prop remained in use after " + key);
    return {
      key,
      shape: records.get(actorSlot).appearance.shape,
      interrupted,
      contacts,
      steps: [...seen],
    };
  } finally {
    pair.dispose();
    solo.dispose();
    waterArt.dispose();
    cast.forEach((actor) => actor.dispose());
    room.dispose();
    kit.dispose();
  }
}

const browser = await chromium.launch();
mkdirSync(output, { recursive: true });
try {
  const page = await browser.newPage({ locale: "ko-KR" });
  const route = new URL("/office/geometry-acceptance", sceneUrl).href;
  await page.route(route, (request) =>
    request.fulfill({
      contentType: "text/html",
      body: '<title>Office geometry</title><script type="module" src="./@vite/client"></script>',
    }),
  );
  await page.goto(route);
  const cases = {
    coffee: [
      ["brewing", "sipping"],
      [
        "cup handle",
        "cup waits on the machine",
        "coffee switch",
        "coffee-stream",
        "extraction above cup",
        "cup rim at lips",
        "coffee cup sipping body penetration",
      ],
    ],
    water: [
      ["filling", "drinking"],
      ["water button", "water cup", "cup waits on the tray"],
    ],
    read: [
      ["collecting", "reading"],
      ["book left-grip", "book right-grip", "turning page moves"],
    ],
    window: [["watching"], ["window facing", "window raised hand"]],
    stretch: [
      ["stretching"],
      ["left palm above crown", "right palm above crown"],
    ],
    nap: [
      ["sleeping"],
      ["head resting to one side", "sleepy eyes above keyboard", "palms resting on desk"],
    ],
    fishtank: [
      ["watching"],
      ["facing moving fish", "fish swims", "fish keeps swimming after the observer leaves"],
    ],
    massage: [
      ["reclining"],
      [
        "backrest reclines",
        "footrest extends",
        "body reclines",
        "armrest 0",
        "armrest 1",
      ],
    ],
    jukebox: [["operating"], ["jukebox button"]],
    plant: [
      ["lifting", "filling", "watering"],
      [
        "watering can handle",
        "can filling switch",
        "outlet to can",
        "can to soil",
      ],
    ],
    magazine: [
      ["reading"],
      ["book left-grip", "book right-grip", "turning page moves"],
    ],
    sofaChat: [
      ["playing"],
      ["sofa cushion left", "sofa cushion right", "body overlap"],
    ],
    arcade: [["playing"], ["joystick", "arcade button", "body overlap"]],
    pingpong: [
      ["playing"],
      [
        "paddle grip 0",
        "paddle grip 1",
        "rubber to ball surface",
        "ball bottom at tabletop",
        "body overlap",
      ],
    ],
    visit: [["playing"], ["bookmark", "body overlap"]],
    pantryChat: [
      ["playing"],
      ["conversation cup 0", "conversation cup 2", "body overlap"],
    ],
  };
  const keys = Object.keys(cases);
  const paired = new Set([
    "sofaChat",
    "arcade",
    "pingpong",
    "visit",
    "pantryChat",
  ]);
  const reports = [];
  for (const key of keys.filter(
    (key) => !process.env.LEISURE_CASE || process.env.LEISURE_CASE === key,
  )) {
    for (const actorSlot of [0, 2].filter(
      (i) =>
        !process.env.LEISURE_SLOT || process.env.LEISURE_SLOT === String(i),
    )) {
      const report = await page.evaluate(inspectScene, {
        saved,
        key,
        actorSlot,
        interrupt: paired.has(key) && actorSlot === 2,
      });
      reports.push(report);
      writeFileSync(
        join(output, "geometry.json"),
        JSON.stringify(
          {
            outfits: saved.map(({ appearance, version }) => ({
              appearance,
              version,
            })),
            reports,
          },
          null,
          2,
        ),
      );
      const [steps, requiredMeasurements] = cases[key];
      assert.deepEqual(
        report.steps,
        steps,
        key + " must reach every documented stage",
      );
      for (const measurement of requiredMeasurements)
        assert.ok(
          report.contacts[measurement]?.samples > 0,
          key + " never exercised " + measurement,
        );
      for (const [name, reading] of Object.entries(report.contacts))
        assert.ok(
          reading.maxError <= reading.tolerance,
          key +
            " " +
            report.shape +
            " " +
            name +
            ": " +
            JSON.stringify(reading),
        );
      console.log(
        key,
        report.shape,
        report.steps.join(", "),
        Object.keys(report.contacts).length + " measured contacts",
      );
    }
  }
} finally {
  await browser.close();
}
