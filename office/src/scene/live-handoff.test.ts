import { defaultAppearance } from "@moldy/room-client/appearance";
import { Box3, Matrix4, Mesh, Vector3 } from "three";
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";
import { createEmployee } from "../characters/moldy";
import { radiusAt } from "../characters/moldy";
import { bodyDimensions, type MoldyShape } from "../characters/moldy";
import type { OfficeRoomCollaboration } from "../room-collaboration";
import { ModelKit } from "./model";
import { createRoom } from "./room";
import { createReviewStations } from "./room-review-stations";
import { createLiveHandoff, type CompletedReport } from "./live-handoff";
import { officeFloor } from "./office-floor";
import { OfficeTraffic } from "./traffic";

const kit = new ModelKit();
let room: ReturnType<typeof createRoom>;
beforeAll(() => {
  const brush = new Proxy(
    {},
    {
      get: (_, name) =>
        name === "createLinearGradient" || name === "createRadialGradient"
          ? () => ({ addColorStop() {} })
          : () => {},
    },
  );
  vi.stubGlobal("document", {
    createElement: () => ({ getContext: () => brush }),
  });
  room = createRoom(kit, "접수");
});
afterAll(() => {
  room.dispose();
  kit.dispose();
  vi.unstubAllGlobals();
});
let release: () => void;
afterEach(() => release?.());

const live: OfficeRoomCollaboration = {
  board: [],
  publications: [],
  approvals: { items: [], total: 0, complete: true },
  handoffs: [
    {
      id: "target",
      assignmentId: "target",
      taskId: "task",
      requestId: "request",
      version: 2,
      attemptNo: 1,
      status: "running",
      canOpen: true,
      resultId: "doc",
      resultVersion: 4,
      fromId: "sender",
      toId: "recipient",
      purpose: "review",
      materials: [{ resultId: "doc", version: 4 }],
    },
  ],
  cues: [
    {
      kind: "handoff",
      key: "doc-v4",
      id: "target",
      fromId: "sender",
      toId: "recipient",
    },
  ],
};
const blank = { ...live, handoffs: [], cues: [] };
function office(sender: MoldyShape = "mini", recipient: MoldyShape = "chubby") {
  const floor = officeFloor(room);
  const ids = [
    "sender",
    "colleague1",
    "recipient",
    "colleague2",
    "colleague3",
    "colleague4",
  ];
  const sizes = ids.map((_, idx) =>
    bodyDimensions(idx === 0 ? sender : idx === 2 ? recipient : "chubby"),
  );
  const traffic = new OfficeTraffic(
    floor,
    ids.map((id, i) => ({ id, radius: sizes[i].radius })),
  );
  const actors = ids.map((id, i) => {
    const actor = createEmployee(kit, room.root, id);
    actor.root.scale.set(
      sizes[i].widthScale,
      sizes[i].heightScale,
      sizes[i].widthScale,
    );
    return actor;
  });
  const stations = createReviewStations(kit, room, floor);
  const canJoin = vi.fn(() => true);
  const h = createLiveHandoff(
    room,
    traffic,
    (i) => actors[i],
    canJoin,
    stations,
  );
  function sync(data: OfficeRoomCollaboration, ready = true, reports?: readonly CompletedReport[], replacing = false) {
    const closing = ready ? h.finishing(data, reports) : undefined;
    stations.sync(data, undefined, closing);
    h.sync(data, ready, closing, replacing);
  }
  let t = 0;
  function tick() {
    t += 1 / 30;
    traffic.tick(1 / 30);
    actors.forEach((a, i) => {
      const m = traffic.members[i];
      a.root.position.copy(m.position);
      a.root.rotation.y = m.heading;
      a.update(t);
    });
    h.tick(1 / 30);
  }
  release = () => {
    h.dispose();
    stations.dispose();
    actors.forEach((a) => a.dispose());
  };
  return { h, sync, actors, stations, canJoin, traffic, tick };
}

it("passes the shelf's actual sealed envelope between two different body shapes in a full office and files it again", () => {
  const { h, sync, stations, tick, actors, traffic } = office();
  sync(blank);
  sync(live);
  const prop = stations.envelope("target")!;
  const home = prop.parent;
  const seal = (prop.children[0] as Mesh).geometry;
  const vertices = seal.getAttribute("position");
  const point = new Vector3(), intoBody = new Matrix4();
  let penetration = 0, dual = 0;
  const phases = new Set<string>();
  const owners = new Set<string>();
  let last = prop.getWorldPosition(new Vector3()),
    jump = 0,
    grip = 0;
  for (let i = 0; i < 1200 && h.snapshot(); i++) {
    tick();
    const run = h.snapshot();
    if (!run) break;
    phases.add(run.phase);
    owners.add(run.owner);
    expect(stations.envelope("target")).toBe(prop);
    if (run.owner === "from") expect(prop.parent).toBe(actors[0].root);
    if (run.owner === "to") expect(prop.parent).toBe(actors[2].root);
    const next = prop.getWorldPosition(new Vector3());
    jump = Math.max(jump, next.distanceTo(last));
    last = next;
    grip = Math.max(grip, run.gripError ?? 0);
    if (run.phase === "approach") continue;
    prop.updateWorldMatrix(true, true);
    if (run.phase === "return") {
      for (const side of ["left", "right"] as const) {
        const hand = prop.worldToLocal(actors[2].handPoint(side, point));
        expect(hand.x).toBeCloseTo(side === "left" ? -0.18 : 0.18, 4);
        expect(hand.y).toBeCloseTo(-0.15, 4);
        expect(hand.z).toBeCloseTo(0, 4);
      }
    }
    const touching = [actors[0], actors[2]].map((actor, index) => {
      const body = actor.root.children[0].children[0];
      body.updateWorldMatrix(true, false);
      intoBody.copy(body.matrixWorld).invert().multiply(prop.children[0].matrixWorld);
      for (let i = 0; i < vertices.count; i++) {
        point.fromBufferAttribute(vertices, i).applyMatrix4(intoBody);
        if (point.y <= 0 || point.y >= 1) continue;
        penetration = Math.max(penetration, radiusAt(point.y) - Math.hypot(point.x, point.z));
      }
      const left = actor.root.position.x > actors[index ? 0 : 2].root.position.x;
      const contact = prop.localToWorld(new Vector3(left ? 0.18 : -0.18, -0.15, 0));
      return actor.handPoint(left ? "left" : "right", point).distanceTo(contact) < 0.0001;
    });
    if (touching.every(Boolean)) dual++;
  }
  expect([...phases]).toEqual([
    "approach",
    "collect",
    "offer",
    "receive",
    "return",
    "file",
  ]);
  expect([...owners]).toEqual(["shelf", "from", "to"]);
  expect(h.snapshot()).toBeNull();
  expect(prop.parent).toBe(home);
  expect((prop.children[0] as Mesh).geometry).toBe(seal);
  expect(
    prop
      .getWorldPosition(new Vector3())
      .distanceTo(stations.position("handoff", "target")!),
  ).toBeLessThan(0.001);
  expect(dual).toBeGreaterThan(8);
  expect(penetration).toBeLessThan(0.002);
  expect(jump).toBeLessThan(0.28);
  expect(grip).toBeLessThan(0.0001);
  expect(traffic.members[0].target).toBe(traffic.floor.desks[0]);
  expect(traffic.members[2].target).toBe(traffic.floor.desks[2]);
  sync({ ...live, cues: [] });
  sync(live);
  expect(h.snapshot()).toBeNull();
  const folder = room.workstations[2].group.getObjectByName("received-folder")!;
  expect(folder.visible).toBe(false);
  for (let i = 0; i < 800 && !folder.visible; i++) tick();
  expect(folder.visible).toBe(true);
  expect(traffic.members[2].occupied).toBe(traffic.floor.desks[2]);
  sync({ ...live, handoffs: [{ ...live.handoffs[0], resultVersion: 5 }], cues: [] });
  expect(folder.visible).toBe(false);
});

const shapes: MoldyShape[] = ["normal", "mini", "chubby", "tall"];
it.each(shapes.flatMap(a => shapes.map(b => [a, b] as const)))(
  "supports the envelope on the visible palms and clears the chairs (%s to %s)",
  (sender, recipient) => {
    const { h, sync, stations, tick, actors } = office(sender, recipient);
    sync(blank);
    sync(live);
    const prop = stations.envelope("target")!;
    const dock = stations.position("handoff", "target")!;
    const hands: Mesh[] = [];
    for (const actor of [actors[0], actors[2]]) {
      actor.root.traverse(node => {
        if (node instanceof Mesh && node.material.userData?.palm) hands.push(node);
      });
    }
    expect(hands).toHaveLength(4);
    const backs = room.workstations.map(({ group }) =>
      new Box3().setFromObject(group.getObjectByName("desk-chair-back")!, true),
    );
    const envelope = new Box3(), position = new Vector3(), point = new Vector3();
    const local = new Matrix4(), transform = new Matrix4();
    let penetration = 0, gap = 0, carried = 0, floor = Infinity;
    for (let frame = 0; frame < 1200 && h.snapshot(); frame++) {
      tick();
      const run = h.snapshot();
      if (!run || run.phase === "approach") continue;
      prop.updateWorldMatrix(true, true);
      local.copy(prop.matrixWorld).invert();
      envelope.setFromObject(prop.children[0], true);
      expect(backs.some(back => back.intersectsBox(envelope))).toBe(false);
      let nearest = Infinity;
      for (const hand of hands) {
        hand.updateWorldMatrix(true, false);
        transform.multiplyMatrices(local, hand.matrixWorld);
        const vertices = hand.geometry.getAttribute("position");
        for (let i = 0; i < vertices.count; i++) {
          point.fromBufferAttribute(vertices, i).applyMatrix4(transform);
          floor = Math.min(floor, point.y + prop.matrixWorld.elements[13]);
          const distance = Math.max(
            Math.abs(point.x) - 0.23,
            Math.abs(point.y) - 0.15,
            Math.abs(point.z) - 0.03,
          );
          nearest = Math.min(nearest, distance);
        }
      }
      penetration = Math.max(penetration, -nearest);
      if (run.owner !== "shelf" && prop.getWorldPosition(position).distanceTo(dock) > 0.004) {
        carried++;
        gap = Math.max(gap, nearest);
        expect(run.gripError ?? 0).toBeLessThan(0.0001);
      }
    }
    expect(h.snapshot()).toBeNull();
    expect(carried).toBeGreaterThan(100);
    expect(floor).toBeGreaterThan(0);
    expect(penetration).toBeLessThan(0.002);
    expect(gap).toBeLessThan(0.006);
  },
);

it("hands over a full-width letter even as older transfers fill and reorder the shelf", () => {
  const { h, sync, stations, tick } = office();
  const history = Array.from({ length: 16 }, (_, i) => ({
    ...live.handoffs[0], id: "old-" + i, assignmentId: "old-" + i, status: "completed" as const,
  }));
  const full = { ...live, handoffs: [...history, live.handoffs[0]] };
  sync({ ...blank, handoffs: history });
  sync(full);
  const envelope = stations.envelope("target")!;
  const pickup = stations.position("handoff", "target")!;
  expect(h.snapshot()?.phase).toBe("approach");
  const phases = new Set<string>();
  for (let i = 0; i < 1200 && h.snapshot(); i++) {
    const phase = h.snapshot()!.phase;
    if (phase === "receive" && !phases.has(phase)) sync({ ...full, handoffs: full.handoffs.slice().reverse() });
    phases.add(phase);
    tick();
    const size = envelope.getWorldScale(new Vector3());
    expect(size.distanceTo(new Vector3(1, 1, 1))).toBeLessThan(0.0001);
    expect(stations.position("handoff", "target")!.distanceTo(pickup)).toBeLessThan(0.0001);
    expect(h.snapshot()?.gripError ?? 0).toBeLessThan(0.0001);
  }
  expect([...phases]).toEqual(["approach", "collect", "offer", "receive", "return", "file"]);
  expect(envelope.getWorldPosition(new Vector3()).distanceTo(pickup)).toBeLessThan(0.001);
});

it("skips snapshot/replay and relinquishes a borrowed prop on withdrawal, changed permission, or superseding work", () => {
  const { h, sync, stations, tick, canJoin, traffic } = office();
  sync(live);
  expect(h.snapshot()).toBeNull();
  sync(blank, false);
  sync(live);
  expect(h.snapshot()).toBeNull();
  sync(blank);
  canJoin.mockReturnValue(false);
  sync(live);
  expect(h.snapshot()).toBeNull();
  sync(blank);
  canJoin.mockReturnValue(true);
  sync(live);
  for (let i = 0; i < 950 && h.snapshot()?.owner === "shelf"; i++) tick();
  expect(h.snapshot()?.owner).toBe("from");
  const held = stations.envelope("target")!;
  sync({ ...live, handoffs: [], cues: [] });
  expect(held.parent).toBeNull();
  expect(h.owns(0)).toBe(false);
  sync(live);
  expect(h.snapshot()?.phase).toBe("approach");
  canJoin.mockReturnValue(false);
  const urgent = traffic.floor.approval[0];
  traffic.send(0, urgent);
  sync(live);
  expect(h.snapshot()).toBeNull();
  expect(traffic.members[0].target).toBe(urgent);
});

const completed: CompletedReport = {
  employee: "recipient", attempt: 1, key: "target", version: 3,
  handoff: { resultId: "doc", version: 4 },
};
const published: OfficeRoomCollaboration = {
  ...blank,
  publications: [{ kind: "result", id: "result:doc:4", itemId: "doc", version: 6,
    resultVersion: 4, canOpen: true }],
};

const awaiting: OfficeRoomCollaboration = {
  ...published,
  awaitingHandoffs: [{ ...live.handoffs[0] }],
};

it.each(["approach", "collect", "offer", "receive", "return", "file"])(
  "preserves only an inert envelope when the roster goes idle during %s before the completion event",
  phase => {
    const { h, sync, stations, tick } = office();
    sync(blank);
    sync(live);
    const letter = stations.envelope("target")!;
    for (let i = 0; i < 950 && h.snapshot()?.phase !== phase; i++) tick();
    expect(h.snapshot()?.phase).toBe(phase);
    sync(awaiting, true, []);
    expect(letter.userData.officeRoomObject).toBeUndefined();
    expect(stations.snapshot().objects.some(key => key.kind === "handoff")).toBe(false);
    expect(h.snapshot()?.phase).toBe(phase);
    for (let i = 0; i < 18; i++) tick();
    expect(h.snapshot()?.phase).toBe(phase);
    expect(stations.envelope("target")).toBe(letter);
    sync(published, true, [completed]);
    const phases = new Set<string>();
    for (let i = 0; i < 950 && h.snapshot(); i++) {
      expect(stations.envelope("target")).toBe(letter);
      expect(letter.userData.officeRoomObject).toBeUndefined();
      phases.add(h.snapshot()!.phase);
      tick();
    }
    expect(phases.has("file")).toBe(true);
    expect(h.snapshot()).toBeNull();
    expect(letter.parent).toBeNull();
  },
);

it("does not extend an unresolved handoff on repeated reads or expose it to picking", () => {
  const { h, sync, stations, tick } = office();
  sync(blank);
  sync(live);
  for (let i = 0; i < 950 && h.snapshot()?.phase !== "receive"; i++) tick();
  sync(awaiting, true, []);
  expect(h.snapshot()?.phase).toBe("receive");
  for (let i = 0; i < 75; i++) {
    if (i % 4 === 0) sync(awaiting, true, []);
    tick();
  }
  expect(stations.envelope("target")).toBeNull();
  expect(h.snapshot()).toBeNull();
  sync(published, true, [completed]);
  expect(h.snapshot()).toBeNull();
});

it("drops an inert prop immediately when its recipient, attempt or original sources change", () => {
  const { h, sync, stations, tick } = office();
  sync(blank);
  sync(live);
  for (let i = 0; i < 950 && h.snapshot()?.phase !== "receive"; i++) tick();
  sync(awaiting, true, []);
  expect(h.snapshot()?.phase).toBe("receive");
  for (const change of [{version: 1}, {toId: "other"}, {attemptNo: 2}, {taskId: "another"},
    {purpose: "draft" as const}, {resultVersion: 3}, {materials: []}]) {
    const stale = { ...awaiting, awaitingHandoffs: [{...live.handoffs[0], ...change}] };
    expect(h.finishing(stale, [])).toBeUndefined();
  }
  sync({ ...awaiting, publications: [] }, true, []);
  expect(stations.envelope("target")).toBeNull();
  expect(h.snapshot()).toBeNull();
});

it.each(["offer", "receive", "return"] as const)(
  "restores only the unfinished portion of %s after a server snapshot and a fresh grant",
  phase => {
    const { h, sync, tick, stations } = office();
    sync(blank);
    sync(live);
    const prop = stations.envelope("target")!;
    for (let i = 0; i < 950 && h.snapshot()?.phase !== phase; i++) tick();
    expect(h.snapshot()?.phase).toBe(phase);
    sync(blank, false, [], true);
    sync(blank, false, [], true);
    expect(h.snapshot()).toBeNull();
    expect(stations.snapshot().objects).toEqual([]);
    expect(prop.parent).toBeNull();
    const data = { ...published, handoffs: [{ ...live.handoffs[0], status: "completed" as const, version: 3 }] };
    sync(data, true, [completed]);
    const folder = room.workstations[2].group.getObjectByName("received-folder")!;
    if (phase === "offer") expect(h.snapshot()?.phase).toBe("approach");
    else expect(h.snapshot()).toBeNull();
    for (let i = 0; i < 950 && !folder.visible; i++) {
      if (i % 23 === 0) sync(data, true, [completed]);
      tick();
    }
    expect(folder.visible).toBe(true);
    expect(h.snapshot()).toBeNull();
    for (let i = 0; i < 115; i++) tick();
    expect(folder.visible).toBe(false);
    sync(data, true, [completed]);
    tick();
    expect(folder.visible).toBe(false);
    expect(h.snapshot()).toBeNull();
  },
);

it.each(["canceled", "other", "otherRevision", "denied", "reset", "expired"])(
  "never restores a held document across %s", reason => {
    const { h, sync, tick } = office();
    sync(blank);
    sync(live);
    for (let i = 0; i < 950 && h.snapshot()?.phase !== "offer"; i++) tick();
    const clock = vi.spyOn(performance, "now").mockReturnValue(200);
    try {
      sync(blank, false, [], true);
      if (reason === "reset") sync(blank, false);
      if (reason === "expired") clock.mockReturnValue(13200);
      const row = { ...live.handoffs[0] };
      if (reason === "canceled") row.status = "canceled";
      if (reason === "other") row.fromId = "other";
      if (reason === "otherRevision") row.resultVersion++;
      if (reason === "denied") row.canOpen = false;
      sync({ ...published, handoffs: [row] }, true, []);
      expect(h.snapshot()).toBeNull();
      sync({ ...published, handoffs: live.handoffs }, true, []);
      expect(h.snapshot()).toBeNull();
    } finally {
      clock.mockRestore();
    }
  },
);

it.each([true, false])("finishes an already held letter without granting historical access (reconfirmed: %s)", reconfirm => {
  const { h, sync, stations, tick, actors } = office();
  sync(blank);
  sync(live);
  const prop = stations.envelope("target")!;
  for (let frame = 0; frame < 950 && h.snapshot()?.owner !== "to"; frame++) tick();
  expect(prop.parent).toBe(actors[2].root);
  sync(published, true, [completed]);
  expect(h.snapshot()?.phase).toBe("receive");
  expect(prop.userData.officeRoomObject).toBeUndefined();
  expect(prop.parent).toBe(actors[2].root);
  if (reconfirm) {
    sync({ ...published, handoffs: [{ ...live.handoffs[0], status: "completed", version: 3 }] }, true, [completed]);
    expect(prop.userData.officeRoomObject).toEqual({ kind: "handoff", id: "target" });
  }
  const phases = new Set<string>();
  for (let i = 0; i < 500 && h.snapshot(); i++) {
    phases.add(h.snapshot()!.phase);
    expect(stations.envelope("target")).toBe(prop);
    tick();
  }
  expect([...phases]).toEqual(["receive", "return", "file"]);
  expect(h.snapshot()).toBeNull();
  expect(stations.envelope("target")).toBe(reconfirm ? prop : null);
  if (!reconfirm) expect(prop.parent).toBeNull();
});

it("drops a finishing gesture on withdrawal and refuses a stale or unrelated completion", () => {
  const { h, sync, stations, tick } = office();
  sync(blank);
  sync(live);
  const prop = stations.envelope("target")!;
  for (let i = 0; i < 950 && h.snapshot()?.owner !== "to"; i++) tick();
  expect(h.finishing(published, [completed])).toBe("target");
  for (const change of [{version: 1}, {employee: "other"}, {attempt: 2}, {key: "other"},
    {handoff: undefined}, {handoff: {resultId: "doc", version: 5}}])
    expect(h.finishing(published, [{...completed, ...change}])).toBeUndefined();
  for (const status of ["canceled", "failed", "rejected"] as const) {
    expect(h.finishing({ ...published, handoffs: [{ ...live.handoffs[0], status }] }, [completed])).toBeUndefined();
  }
  sync(published, true, [completed]);
  sync({ ...published, publications: [{ ...published.publications[0], canOpen: false }] }, true, [completed]);
  expect(h.snapshot()).toBeNull();
  expect(prop.parent).toBeNull();
});

it.each(["canceled", "rejected", "failed", "completed"] as const)(
  "returns both hands and the readable envelope immediately when the recipient is %s",
  (status) => {
    const { h, sync, stations, tick, actors, traffic } = office();
    sync(blank);
    sync(live);
    const prop = stations.envelope("target")!;
    const cradle = prop.parent;
    const dock = prop.getWorldPosition(new Vector3());
    const actorIds = [actors[0].root.uuid, actors[2].root.uuid];
    const hands = [actors[0], actors[2]].map(
      (actor) => actor.root.getObjectByName("wardrobe-hand")!,
    );
    for (let frame = 0; frame < 950 && h.snapshot()?.owner !== "to"; frame++)
      tick();
    expect(prop.parent).toBe(actors[2].root);
    expect(hands.every((hand) => !hand.visible)).toBe(true);
    const terminal = {
      ...live,
      handoffs: [{ ...live.handoffs[0], status }],
      cues: [],
    };
    sync(terminal);
    expect(h.snapshot()).toBeNull();
    expect([h.owns(0), h.owns(2)]).toEqual([false, false]);
    expect(stations.envelope("target")).toBe(prop);
    expect(prop.parent).toBe(cradle);
    expect(prop.getWorldPosition(new Vector3()).distanceTo(dock)).toBeLessThan(
      0.0001,
    );
    expect(hands.every((hand) => hand.visible)).toBe(true);
    expect([actors[0].root.uuid, actors[2].root.uuid]).toEqual(actorIds);
    expect(traffic.members[0].target).toBe(traffic.floor.desks[0]);
    expect(traffic.members[2].target).toBe(traffic.floor.desks[2]);
    sync(blank);
    sync({ ...terminal, cues: live.cues });
    expect(h.snapshot()).toBeNull();
    expect(stations.envelope("target")).not.toBeNull();
  },
);

it("withdraws the old pin on version change and ignores a repeated cue attached to the new visible pin", () => {
  const { h, sync, stations, tick } = office();
  sync(blank);
  sync(live);
  const old = stations.envelope("target")!;
  for (let frame = 0; frame < 950 && h.snapshot()?.owner === "shelf"; frame++)
    tick();
  expect(h.snapshot()?.owner).toBe("from");
  const revised = {
    ...live,
    handoffs: [{ ...live.handoffs[0], resultVersion: 5 }],
  };
  sync(revised);
  expect(h.snapshot()).toBeNull();
  const current = stations.envelope("target")!;
  expect(current).not.toBe(old);
  expect(old.parent).toBeNull();
  expect(
    current
      .getWorldPosition(new Vector3())
      .distanceTo(stations.position("handoff", "target")!),
  ).toBeLessThan(0.0001);
});

it("leaves an incoming employee's hand and new route untouched when the sender's seat is reused", () => {
  const { h, sync, stations, tick, actors, traffic } = office();
  sync(blank);
  sync(live);
  const prop = stations.envelope("target")!;
  const cradle = prop.parent;
  for (let frame = 0; frame < 950 && h.snapshot()?.owner === "shelf"; frame++)
    tick();
  expect(prop.parent).toBe(actors[0].root);
  actors[0].dispose();
  traffic.setOccupant(0, { id: "incoming", radius: traffic.members[0].radius });
  actors[0] = createEmployee(kit, room.root, "incoming");
  const hand = vi.spyOn(actors[0], "setHandOccupied");
  const next = traffic.floor.approval[0];
  traffic.send(0, next);
  sync(live);
  expect(h.snapshot()).toBeNull();
  expect(prop.parent).toBe(cradle);
  expect(hand).not.toHaveBeenCalled();
  expect(traffic.members[0].target).toBe(next);
  expect(traffic.members[2].target).toBe(traffic.floor.desks[2]);
});

it.each([true, false])("serializes simultaneous handoffs and rechecks the queued permission (%s)", (allowed) => {
  const { sync, h, tick } = office();
  const second = { ...live.handoffs[0], id: "second", resultId: "report" };
  const cue = live.cues[0];
  if (cue.kind !== "handoff") throw Error("Missing handoff");
  const both = { ...live, handoffs: [...live.handoffs, second],
    cues: [cue, { ...cue, id: second.id, key: "report-v4" }] };
  sync(blank);
  sync(both);
  expect(h.snapshot()?.id).toBe("target");
  sync({ ...both, cues: [], handoffs: [...live.handoffs, { ...second, canOpen: allowed }] });
  for (let i = 0; i < 1100 && h.snapshot()?.id === "target"; i++) tick();
  tick();
  expect(h.snapshot()?.id).toBe(allowed ? "second" : undefined);
  sync(blank);
  expect(h.snapshot()).toBeNull();
});

it.each([false, true])("restores the worn hand props after a handoff (cancel: %s)", cancel => {
  const { h, sync, actors, tick } = office();
  const hands = [actors[0], actors[2]].map((actor, index) => {
    actor.setAppearance({ ...defaultAppearance("carrier"), shape: index ? "chubby" : "mini", hand: "sealed-letter" });
    const slot = actor.root.getObjectByName("wardrobe-hand")!;
    expect(slot.visible).toBe(true);
    expect(slot.children[0]).toBeDefined();
    return slot;
  });
  const worn = hands.map(hand => hand.children[0]);
  sync(blank);
  sync(live);
  const owners = new Set<string>();
  for (let i = 0; i < 1200 && h.snapshot(); i++) {
    tick();
    const owner = h.snapshot()?.owner;
    if (owner !== "from" && owner !== "to") continue;
    owners.add(owner);
    expect(hands[owner === "from" ? 0 : 1].visible).toBe(false);
    if (cancel && owner === "to") sync(blank);
  }
  expect(owners).toEqual(new Set(["from", "to"]));
  expect(h.snapshot()).toBeNull();
  expect(hands.map(hand => hand.visible)).toEqual([true, true]);
  hands.forEach((hand, index) => expect(hand.children[0]).toBe(worn[index]));
});
