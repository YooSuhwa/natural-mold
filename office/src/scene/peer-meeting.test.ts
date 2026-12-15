import { Mesh, Vector3 } from "three";
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";
import { createEmployee } from "../characters/moldy/model";
import { bodyDimensions, type MoldyShape } from "../characters/moldy/shape";
import type {
  OfficeBoardExchange,
  OfficeCollaborationCue,
} from "../room-collaboration";
import { ModelKit } from "./model";
import { officeFloor } from "./office-floor";
import { createPeerMeeting } from "./peer-meeting";
import { createRoom } from "./room";
import { createRoomCollaborationScene } from "./room-collaboration-scene";
import { OfficeTraffic } from "./traffic";

const staff = ["miso", "nori", "other"];
const asker = staff[0],
  responder = staff[1];
const exchange: OfficeBoardExchange = {
  id: "exchange-1",
  requestId: "request-1",
  assignmentId: "assignment-1",
  taskId: "task-1",
  attemptNo: 1,
  version: 1,
  status: "running",
  messageId: "question-message",
  senderId: asker,
  recipientId: responder,
  state: "asked",
  canOpen: true,
};
const answered: OfficeBoardExchange = {
  ...exchange,
  state: "replied",
  version: 2,
};
const question: OfficeCollaborationCue = {
  kind: "asked",
  key: "asked-1",
  id: exchange.id,
  senderId: asker,
  recipientId: responder,
};
const reply: OfficeCollaborationCue = {
  kind: "replied",
  key: "reply-1",
  id: exchange.id,
  senderId: asker,
  recipientId: responder,
};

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
let cleanup: () => void;
afterEach(() => cleanup?.());

function rehearsal(presenter: MoldyShape = "chubby") {
  const sizes = (["mini", presenter, "normal"] as const).map(bodyDimensions);
  const floor = officeFloor(room);
  const traffic = new OfficeTraffic(
    floor,
    staff.map((id, i) => ({ id, radius: sizes[i].radius })),
  );
  const actors = staff.map((id, i) => {
    const actor = createEmployee(kit, room.root, id);
    const { widthScale, heightScale } = sizes[i];
    actor.root.scale.set(widthScale, heightScale, widthScale);
    actor.root.position.copy(floor.desks[i].use);
    return actor;
  });
  const excluded = new Set<number>();
  const meeting = createPeerMeeting(
    kit,
    room,
    traffic,
    (i) => actors[i],
    (i) => !excluded.has(i),
  );
  cleanup = () => {
    meeting.dispose();
    for (const actor of actors) actor.dispose();
  };
  const send = vi.spyOn(traffic, "send");
  let seconds = 0;
  const dt = 0.04;
  const step = () => {
    seconds += dt;
    traffic.tick(dt);
    actors.forEach((actor, i) => {
      const member = traffic.members[i];
      actor.root.position.copy(member.position);
      actor.root.rotation.y = member.heading;
      actor.update(seconds);
    });
    meeting.tick(dt);
  };
  const until = (ready: () => boolean) => {
    for (let i = 0; i < 1500 && !ready(); i++) step();
    expect(ready(), JSON.stringify(meeting.state())).toBe(true);
  };
  const atHome = (i: number) =>
    traffic.members[i].occupied === floor.desks[i] &&
    traffic.members[i].target === floor.desks[i] &&
    traffic.members[i].phase === "using";
  return {
    actors,
    floor,
    traffic,
    excluded,
    meeting,
    send,
    step,
    until,
    atHome,
  };
}

it.each(["mini", "normal", "tall", "chubby"] as const)(
  "keeps the marker in the %s presenter's hand through the turn and final stroke",
  (shape) => {
    const { meeting, actors, until, step } = rehearsal(shape);
    meeting.sync([exchange], [question], true);
    until(() => meeting.state().active?.phase === "asking");
    meeting.sync([answered], [reply], true);
    until(() => meeting.state().active?.phase === "writing");
    const grip = node("peer-meeting-marker-grip");
    const hand = new Vector3(), pen = new Vector3();
    let samples = 0, worst = 0;
    while (meeting.state().active?.phase === "writing" && samples < 180) {
      worst = Math.max(worst, actors[1].handPoint("right", hand).distanceTo(grip.getWorldPosition(pen)));
      samples++;
      step();
    }
    expect(samples).toBeGreaterThan(60);
    expect(worst).toBeLessThan(0.00001);
  },
);

it("leaves historical, unsynchronized, restricted and off-screen exchanges at the desks", () => {
  const { meeting, send, excluded, atHome } = rehearsal();
  meeting.sync([exchange], [], true);
  meeting.sync([answered], [], true);
  meeting.sync([exchange], [question], false);
  expect(send).not.toHaveBeenCalled();
  const absent = {
    ...exchange,
    id: "offscreen",
    recipientId: "seventh-member",
  };
  meeting.sync(
    [absent],
    [
      {
        ...question,
        id: absent.id,
        key: "missing",
        recipientId: "seventh-member",
      },
    ],
    true,
  );
  excluded.add(1);
  meeting.sync(
    [{ ...exchange, id: "busy" }],
    [{ ...question, id: "busy", key: "busy" }],
    true,
  );
  expect(send).not.toHaveBeenCalled();
  expect(staff.map((_, i) => atHome(i))).toEqual([true, true, true]);
  expect(staff.map((_, i) => meeting.owns(i))).toEqual([false, false, false]);
});

it("starts a verified question when the recipient finishes returning to their desk", () => {
  const { meeting, excluded, step, until, send } = rehearsal();
  excluded.add(1);
  meeting.sync([exchange], [question], true);
  for (let i = 0; i < 20; i++) step();
  expect(send).not.toHaveBeenCalled();
  excluded.delete(1);
  until(() => meeting.state().started === 1);
  meeting.sync([exchange], [question], true);
  expect(meeting.state().started).toBe(1);
  expect(send.mock.calls.map(([slot]) => slot)).toEqual([0, 1]);
});

it("drops a waiting gesture after the current exchange is withdrawn", () => {
  const { meeting, excluded, step, send } = rehearsal();
  excluded.add(1);
  meeting.sync([exchange], [question], true);
  meeting.sync([], [], true);
  excluded.delete(1);
  for (let i = 0; i < 40; i++) step();
  expect(meeting.state().started).toBe(0);
  expect(send).not.toHaveBeenCalled();
});

it.each(["handover", "snapshot", "denied"] as const)(
  "rechecks an unplayed reply across a %s without occupying the board during the gap",
  (gap) => {
    const { meeting, excluded, step, until, send } = rehearsal();
    excluded.add(1);
    meeting.sync([answered], [reply], true);
    expect(meeting.reservesTime(1)).toBe(true);
    meeting.sync([], [], gap === "handover", gap === "snapshot");
    excluded.delete(1);
    for (let i = 0; i < 60; i++) step();
    expect(meeting.reservesTime(1)).toBe(false);
    expect(meeting.state().active).toBeNull();
    expect(send).not.toHaveBeenCalled();

    meeting.sync([{ ...answered, status: "completed" }], [], true);
    if (gap === "denied") {
      step();
      expect(meeting.state().active).toBeNull();
    } else {
      until(() => meeting.state().active?.phase === "writing");
      expect(meeting.state().started).toBe(1);
    }
  },
);

it.each(["canceled", "late", "revoke", "scope lost", "staff changed"] as const)(
  "reclaims only the original pair when %s removes an in-flight question",
  (reason) => {
    const { meeting, traffic, floor, step, until, send, atHome } = rehearsal();
    meeting.sync([exchange], [question], true);
    expect(staff.map((_, i) => meeting.owns(i))).toEqual([true, true, false]);
    const destinations = traffic.members.map((m) => m.target);
    expect(destinations[0]).not.toEqual(floor.desks[0]);
    expect(destinations[1]).not.toEqual(floor.desks[1]);
    expect(destinations[0].id).not.toBe(destinations[1].id);
    for (let i = 0; i < 18; i++) step();
    if (reason === "staff changed") {
      traffic.setOccupant(1, { id: "replacement", radius: 0.55 });
      send.mockClear();
      meeting.sync([exchange], [], true);
    } else if (reason === "revoke" || reason === "scope lost") {
      meeting.sync(
        reason === "revoke" ? [] : [exchange],
        [],
        reason !== "scope lost",
      );
    } else {
      meeting.sync([{ ...exchange, state: reason }], [], true);
    }
    step();
    expect(staff.map((_, i) => meeting.owns(i))).toEqual([false, false, false]);
    expect(send.mock.calls.map(([i]) => i)).not.toContain(2);
    if (reason === "staff changed")
      expect(send.mock.calls.map(([i]) => i)).not.toContain(1);
    until(() => atHome(0) && atHome(1));
    expect(atHome(2)).toBe(true);
  },
);

function node(name: string) {
  const object = room.root.getObjectByName(name);
  if (!object) throw Error("Missing scene object " + name);
  return object;
}
function rendered(object: ReturnType<typeof node>) {
  let shown = true;
  object.traverseAncestors((parent) => {
    shown &&= parent.visible;
  });
  return shown && object.visible;
}

it("shows the question and draws the answer once with the two real employees", () => {
  const { meeting, actors, floor, traffic, until, step, send, atHome } =
    rehearsal();
  meeting.sync([exchange], [question], true);
  const session = meeting.state().active;
  expect(session).toMatchObject({
    kind: "asked",
    phase: "walking",
    senderSlot: 0,
    recipientSlot: 1,
  });
  expect(meeting.state().started).toBe(1);
  expect(traffic.members[2].target).toBe(floor.desks[2]);
  until(() => meeting.state().active?.phase === "asking");
  expect(
    traffic.members
      .slice(0, 2)
      .every((m) => m.phase === "using" && m.occupied === m.target),
  ).toBe(true);
  until(() => (meeting.state().active?.seconds ?? 0) > 1.2);
  const raisedHand = actors[0].handPoint("left", new Vector3());
  expect(raisedHand.y).toBeGreaterThan(
    actors[0].bodyPoint(new Vector3(0, 0.6, 0)).y,
  );
  const towardQuestioner = actors[0].root.position
    .clone()
    .sub(actors[1].root.position);
  const facing = actors[1]
    .bodyPoint(new Vector3(0, 0, 1))
    .sub(actors[1].bodyPoint(new Vector3()));
  towardQuestioner.y = facing.y = 0;
  expect(towardQuestioner.normalize().dot(facing.normalize())).toBeGreaterThan(
    0.95,
  );
  expect(traffic.members[0].occupied!.id).toMatch(/^meeting-/);
  expect(traffic.members[1].occupied).toBe(floor.presenter);
  const started = meeting.state().started;
  const asksAt = meeting.state().active!.seconds;
  meeting.sync([exchange], [question], true);
  expect(meeting.state().started).toBe(started);
  expect(meeting.state().active?.seconds).toBe(asksAt);
  until(() => meeting.state().active === null);
  meeting.sync([exchange], [question], true);
  expect(meeting.state().active).toBeNull();
  until(() => atHome(0) && atHome(1));

  meeting.sync([answered], [reply], true);
  until(() => meeting.state().active?.phase === "writing");
  const marker = node("peer-meeting-marker");
  const tip = node("peer-meeting-marker-tip");
  const grip = node("peer-meeting-marker-grip");
  const ink = node("peer-meeting-wet-ink");
  const face = node("peer-meeting-board-face");
  if (!(ink instanceof Mesh) || !(face instanceof Mesh))
    throw Error("Missing board geometry");
  const stroke = ink.parent!.children.find(
    (part) =>
      part !== ink && part instanceof Mesh && part.material === ink.material,
  );
  if (!(stroke instanceof Mesh)) throw Error("Missing ink stroke");
  face.geometry.computeBoundingBox();
  const bounds = face.geometry.boundingBox!;
  const markerMeshes = marker.children.filter((part) => part instanceof Mesh);
  const tipPositions: Vector3[] = [];
  let tracedFrames = 0;
  const hand = new Vector3(),
    pos = new Vector3();
  for (let i = 0; i < 180 && meeting.state().active?.phase === "writing"; i++) {
    if (rendered(marker)) {
      const tipWorld = tip.getWorldPosition(new Vector3());
      tipPositions.push(tipWorld);
      const gripWorld = grip.getWorldPosition(new Vector3());
      expect(
        actors[1].handPoint("right", hand).distanceTo(gripWorld),
      ).toBeLessThan(0.00001);
      expect(
        Math.min(
          ...markerMeshes.map((mesh) => distanceToGeometry(mesh, tipWorld)),
        ),
      ).toBeLessThan(0.00001);
      expect(
        markerMeshes.some((mesh) => {
          mesh.geometry.computeBoundingBox();
          return mesh.geometry.boundingBox!.containsPoint(
            mesh.worldToLocal(pos.copy(gripWorld)),
          );
        }),
      ).toBe(true);
      const local = face.worldToLocal(pos.copy(tipWorld));
      expect(bounds.distanceToPoint(local)).toBeLessThan(0.00001);
      expect(Math.abs(local.z - bounds.max.z)).toBeLessThan(0.00001);
      if (rendered(stroke) && stroke.geometry.drawRange.count > 0) {
        const { start, count } = stroke.geometry.drawRange;
        const edgeCenter = drawnVertex(
          stroke,
          start + count - 2,
          new Vector3(),
        ).lerp(drawnVertex(stroke, start + count - 1, pos), 0.5);
        expect(edgeCenter.distanceTo(tipWorld)).toBeLessThan(0.00001);
        expect(ink.getWorldPosition(pos).distanceTo(tipWorld)).toBeLessThan(
          0.00001,
        );
        tracedFrames++;
      }
    }
    step();
  }
  expect(tipPositions.length).toBeGreaterThan(8);
  expect(tracedFrames).toBeGreaterThan(8);
  expect(
    Math.max(...tipPositions.map((p) => p.distanceTo(tipPositions[0]))),
  ).toBeGreaterThan(0.12);
  until(() => meeting.state().active === null);
  const completed = meeting.state().started;
  meeting.sync([answered], [reply, reply], true);
  expect(meeting.state()).toMatchObject({ active: null, started: completed });
  expect(rendered(marker)).toBe(false);
  until(() => atHome(0) && atHome(1));
  expect(atHome(2)).toBe(true);
  expect(send.mock.calls.map(([i]) => i)).not.toContain(2);
});

function distanceToGeometry(mesh: Mesh, target: Vector3) {
  const geometry = mesh.geometry;
  const attr = geometry.getAttribute("position");
  const count = geometry.index?.count ?? attr.count;
  const { start, count: drawn } = geometry.drawRange;
  const vertex = new Vector3();
  let closest = Infinity;
  for (let i = start; i < Math.min(count, start + drawn); i++) {
    closest = Math.min(
      closest,
      drawnVertex(mesh, i, vertex).distanceTo(target),
    );
  }
  return closest;
}

function drawnVertex(mesh: Mesh, drawIndex: number, out: Vector3) {
  const geometry = mesh.geometry;
  const index = geometry.index?.getX(drawIndex) ?? drawIndex;
  return mesh.localToWorld(
    out.fromBufferAttribute(geometry.getAttribute("position"), index),
  );
}

it("keeps the same seats for a response arriving after the opening gesture", () => {
  const { meeting, send, floor, until, atHome } = rehearsal();
  meeting.sync([exchange], [question], true);
  until(() => meeting.state().active?.phase === "asking");
  until(() => (meeting.state().active?.seconds ?? 0) > 8);
  expect(meeting.state().active?.phase).toBe("asking");
  expect(rendered(node("peer-meeting-marker"))).toBe(false);
  meeting.sync([answered], [reply], true);
  until(() => meeting.state().active?.phase === "writing");
  expect(send.mock.calls.some(([slot, place]) => place === floor.desks[slot])).toBe(false);
  until(() => atHome(0) && atHome(1));
  expect(meeting.state().started).toBe(2);
});

it.each(["snapshot", "motion disabled", "scope lost"] as const)(
  "brings an interrupted reply back through the scene only for a verified snapshot (%s)",
  (reason) => {
    const traffic = new OfficeTraffic(
      officeFloor(room),
      staff.map((id) => ({ id, radius: 0.55 })),
    );
    const actors = staff.map((id) => createEmployee(kit, room.root, id));
    const scene = createRoomCollaborationScene(
      kit, room, traffic, (i) => actors[i], () => "idle", () => [],
      () => false, () => {},
    );
    cleanup = () => {
      scene.dispose();
      for (const actor of actors) actor.dispose();
    };
    const projection = {
      approvals: { items: [], total: 0, complete: true },
      handoffs: [], publications: [], board: [answered], cues: [],
    };
    scene.sync({ ...projection, board: [] }, true, false, false);
    scene.sync({ ...projection, cues: [reply] }, true, false, false);
    expect(scene.meetingState().active?.phase).toBe("walking");
    scene.sync(undefined, false, reason !== "scope lost", reason === "motion disabled");
    expect(scene.meetingState().active).toBeNull();
    expect(scene.blocksLeisure(1)).toBe(false);
    scene.sync(projection, true, false, false);
    scene.tick(0.04, 200, false);
    expect(scene.meetingState().active?.phase).toBe(reason === "snapshot" ? "walking" : undefined);
  },
);

it.each(["walking", "asking"] as const)(
  "finishes an authorized but unshown reply after a snapshot while %s",
  (phase) => {
    const { meeting, until, atHome, step } = rehearsal();
    meeting.sync([exchange], [question], true);
    until(() => meeting.state().active?.phase === phase);
    meeting.sync([answered], [reply], true);
    meeting.sync([], [], false, true);
    expect(meeting.state().active).toBeNull();
    expect(meeting.reservesTime(0)).toBe(false);
    expect(meeting.reservesTime(1)).toBe(false);
    for (let i = 0; i < 32; i++) step();
    const completed = { ...answered, status: "completed", version: 4 } as const;
    meeting.sync([completed], [], true);
    until(() => meeting.state().active?.phase === "writing");
    expect(meeting.state().started).toBe(2);
    until(() => atHome(0) && atHome(1));
    meeting.sync([completed], [reply], true);
    step();
    expect(meeting.state().active).toBeNull();
    expect(meeting.state().started).toBe(2);
  },
);

it.each([
  ["revoked", { canOpen: false }],
  ["different assignment", { assignmentId: "another" }],
  ["different attempt", { attemptNo: 2 }],
  ["other employee", { senderId: staff[2] }],
  ["stale", { version: 1 }],
  ["late", { state: "late" }],
  ["withdrawn", { status: "canceled" }],
] as const)("does not resume the whiteboard with a %s reply", (_, change) => {
  const { meeting, step } = rehearsal();
  meeting.sync([exchange], [question], true);
  meeting.sync([answered], [reply], true);
  meeting.sync([], [], false, true);
  meeting.sync([{ ...answered, ...change }], [], true);
  step();
  meeting.sync([answered], [], true);
  step();
  expect(meeting.state().active).toBeNull();
  expect(meeting.reservesTime(1)).toBe(false);
});

it.each(["denied", "timeout", "unconfirmed"] as const)(
  "leaves the board idle after %s even if history later includes a reply",
  (reason) => {
    const { meeting, step } = rehearsal();
    meeting.sync([exchange], [question], true);
    meeting.sync([answered], reason === "unconfirmed" ? [] : [reply], true);
    meeting.sync([], [], false, reason !== "denied");
    if (reason === "timeout") for (let i = 0; i < 320; i++) step();
    meeting.sync([answered], [], true);
    step();
    expect(meeting.state().active).toBeNull();
    expect(meeting.reservesTime(1)).toBe(false);
  },
);

it("waits in place if the live reply row arrives before its verified animation cue", () => {
  const { meeting, send, floor, until } = rehearsal();
  meeting.sync([exchange], [question], true);
  until(() => meeting.state().active?.phase === "asking");
  until(() => (meeting.state().active?.seconds ?? 0) > 4);
  meeting.sync([answered], [], true);
  until(() => (meeting.state().active?.seconds ?? Infinity) > 5);
  expect(meeting.state().active?.phase).toBe("asking");
  meeting.sync([{ ...answered, status: "completed", version: 3 }], [reply], true);
  until(() => meeting.state().active?.phase === "writing");
  expect(send.mock.calls.some(([slot, place]) => place === floor.desks[slot])).toBe(false);
});

it("releases both participants during the wait if the exchange is no longer readable", () => {
  const { meeting, until, atHome } = rehearsal();
  meeting.sync([exchange], [question], true);
  until(() => meeting.state().active?.phase === "asking");
  until(() => (meeting.state().active?.seconds ?? 0) > 5);
  meeting.sync([{ ...exchange, canOpen: false }], [], true);
  expect(meeting.state().active).toBeNull();
  until(() => atHome(0) && atHome(1));
});

it("holds an early reply until the pair has asked, and returns the seats once", () => {
  const { meeting, traffic, send, floor, until, atHome } = rehearsal();
  meeting.sync([exchange], [question], true);
  meeting.sync([answered], [reply], true);
  until(() => meeting.state().active?.phase === "asking");
  until(() => meeting.state().active?.phase === "writing");
  expect(traffic.members[0].target.id).toMatch(/^meeting-/);
  expect(traffic.members[1].target).toBe(floor.presenter);
  until(() => meeting.state().active === null);
  until(() => atHome(0) && atHome(1));
  for (const i of [0, 1]) {
    expect(
      send.mock.calls.filter(
        ([slot, place]) => slot === i && place === floor.desks[i],
      ),
    ).toHaveLength(1);
  }
  expect(atHome(2)).toBe(true);
});

it("clears live ink, marker, hands and both reservations when access changes during writing", () => {
  const { meeting, actors, until, atHome, step } = rehearsal();
  meeting.sync([answered], [reply], true);
  until(
    () =>
      meeting.state().active?.phase === "writing" &&
      rendered(node("peer-meeting-marker")) &&
      rendered(node("peer-meeting-wet-ink")),
  );
  const decoration = actors[1].root.getObjectByName("wardrobe-hand")!;
  expect(decoration.visible).toBe(false);
  meeting.sync([], [], false);
  step();
  expect(meeting.owns(0) || meeting.owns(1)).toBe(false);
  expect(rendered(node("peer-meeting-marker"))).toBe(false);
  expect(rendered(node("peer-meeting-wet-ink"))).toBe(false);
  expect(decoration.visible).toBe(true);
  until(() => atHome(0) && atHome(1));
});

it("keeps new work in control when a participant's target changes mid-route", () => {
  const { meeting, floor, traffic, step, until, atHome } = rehearsal();
  meeting.sync([exchange], [question], true);
  step();
  traffic.send(1, floor.approval[0]);
  step();
  expect(meeting.state().active).toBeNull();
  expect(traffic.members[1].target).toBe(floor.approval[0]);
  until(() => atHome(0) && traffic.members[1].occupied === floor.approval[0]);
  expect(atHome(2)).toBe(true);
});

it.each([false, true])(
  "handles a live reply during the return to desks, with competing work %s",
  (busy) => {
    const { meeting, traffic, excluded, step, until, atHome } = rehearsal();
    meeting.sync([exchange], [question], true);
    until(() => meeting.state().active?.phase === "asking");
    until(() => meeting.state().active === null);
    until(() => traffic.members.some((m) => m.phase === "walking"));
    meeting.sync([answered], [reply], true);
    expect(meeting.state()).toMatchObject({ active: null, started: 1 });
    if (busy) {
      excluded.add(1);
      step();
      until(() => atHome(0) && atHome(1));
      excluded.delete(1);
      meeting.sync([answered], [reply], true);
      step();
      expect(meeting.state()).toMatchObject({ active: null, started: 1 });
    } else {
      until(() => meeting.state().active?.phase === "writing");
      expect(meeting.state().started).toBe(2);
      until(() => meeting.state().active === null && atHome(0) && atHome(1));
    }
    expect(atHome(2)).toBe(true);
  },
);

it.each(["canceled", "failed", "rejected"] as const)(
  "releases both employees when the parent is %s after a verified reply",
  (status) => {
    const { meeting, traffic, floor, until, atHome } = rehearsal();
    meeting.sync([answered], [reply], true);
    until(() => meeting.state().active?.phase === "writing");
    const terminal = { ...answered, status };
    meeting.sync([terminal], [question, reply], true);
    expect(meeting.state().active).toBeNull();
    expect(meeting.owns(0)).toBe(false);
    expect(meeting.owns(1)).toBe(false);
    expect(traffic.members[0].target).toBe(floor.desks[0]);
    expect(traffic.members[1].target).toBe(floor.desks[1]);
    let selectable = false;
    room.whiteboard.group.traverse((mesh) => {
      const pick = mesh.userData.officeRoomObject;
      if (pick?.kind === "board" && pick.id === exchange.id) selectable = true;
    });
    expect(selectable).toBe(true);
    until(() => atHome(0) && atHome(1));
    expect(meeting.state().started).toBe(1);
  },
);
