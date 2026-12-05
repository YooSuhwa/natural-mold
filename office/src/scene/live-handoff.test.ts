import { Mesh, Vector3 } from "three";
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";
import { createEmployee } from "../characters/moldy/model";
import { bodyDimensions } from "../characters/moldy/shape";
import type { OfficeRoomCollaboration } from "../room-collaboration";
import { ModelKit } from "./model";
import { createRoom } from "./room";
import { createReviewStations } from "./room-review-stations";
import { createLiveHandoff } from "./live-handoff";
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
function office() {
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
    bodyDimensions(idx === 0 ? "mini" : "chubby"),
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
  function sync(data: OfficeRoomCollaboration, ready = true) {
    stations.sync(data);
    h.sync(data, ready);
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
  expect(jump).toBeLessThan(0.28);
  expect(grip).toBeLessThan(0.0001);
  expect(traffic.members[0].target).toBe(traffic.floor.desks[0]);
  expect(traffic.members[2].target).toBe(traffic.floor.desks[2]);
  sync({ ...live, cues: [] });
  sync(live);
  expect(h.snapshot()).toBeNull();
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
