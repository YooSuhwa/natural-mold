import { Object3D, Quaternion, Vector3 } from "three";
import type {
  OfficeRoomCollaboration,
  OfficeHandoff,
} from "../room-collaboration";
import type { createEmployee } from "../characters/moldy/model";
import type { OfficeTraffic } from "./traffic";
import type { createRoom } from "./room";
import type { Place } from "./office-floor";
import { clearPath } from "./navigation";

type Actor = Pick<
  ReturnType<typeof createEmployee>,
  "root" | "bodyPoint" | "handPoint" | "reach" | "setHandOccupied" | "setLeisurePose"
>;
type Shelf = {
  envelope: (id: string) => Object3D | null;
  returnEnvelope: (id: string) => void;
  position: (kind: "handoff", id: string) => Vector3 | null;
};
type Phase = "approach" | "collect" | "offer" | "receive" | "return" | "file";
type Partner = { slot: number; id: string; actor: Actor; place: Place };
type Transfer = {
  key: string;
  row: OfficeHandoff;
  envelope: Object3D;
  from: Partner;
  to: Partner;
  phase: Phase;
  time: number;
  total: number;
  owner: "shelf" | "from" | "to";
  gripError: number | null;
  lastPosition: Vector3;
  orientation: Quaternion;
};

function standing(id: string, use: Vector3, lookAt: Vector3): Place {
  return { id, use, approach: use, lookAt };
}

function smooth(t: number) {
  const u = Math.min(1, Math.max(0, t));
  return u * u * (3 - 2 * u);
}

function inProgress(row: OfficeHandoff) {
  return (
    row.status === "queued" ||
    row.status === "running" ||
    row.status === "waiting"
  );
}

function revision(row: OfficeHandoff) {
  return row.resultId + "/" + row.resultVersion;
}

function visible(actor: Actor | null | undefined, id: string): actor is Actor {
  return (
    !!actor?.root.visible &&
    !!actor.root.parent &&
    actor.root.userData.employeeId === id
  );
}

/** Two verified colleagues meet at the shelf. The shelf owns the authorized, clickable prop throughout. */
export function createLiveHandoff(
  room: Pick<ReturnType<typeof createRoom>, "bookcase">,
  traffic: OfficeTraffic,
  actorAt: (slot: number) => Actor | null | undefined,
  canJoin: (slot: number, row: OfficeHandoff) => boolean,
  shelf: Shelf,
) {
  let active: Transfer | null = null;
  let armed = false;
  const seen = new Map<string, Set<string>>();
  const localGrip = new Vector3();
  const grip = new Vector3();
  const parentOrientation = new Quaternion();

  function sameActor(p: Partner) {
    const member = traffic.members[p.slot];
    return (
      member?.active &&
      member.id === p.id &&
      actorAt(p.slot) === p.actor &&
      p.actor.root.userData.employeeId === p.id
    );
  }

  function available(run: Transfer, row: OfficeHandoff) {
    const returning = run.phase === "return" || run.phase === "file";
    return (
      sameActor(run.from) &&
      sameActor(run.to) &&
      visible(run.from.actor, run.from.id) &&
      visible(run.to.actor, run.to.id) &&
      canJoin(run.from.slot, row) &&
      canJoin(run.to.slot, row) &&
      traffic.members[run.from.slot].target ===
        (returning ? traffic.floor.desks[run.from.slot] : run.from.place) &&
      traffic.members[run.to.slot].target ===
        (returning ? run.from.place : run.to.place) &&
      !!run.envelope.parent &&
      shelf.envelope(row.id) === run.envelope
    );
  }

  function finish() {
    const run = active;
    if (!run) return;
    active = null;
    if (shelf.envelope(run.row.id) === run.envelope)
      shelf.returnEnvelope(run.row.id);
    for (const p of [run.from, run.to]) {
      if (!sameActor(p)) continue;
      p.actor.setLeisurePose(0, 0, 0, 0);
      p.actor.reach(null, null);
      p.actor.setHandOccupied(false);
      const member = traffic.members[p.slot];
      if (member.target === run.from.place || member.target === run.to.place)
        traffic.send(p.slot, traffic.floor.desks[p.slot]);
    }
  }

  function begin(
    key: string,
    row: OfficeHandoff,
    fromId: string,
    toId: string,
  ) {
    if (
      fromId === toId ||
      fromId !== row.fromId ||
      toId !== row.toId ||
      !row.canOpen ||
      !inProgress(row)
    )
      return;
    const slot = (id: string) =>
      traffic.members.findIndex((m) => m.active && m.id === id);
    const a = slot(fromId),
      b = slot(toId);
    if (a < 0 || b < 0 || !canJoin(a, row) || !canJoin(b, row)) return;
    const from = actorAt(a),
      to = actorAt(b),
      envelope = shelf.envelope(row.id);
    const dock = shelf.position("handoff", row.id);
    if (!visible(from, fromId) || !visible(to, toId) || !envelope || !dock)
      return;

    // Two standing places use the furniture's real approach rather than a desk-relative offset.
    const near = room.bookcase.point("approach");
    near.x = dock.x;
    const spacing =
      traffic.members[a].radius + traffic.members[b].radius + 0.16;
    const waiting = [1, -1]
      .map((side) => near.clone().add(new Vector3(side * spacing, 0, 0)))
      .find(
        (p) =>
          p.x > traffic.floor.limits.left &&
          p.x < traffic.floor.limits.right &&
          clearPath(p, p, traffic.members[b].radius, traffic.floor.boxes),
      );
    if (
      !waiting ||
      !clearPath(
        near,
        near,
        Math.max(traffic.members[a].radius, traffic.members[b].radius),
        traffic.floor.boxes,
      )
    )
      return;
    const giver = {
      slot: a,
      id: fromId,
      actor: from,
      place: standing("handoff-pickup", near, dock),
    };
    const receiver = {
      slot: b,
      id: toId,
      actor: to,
      place: standing("handoff-receive", waiting, near),
    };
    active = {
      key,
      row,
      envelope,
      from: giver,
      to: receiver,
      phase: "approach",
      time: 0,
      total: 0,
      owner: "shelf",
      gripError: null,
      lastPosition: dock.clone(),
      orientation: envelope.getWorldQuaternion(new Quaternion()),
    };
    traffic.send(a, giver.place);
    traffic.send(b, receiver.place);
  }

  function sync(data: OfficeRoomCollaboration | undefined, ready: boolean) {
    if (!ready || !data) {
      finish();
      armed = false;
      seen.clear();
      return;
    }
    const rows = new Map(data.handoffs.map((row) => [row.id, row]));
    if (active) {
      const row = rows.get(active.row.id);
      if (
        !row?.canOpen ||
        !inProgress(row) ||
        !available(active, row) ||
        row.fromId !== active.from.id ||
        row.toId !== active.to.id ||
        row.resultId !== active.row.resultId ||
        row.resultVersion !== active.row.resultVersion
      )
        finish();
      else active.row = row;
    }
    for (const id of seen.keys()) if (!rows.has(id)) seen.delete(id);
    for (const row of rows.values()) {
      const history = seen.get(row.id) ?? new Set<string>();
      if (!armed || !inProgress(row)) history.add("pin:" + revision(row));
      seen.set(row.id, history);
    }
    for (const cue of data.cues) {
      if (cue.kind !== "handoff") continue;
      const row = rows.get(cue.id);
      if (!row) continue;
      const history = seen.get(row.id)!;
      const pin = "pin:" + revision(row),
        event = "event:" + cue.key;
      const handled = history.has(pin) || history.has(event);
      history.add(event);
      if (handled) continue;
      history.add(pin);
      if (armed && !active) begin(cue.key, row, cue.fromId, cue.toId);
    }
    armed = true;
  }

  function arrive(p: Partner, place: Place) {
    const m = traffic.members[p.slot];
    return m.phase === "using" && m.occupied === place;
  }

  function face(p: Partner, point: Vector3) {
    const root = p.actor.root;
    const yaw = Math.atan2(
      point.x - root.position.x,
      point.z - root.position.z,
    );
    traffic.members[p.slot].heading = yaw;
    root.rotation.y = yaw;
  }

  function advance(run: Transfer, phase: Phase) {
    run.phase = phase;
    run.time = 0;
  }

  function hold(run: Transfer, owner: "from" | "to") {
    // Reparent the existing shelf mesh in world space. Never manufacture a second envelope.
    run[owner].actor.root.attach(run.envelope);
    run.owner = owner;
    run[owner].actor.setHandOccupied(true);
  }

  function moveProp(run: Transfer, target: Vector3, dt: number) {
    const parent = run.envelope.parent;
    const offset = target
      .clone()
      .sub(run.lastPosition)
      .clampLength(0, dt * 4.8);
    run.lastPosition.add(offset);
    if (parent) {
      run.envelope.position.copy(parent.worldToLocal(run.lastPosition.clone()));
      parent.getWorldQuaternion(parentOrientation);
      run.envelope.quaternion
        .copy(parentOrientation.invert())
        .multiply(run.orientation);
    }
  }

  function pose(run: Transfer, side: "from" | "to", amount = 1) {
    const actor = run[side].actor;
    const right = side === "from";
    const tip = run.envelope.localToWorld(
      localGrip.set(right ? -0.21 : 0.21, 0, 0.012),
    );
    if (run.phase !== "return") {
      actor.setLeisurePose(0.12 * amount, 0, 0, 0, 0.17 * amount);
    } else actor.setLeisurePose(0, 0, 0, 0);
    if (amount < 1) {
      const rest = actor.bodyPoint(
        new Vector3(right ? 0.60 : -0.60, 0.24, 0.19),
      );
      tip.lerp(rest, 1 - smooth(amount));
    }
    actor.reach(right ? null : tip, right ? tip : null, "contact");
    if (amount >= 1) {
      const error = actor
        .handPoint(right ? "right" : "left", grip)
        .distanceTo(tip);
      run.gripError = Math.max(run.gripError ?? 0, error);
    }
  }

  function tick(dt: number) {
    const r = active;
    if (!r) return;
    if (!available(r, r.row)) {
      finish();
      return;
    }
    const dock = shelf.position("handoff", r.row.id);
    if (!dock) {
      finish();
      return;
    }
    r.time += dt;
    r.total += dt;
    // A blocked aisle must eventually relinquish both participants and the prop.
    if (r.total > 32) {
      finish();
      return;
    }
    if (r.phase === "approach") {
      if (arrive(r.from, r.from.place) && arrive(r.to, r.to.place)) {
        face(r.from, dock);
        face(r.to, r.from.actor.root.position);
        r.from.actor.setHandOccupied(true);
        advance(r, "collect");
      }
      return;
    }
    const midpoint = r.from.place.use.clone().lerp(r.to.place.use, 0.5);
    const carry = r.to.actor.bodyPoint(new Vector3(-0.36, 0.52, 0.48));
    midpoint.y =
      (r.from.actor.bodyPoint(new Vector3(0, 0.58, 0)).y + carry.y) / 2;
    if (r.phase === "collect") {
      face(r.from, dock);
      pose(r, "from", Math.min(1, r.time / 0.4));
      if (r.time >= 0.48) {
        hold(r, "from");
        advance(r, "offer");
      }
    } else if (r.phase === "offer") {
      face(r.from, r.lastPosition);
      moveProp(r, dock.clone().lerp(midpoint, smooth(r.time / 0.8)), dt);
      pose(r, "from");
      r.to.actor.setHandOccupied(true);
      pose(r, "to", Math.min(1, r.time / 0.8));
      if (r.time >= 1) {
        hold(r, "to");
        advance(r, "receive");
      }
    } else if (r.phase === "receive") {
      moveProp(r, midpoint.lerp(carry, smooth(r.time / 0.55)), dt);
      pose(r, "to");
      pose(r, "from", Math.max(0, 1 - r.time / 0.4));
      if (r.time >= 0.65) {
        r.from.actor.setLeisurePose(0, 0, 0, 0);
        r.from.actor.reach(null, null);
        r.from.actor.setHandOccupied(false);
        traffic.send(r.from.slot, traffic.floor.desks[r.from.slot]);
        traffic.send(r.to.slot, r.from.place);
        advance(r, "return");
      }
    } else if (r.phase === "return") {
      if (arrive(r.to, r.from.place)) {
        face(r.to, dock);
        r.to.actor.bodyPoint(carry.set(-0.36, 0.52, 0.48));
        advance(r, "file");
      }
      moveProp(r, carry, dt);
      pose(r, "to");
    } else {
      moveProp(r, carry.lerp(dock, smooth(r.time / 0.65)), dt);
      pose(r, "to");
      if (r.time >= 0.72 && r.lastPosition.distanceToSquared(dock) < 0.0001)
        finish();
    }
  }

  return {
    sync,
    tick,
    owns(slot: number) {
      return !!active && (slot === active.from.slot || slot === active.to.slot);
    },
    snapshot() {
      return active
        ? {
            key: active.key,
            id: active.row.id,
            phase: active.phase,
            fromSlot: active.from.slot,
            toSlot: active.to.slot,
            owner: active.owner,
            gripError: active.gripError,
            envelopeUuid: active.envelope.uuid,
          }
        : null;
    },
    dispose() {
      finish();
      seen.clear();
      armed = false;
    },
  };
}
