import { REST_PALM } from "../characters/moldy/jelly-hand";
import { Object3D, Quaternion, Vector3 } from "three";
import type {
  OfficeRoomCollaboration,
  OfficeHandoff,
} from "../room-collaboration";
import { mannerFor } from "../manner";
import type { createEmployee } from "../characters/moldy/model";
import type { OfficeTraffic } from "./traffic";
import type { createRoom } from "./room";
import type { Place } from "./office-floor";
import { clearPath } from "./navigation";

type Actor = Pick<
  ReturnType<typeof createEmployee>,
  "root" | "bodyPoint" | "handPoint" | "reach" | "setHandOccupied" | "setLeisurePose" | "setExpression" | "lookAtPoint" | "swaySprout"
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
  direction: number;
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

export function createLiveHandoff(
  room: Pick<ReturnType<typeof createRoom>, "bookcase"> &
    Partial<Pick<ReturnType<typeof createRoom>, "workstations">>,
  traffic: OfficeTraffic,
  actorAt: (slot: number) => Actor | null | undefined,
  canJoin: (slot: number, row: OfficeHandoff) => boolean,
  shelf: Shelf,
) {
  let active: Transfer | null = null;
  let armed = false;
  const pending = new Map<string, { key: string; row: OfficeHandoff }>();
  const seen = new Map<string, Set<string>>();
  const localGrip = new Vector3();
  const grip = new Vector3();
  const parentOrientation = new Quaternion();

  const receipts = new Map<number, {
    person: Partner; row: OfficeHandoff; folder: Object3D; seconds: number;
  }>();
  function clearReceipt(slot: number) {
    const receipt = receipts.get(slot);
    if (receipt) receipt.folder.visible = false;
    receipts.delete(slot);
  }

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
      p.actor.setExpression("neutral");
      p.actor.lookAtPoint(null);
      p.actor.swaySprout(0);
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

    const near = room.bookcase.point("approach");
    near.x = dock.x;
    const spacing =
      traffic.members[a].radius + traffic.members[b].radius + 0.45;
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
      direction: Math.sign(waiting.x - near.x),
      orientation: envelope.getWorldQuaternion(new Quaternion()),
    };
    traffic.send(a, giver.place);
    traffic.send(b, receiver.place);
  }

  function sync(data: OfficeRoomCollaboration | undefined, ready: boolean) {
    if (!ready || !data) {
      finish();
      armed = false;
      for (const slot of receipts.keys()) clearReceipt(slot);
      pending.clear();
      seen.clear();
      return;
    }
    const rows = new Map(data.handoffs.map((row) => [row.id, row]));
    for (const [slot, receipt] of receipts) {
      const row = rows.get(receipt.row.id);
      if (!row?.canOpen || !inProgress(row) || row.toId !== receipt.person.id ||
        row.fromId !== receipt.row.fromId || revision(row) !== revision(receipt.row))
        clearReceipt(slot);
    }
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
    for (const [id, queued] of pending) {
      const row = rows.get(id);
      if (!row?.canOpen || !inProgress(row) || revision(row) !== revision(queued.row)
        || row.fromId !== queued.row.fromId || row.toId !== queued.row.toId)
        pending.delete(id);
      else queued.row = row;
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
      if (armed && row.canOpen && inProgress(row) && row.fromId === cue.fromId && row.toId === cue.toId) {
        pending.set(row.id, { key: cue.key, row });
      }
    }
    armed = true;
    startNext();
  }

  function startNext() {
    for (const [id, { key, row }] of pending) {
      if (active) break;
      pending.delete(id);
      if (row.fromId && row.toId) begin(key, row, row.fromId, row.toId);
    }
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
    const right = (side === "from") === (run.direction > 0);
    const cradle = side !== "to" ? 0 : run.phase === "receive"
      ? smooth((run.time - 0.27) / 0.82) : run.phase === "return" ? 1
      : run.phase === "file" ? 1 - smooth(run.time / 0.45) : 0;
    const tip = run.envelope.localToWorld(
      localGrip.set((right ? -1 : 1) * (0.21 - 0.45 * cradle), -0.13 * Math.sin(cradle * Math.PI) - 0.056 * cradle, 0.012),
    );
    actor.lookAtPoint(tip);
    let lean = 0;
    if (run.phase === "collect") lean = amount;
    if (run.phase === "offer" && side === "from") lean = 1 - smooth(run.time / 0.85);
    if (run.phase === "file") lean = smooth((run.time - 0.84) / 0.68);
    const nod = side === "to" && run.phase === "offer"
      ? Math.sin(Math.PI * smooth((run.time - 1.45) / 0.47)) : 0;
    actor.setLeisurePose(0.065 * nod, 0, 0, 0, lean * 0.15);
    if (amount < 1) {
      const rest = actor.bodyPoint(
        new Vector3(right ? REST_PALM.x : -REST_PALM.x, REST_PALM.y, REST_PALM.z),
      );
      tip.lerp(rest, 1 - smooth(amount));
    }
    const support = cradle ? actor.bodyPoint(new Vector3(right ? -REST_PALM.x : REST_PALM.x, REST_PALM.y, REST_PALM.z))
      .lerp(run.envelope.localToWorld(new Vector3(right ? -0.24 : 0.24, -0.06, 0.012)), cradle) : null;
    actor.reach(right ? support : tip, right ? tip : support, amount === 1 ? "contact" : undefined);
    if (amount >= 1) {
      if (support && cradle === 1) {
        const supportError = actor.handPoint(right ? "left" : "right", grip).distanceTo(support);
        run.gripError = Math.max(run.gripError ?? 0, supportError);
      }
      const error = actor
        .handPoint(right ? "right" : "left", grip)
        .distanceTo(tip);
      run.gripError = Math.max(run.gripError ?? 0, error);
    }
  }

  function tick(dt: number) {
    for (const [slot, receipt] of receipts) {
      const desk = traffic.floor.desks[slot];
      if (!sameActor(receipt.person) || traffic.members[slot].target !== desk) {
        clearReceipt(slot);
      } else if (arrive(receipt.person, desk)) {
        receipt.seconds += dt;
        receipt.folder.visible = true;
        receipt.folder.rotation.z = 1.18 * Math.sin(Math.PI * smooth(receipt.seconds / 2.3));
        if (receipt.seconds >= 2.3) clearReceipt(slot);
      }
    }
    if (!active && pending.size) startNext();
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
    const sender = r.from.actor, receiver = r.to.actor;
    const a = sender.root, b = receiver.root;
    const dir = r.direction;
    const pivot = r.from.place.use.clone();
    pivot.x += dir * (traffic.members[r.from.slot].radius + 0.225);
    pivot.y += (a.scale.y + b.scale.y) * 0.192;
    pivot.z += Math.min(a.scale.x, b.scale.x) * 0.495;
    function turn(p: Partner, yaw: number) {
      traffic.members[p.slot].heading = p.actor.root.rotation.y = yaw;
    }
    // Carry the same sealed envelope around the outside of each body.
    // A straight line from the shelf to the shared grip cuts through the torso.
    function arc(root: Object3D, angle: number, height: number, radius: number) {
      return root.position.clone().add(new Vector3(
        Math.sin(angle) * radius, height, Math.cos(angle) * radius,
      ));
    }
    const carryAngle = 0.20;
    const carry = arc(b, -dir * carryAngle, b.scale.y * 0.37, b.scale.x * 0.643);
    if (r.phase === "collect") {
      face(r.from, dock);
      turn(r.to, -dir * (Math.PI / 2 - 0.95 * smooth(r.time / 0.48)));
      sender.setExpression("focus");
      pose(r, "from", Math.min(1, r.time / 0.4));
      if (r.time >= 0.48) {
        hold(r, "from");
        advance(r, "offer");
      }
    } else if (r.phase === "offer") {
      const give = smooth(r.time / 1.4);
      const angle = Math.atan2(Math.abs(pivot.x - a.position.x), pivot.z - a.position.z);
      const radius = Math.hypot(pivot.x - a.position.x, pivot.z - a.position.z);
      const swing = Math.PI + (angle - Math.PI) * give;
      const target = arc(a, dir * swing,
        (dock.y - a.position.y) * (1 - give) + (pivot.y - a.position.y) * give + 0.075 * Math.sin(Math.PI * give),
        (a.position.z - dock.z) * (1 - give) + radius * give);
      const nearSide = Math.exp(-(((target.z - a.position.z) / 0.39) ** 2));
      target.x += (pivot.x - target.x) * nearSide;
      turn(r.from, dir * (Math.PI + (0.62 - Math.PI) * give));
      moveProp(r, target, dt);
      sender.setExpression(give < 0.55 ? "focus" : "happy");
      pose(r, "from");
      receiver.setHandOccupied(true);
      pose(r, "to", Math.min(1, Math.max(0, (r.time - 0.93) / 0.51)));
      receiver.swaySprout(0.18 * Math.sin(Math.PI * smooth((r.time - 1.45) / 0.47)));
      if (r.time >= 1.93) {
        receiver.setExpression("happy");
        hold(r, "to");
        advance(r, "receive");
      }
    } else if (r.phase === "receive") {
      // Let the sender release the near edge before drawing the letter in.
      const take = smooth((r.time - 0.17) / 0.92);
      turn(r.to, -dir * (0.62 - 0.42 * take));
      pivot.y += 0.07 * Math.sin(Math.PI * take);
      moveProp(r, pivot.lerp(carry, take), dt);
      pose(r, "to");
      pose(r, "from", Math.max(0, 1 - r.time / 0.42));
      if (r.time > 0.44) sender.lookAtPoint(b.position);
      if (take > 0.75) {
        receiver.lookAtPoint(r.lastPosition);
        receiver.swaySprout(0.14 * Math.sin(Math.PI * smooth((r.time - 0.81) / 0.56)));
      }
      sender.swaySprout(0.16 * Math.sin(Math.PI * take));
      if (r.time >= 1.42) {
        sender.setLeisurePose(0, 0, 0, 0);
        sender.reach(null, null);
        sender.setHandOccupied(false);
        sender.setExpression("neutral");
        sender.lookAtPoint(null);
        traffic.send(r.from.slot, traffic.floor.desks[r.from.slot]);
        traffic.send(r.to.slot, r.from.place);
        advance(r, "return");
      }
    } else if (r.phase === "return") {
      if (arrive(r.to, r.from.place)) {
        receiver.setExpression("focus");
        advance(r, "file");
      }
      turn(r.to, -dir * carryAngle);
      moveProp(r, carry, dt);
      pose(r, "to");
    } else {
      const put = smooth((r.time - 0.32) / 1.2);
      turn(r.to, -dir * (carryAngle + (Math.PI - carryAngle) * put));
      moveProp(r, arc(b, -dir * (carryAngle + (Math.PI - carryAngle) * put),
        (carry.y - b.position.y) * (1 - put) + (dock.y - b.position.y) * put,
        b.scale.x * 0.643 * (1 - put) + (b.position.z - dock.z) * put), dt);
      pose(r, "to");
      if (r.time >= 1.52 && mannerFor(r.to.id) === "tidy" && r.time < 1.92) {
        const tap = Math.sin(Math.PI * (r.time - 1.52) / 0.4);
        receiver.swaySprout(0.11 * tap);
        receiver.lookAtPoint(dock);
        return;
      }
      if (r.time >= 1.52 && r.lastPosition.distanceToSquared(dock) < 0.0001) {
        const folder = room.workstations?.[r.to.slot]?.group.getObjectByName("received-folder");
        if (folder) receipts.set(r.to.slot, { person: r.to, row: r.row, folder, seconds: 0 });
        finish();
      }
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
      for (const slot of receipts.keys()) clearReceipt(slot);
      pending.clear();
      seen.clear();
      armed = false;
    },
  };
}
