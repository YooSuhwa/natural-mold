import { MathUtils, Vector3 } from "three";
import type { createEmployee } from "../characters/moldy/model";
import type {
  OfficeBoardExchange,
  OfficeCollaborationCue,
} from "../room-collaboration";
import type { ModelKit } from "./model";
import type { Place } from "./office-floor";
import { createPeerBoard } from "./peer-board";
import { mannerFor } from "../manner";
import type { createRoom } from "./room";
import type { OfficeTraffic } from "./traffic";

type Employee = ReturnType<typeof createEmployee>;
type Cue = Extract<OfficeCollaborationCue, { kind: "asked" | "replied" }>;
type Phase = "walking" | "asking" | "writing";
type Participant = {
  id: string;
  slot: number;
  place: Place;
  actor: Employee;
  facing: number;
};
type Exchange = {
  row: OfficeBoardExchange;
  cue: Cue;
  kind: Cue["kind"];
  phase: Phase;
  asker: Participant;
  presenter: Participant;
  seconds: number;
  replyPending: Cue | null;
  turnSeconds: number;
};

const askDuration = 3.2;
// Keep the pair in conversation for a short response, without reserving seats for a slow run.
const replyWait = 10;
const turnDuration = 0.54;
const replyDuration = 3.0;
const joinWindow = 12;

function canAct(
  row: OfficeBoardExchange | undefined,
): row is OfficeBoardExchange {
  return (
    !!row && row.canOpen &&
    row.state !== "late" &&
    row.state !== "canceled" &&
    row.status !== "canceled" &&
    row.status !== "rejected" &&
    row.status !== "failed"
  );
}

export function createPeerMeeting(
  kit: ModelKit,
  room: ReturnType<typeof createRoom>,
  traffic: OfficeTraffic,
  actorAt: (slot: number) => Employee | null,
  canJoin: (slot: number, row: OfficeBoardExchange) => boolean,
  prepare?: (row: OfficeBoardExchange, cue: Cue) => void,
) {
  const board = createPeerBoard(kit, room.whiteboard);
  const seen = new Set<string>();
  const begun = new Set<string>();
  const pen = room.whiteboard.point("marker");
  const boardAim = pen.clone();
  const towardBoard = new Vector3();
  const boardFront = new Vector3(0, 0, 1).transformDirection(room.whiteboard.group.matrixWorld);
  const left = new Vector3(),
    right = new Vector3();
  let current: Exchange | null = null;
  let returning: { exchange: Exchange; reply: Cue | null } | null = null;
  let pending: {
    row: OfficeBoardExchange | null;
    cue: Cue;
    assignmentId: string;
    attemptNo: number;
    version: number;
    seconds: number;
  } | null = null;
  let started = 0;

  function defer(row: OfficeBoardExchange, cue: Cue, verified: boolean) {
    const { assignmentId, attemptNo, version } = row;
    pending = { row: verified ? row : null, cue, assignmentId, attemptNo, version, seconds: 0 };
  }

  function owns(slot: number) {
    return current?.asker.slot === slot || current?.presenter.slot === slot;
  }

  function reservesTime(slot: number) {
    const id = traffic.members[slot]?.id;
    const pair = (pending?.row ? pending.cue : null) ?? returning?.reply;
    return owns(slot) || (!!pair && (pair.senderId === id || pair.recipientId === id));
  }

  function state() {
    return {
      started,
      active: current && {
        id: current.row.id,
        kind: current.kind,
        phase: current.phase,
        senderSlot: current.asker.slot,
        recipientSlot: current.presenter.slot,
        seconds: current.seconds,
      },
    };
  }

  function available(place: Place) {
    return !traffic.members.some(
      (m) => m.active && (m.target === place || m.occupied === place),
    );
  }

  function participant(
    id: string,
    place: Place,
    row: OfficeBoardExchange,
  ): Participant | null {
    const slot = traffic.members.findIndex((m) => m.active && m.id === id);
    if (slot < 0 || !canJoin(slot, row)) return null;
    const member = traffic.members[slot],
      desk = traffic.floor.desks[slot];
    // A break may have just ended. Re-route from the current position instead
    // of making both participants go back to their desks before meeting.
    if (member.target !== desk) return null;
    const actor = actorAt(slot);
    return actor && { id, slot, place, actor, facing: member.heading };
  }

  function stillAssigned(p: Participant) {
    return traffic.members[p.slot]?.id === p.id && actorAt(p.slot) === p.actor;
  }

  function release(p: Participant) {
    if (!stillAssigned(p)) return;
    p.actor.lookAtPoint(null);
    p.actor.swaySprout(0);
    p.actor.setHandOccupied(false);
    p.actor.setExpression("neutral");
    p.actor.setLeisurePose(0, 0, 0, 0);
    p.actor.reach(null, null);
    const m = traffic.members[p.slot];
    if (m.target === p.place) traffic.send(p.slot, traffic.floor.desks[p.slot]);
  }

  function close(awaitReply = false) {
    if (!current) return;
    const ended = current;
    current = null;
    board.rest();
    release(ended.asker);
    release(ended.presenter);
    returning = awaitReply ? { exchange: ended, reply: null } : null;
  }

  function allowed(p: Participant, row: OfficeBoardExchange) {
    return (
      stillAssigned(p) &&
      traffic.members[p.slot].target === p.place &&
      canJoin(p.slot, row)
    );
  }

  function begin(row: OfficeBoardExchange, cue: Cue): boolean {
    if (!available(traffic.floor.presenter)) return false;
    const chairs = traffic.floor.meeting;
    const chair = available(chairs[3]) ? chairs[3] : chairs.find(available);
    if (!chair) return false;
    const asker = participant(cue.senderId, chair, row);
    const presenter = participant(
      cue.recipientId,
      traffic.floor.presenter,
      row,
    );
    if (!asker || !presenter || asker.slot === presenter.slot) return false;
    returning = null;
    current = {
      row,
      cue,
      kind: cue.kind,
      phase: "walking",
      seconds: 0,
      asker,
      presenter,
      replyPending: null,
      turnSeconds: 0,
    };
    traffic.send(asker.slot, asker.place);
    traffic.send(presenter.slot, presenter.place);
    const key = cue.id + "/" + cue.kind;
    if (!begun.has(key)) {
      begun.add(key);
      started++;
    }
    return true;
  }

  function sync(
    rows: readonly OfficeBoardExchange[],
    cues: readonly OfficeCollaborationCue[],
    ready: boolean,
    replacingRoster = false,
  ) {
    board.sync(rows);
    const canWait = ready || replacingRoster;
    if (pending) {
      const { cue } = pending;
      const row = rows.find((item) => item.id === cue.id);
      if (canWait && !row && cue.kind === "replied") pending.row = null;
      else if (
        !ready || !canAct(row) || row.state !== cue.kind ||
        row.assignmentId !== pending.assignmentId || row.attemptNo !== pending.attemptNo ||
        row.version < pending.version ||
        row.senderId !== cue.senderId || row.recipientId !== cue.recipientId
      )
        pending = null;
      else {
        if (!pending.row) prepare?.(row, cue);
        pending.row = row;
        pending.version = row.version;
      }
    }
    if (returning) {
      const { exchange } = returning;
      const row = rows.find((item) => item.id === exchange.row.id);
      if (
        !ready ||
        !canAct(row) ||
        row.senderId !== exchange.asker.id ||
        row.recipientId !== exchange.presenter.id
      ) {
        if (canWait && !row && returning.reply)
          defer(exchange.row, returning.reply, false);
        returning = null;
      } else exchange.row = row;
    }
    if (current) {
      const row = rows.find((r) => r.id === current!.row.id);
      if (
        !ready ||
        !canAct(row) ||
        row.senderId !== current.asker.id ||
        row.recipientId !== current.presenter.id ||
        !allowed(current.asker, row) ||
        !allowed(current.presenter, row)
      ) {
        // A reply can be confirmed while the pair is still walking or asking.
        // Drop the board and actors immediately. Only the unplayed cue can
        // follow a server snapshot, subject to a fresh grant for that attempt.
        const unplayed = current.cue.kind === "replied" ? current.cue : current.replyPending;
        if (canWait && !row && current.phase !== "writing" && unplayed)
          defer(current.row, unplayed, false);
        close();
      } else current.row = row;
    }
    for (const cue of cues) {
      if (cue.kind === "handoff") continue;
      const key = cue.id + "/" + cue.kind;
      if (seen.has(key)) continue;
      seen.add(key);
      const row = rows.find((item) => item.id === cue.id);
      if (
        !ready ||
        !canAct(row) ||
        row.senderId !== cue.senderId ||
        row.recipientId !== cue.recipientId ||
        (cue.kind === "replied" && row.state !== "replied")
      )
        continue;
      prepare?.(row, cue);
      if (
        !current &&
        returning?.exchange.row.id === row.id &&
        cue.kind === "replied"
      )
        returning.reply = cue;
      else if (!current) {
        if (begin(row, cue)) pending = null;
        else if (!pending || pending.cue.id === cue.id)
          defer(row, cue, true);
      }
      else if (
        current.row.id === row.id &&
        current.kind === "asked" &&
        cue.kind === "replied"
      )
        current.replyPending = cue;
    }
  }

  function face(
    p: Participant,
    target: Vector3,
    dt: number,
    pitch = 0,
    lean = 0,
    forward = 0,
    rise = 0,
  ) {
    const root = p.actor.root;
    const yaw = Math.atan2(
      target.x - root.position.x,
      target.z - root.position.z,
    );
    const turn = Math.atan2(Math.sin(yaw - p.facing), Math.cos(yaw - p.facing));
    p.facing += MathUtils.clamp(turn, -dt * 4.2, dt * 4.2);
    p.actor.setLeisurePose(pitch, lean, rise, p.facing - root.rotation.y, forward);
  }

  function ask(run: Exchange, dt: number) {
    const { asker, presenter, seconds } = run;
    const nod = Math.sin(Math.PI * MathUtils.smoothstep(seconds, 1.78, 2.54)) +
      0.52 * Math.sin(Math.PI * MathUtils.smoothstep(seconds, 2.55, askDuration));
    const raised =
      MathUtils.smoothstep(seconds, 0, 0.52) *
      (1 - MathUtils.smoothstep(seconds, 2.45, askDuration));
    const listening = MathUtils.smoothstep(seconds, askDuration, askDuration + 0.6) *
      (1 - MathUtils.smoothstep(run.turnSeconds, 0, turnDuration));
    const followUp = Math.sin((seconds - askDuration) * 1.85);
    face(
      asker,
      presenter.actor.root.position,
      dt,
      -0.045 * raised + listening * (0.032 + 0.046 * followUp),
      -0.035 * raised + 0.025 * listening * Math.sin(seconds * 1.25),
    );
    if (run.replyPending && seconds > askDuration - turnDuration)
      run.turnSeconds += dt;
    const turn = MathUtils.smoothstep(run.turnSeconds, 0, turnDuration);
    towardBoard.copy(boardAim).addScaledVector(boardFront, 0.67);
    towardBoard.lerp(asker.actor.root.position, 1 - turn);
    face(
      presenter,
      towardBoard,
      dt,
      (0.024 * Math.sin(seconds * 3) + 0.115 * nod) * (1 - turn) + 0.09 * turn,
      (mannerFor(presenter.id) === "thoughtful" ? 0.105 * raised : 0) + 0.038 * listening * followUp,
      writingLean(presenter) * turn,
      writingRise(presenter) * turn,
    );
    asker.actor.lookAtPoint(presenter.actor.bodyPoint(left.set(0, 0.6, 0)));
    presenter.actor.lookAtPoint(turn > 0.5 ? towardBoard : asker.actor.bodyPoint(left.set(0, 0.6, 0)));
    presenter.actor.swaySprout((mannerFor(presenter.id) === "bouncy" ? 0.17 : 0.06) * Math.sin(seconds * 3 - 0.4));
    asker.actor.setExpression(listening > 0.5 ? "focus" : "think");
    presenter.actor.setExpression(nod > 0.42 ? "happy" : listening > 0.5 ? "think" : "focus");
    asker.actor.bodyPoint(
      left.set(-0.58 + raised * 0.25, 0.31 + raised * 0.6, 0.2 + raised * 0.44),
    );
    asker.actor.reach(left, null);
    presenter.actor.bodyPoint(right.set(0.53, 0.4 + 0.46 * turn, 0.33 + 0.28 * turn));
    presenter.actor.reach(null, right);
  }

  // Keep the torso clear of the stand. Smaller presenters rise into
  // the stroke rather than pulling their shoulder up to the marker.
  function writingLean(p: Participant) {
    return 0.33 + Math.max(0, 1.32 - p.actor.root.scale.x);
  }

  function writingRise(p: Participant) {
    return Math.max(0, 1.26 - p.actor.root.scale.y);
  }

  function write(run: Exchange, dt: number) {
    const { asker, presenter, seconds } = run;
    const tool = board.write(
      run.row.id,
      MathUtils.smoothstep(seconds, 0.32, 2.38),
    );
    if (!tool) {
      close();
      return;
    }
    pen.copy(tool.tip);
    face(presenter, towardBoard.copy(pen).addScaledVector(boardFront, 0.67), dt,
      0.09, 0, writingLean(presenter), writingRise(presenter));
    presenter.actor.lookAtPoint(pen);
    const wrap = MathUtils.smoothstep(seconds, 2.38, replyDuration);
    asker.actor.lookAtPoint(wrap > 0.46 ? presenter.actor.bodyPoint(left.set(0, 0.65, 0)) : pen);
    asker.actor.swaySprout(0.08 * Math.sin(seconds * 4 - 0.45));
    face(asker, wrap > 0.46 ? presenter.actor.root.position : pen, dt,
      0.055 * Math.sin(seconds * 4) + 0.12 * Math.sin(Math.PI * wrap));
    asker.actor.setExpression(wrap > 0.52 ? "happy" : "focus");
    asker.actor.reach(null, null);
    presenter.actor.setExpression("focus");
    presenter.actor.setHandOccupied(true);
    presenter.actor.reach(null, tool.grip, "contact");
  }

  function tick(dt: number) {
    if (pending && !current && !returning) {
      pending.seconds += dt;
      if (pending.seconds > joinWindow || (pending.row && begin(pending.row, pending.cue)))
        pending = null;
    }
    if (returning) {
      const { exchange, reply } = returning;
      let atDesks = true;
      for (const p of [exchange.asker, exchange.presenter]) {
        const member = traffic.members[p.slot],
          desk = traffic.floor.desks[p.slot];
        if (
          !stillAssigned(p) ||
          member.target !== desk ||
          !canJoin(p.slot, exchange.row)
        ) {
          returning = null;
          break;
        }
        atDesks &&= member.occupied === desk && member.phase === "using";
      }
      if (returning && atDesks) {
        returning = null;
        if (reply) begin(exchange.row, reply);
      }
    }
    const run = current;
    if (!run) return;
    const { asker, presenter } = run;
    if (!allowed(asker, run.row) || !allowed(presenter, run.row)) {
      close();
      return;
    }
    run.seconds += dt;
    if (run.phase === "walking") {
      const arrived = (p: Participant) => {
        const m = traffic.members[p.slot];
        return m.occupied === p.place && m.phase === "using";
      };
      if (!arrived(asker) || !arrived(presenter)) {
        if (run.seconds > 35) close();
        return;
      }
      asker.facing = asker.actor.root.rotation.y;
      presenter.facing = presenter.actor.root.rotation.y;
      run.phase = run.kind === "asked" ? "asking" : "writing";
      run.seconds = 0;
    }
    if (run.phase === "asking") {
      ask(run, dt);
      if (run.seconds < askDuration || (run.replyPending && run.turnSeconds < turnDuration)) return;
      if (!run.replyPending) {
        // The stream can show a reply before the roster confirms its cue.
        // Keep listening, but never start writing from an unconfirmed row.
        const expectingReply = run.row.state === "replied" || run.row.status !== "completed";
        if (expectingReply && run.seconds < askDuration + replyWait) return;
        close(true);
        return;
      }
      run.phase = "writing";
      run.kind = "replied";
      run.seconds = 0;
      started++;
    }
    write(run, dt);
    if (run.seconds >= replyDuration) close();
  }

  return {
    sync,
    tick,
    owns,
    reservesTime,
    state,
    dispose() {
      close();
      returning = null;
      pending = null;
      board.dispose();
      seen.clear();
      begun.clear();
    },
  };
}
