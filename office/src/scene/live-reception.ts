import type { Vector3 } from "three";
import type { receptionDesk } from "./post-counter";
import type { MailboxEmployee } from "./reception-mail";
import { layoutKey } from "./room-seats";

export interface ReceptionDelivery {
  key: string;
  agentId: string;
  receivedAt: string;
}

export interface ReceptionState {
  pending: readonly string[];
  receipts: readonly string[];
  deliveries: readonly ReceptionDelivery[];
  assigned: readonly Pick<ReceptionDelivery, "key" | "agentId">[];
  label: string;
  sharedLabel: string;
  muted: boolean;
}

function receptionChime() {
  let context: AudioContext | undefined;
  function unlock(event: Event) {
    if (!event.isTrusted || typeof AudioContext === "undefined") return;
    try {
      context ??= new AudioContext();
      if (context.state === "suspended") void context.resume().catch(() => {});
    } catch {
    }
  }
  window.addEventListener("pointerdown", unlock, true);
  window.addEventListener("keydown", unlock, true);
  return {
    play() {
      const audio = context;
      if (audio?.state !== "running") return false;
      const at = audio.currentTime;
      for (const [frequency, volume, duration] of [[838, 0.065, 0.31], [1519, 0.024, 0.23], [2271, 0.013, 0.13]]) {
        const tone = audio.createOscillator();
        const level = audio.createGain();
        tone.frequency.value = frequency;
        level.gain.setValueAtTime(volume, at);
        level.gain.exponentialRampToValueAtTime(0.001, at + duration);
        tone.connect(level).connect(audio.destination);
        tone.start(at);
        tone.stop(at + duration + 0.025);
      }
      return true;
    },
    dispose() {
      window.removeEventListener("pointerdown", unlock, true);
      window.removeEventListener("keydown", unlock, true);
      if (context) void context.close().catch(() => {});
    },
  };
}

export function liveReception(
  canvas: HTMLCanvasElement,
  desk: ReturnType<typeof receptionDesk>,
  seats: readonly string[],
  destination: (index: number) => Vector3,
) {
  const chime = receptionChime();
  const received = new Set<string>();
  const dispatched = new Set<string>();
  const eligibleAt = new Map<string, number>();
  let state: ReceptionState | null = null;
  let people: readonly MailboxEmployee[] = [];
  let eligible: ReceptionDelivery[] = [];
  let arrival: { key: string; seat: number; agentId: string; since: number } | undefined;
  let active: { delivery: ReceptionDelivery; seat: number } | null = null;
  let suspended: { seed: bigint; route: bigint; seconds: number } | undefined;
  let ringAt = -Infinity;
  let receivedNew = false;
  let chimes = 0;
  let sounded = 0;
  let previousPhase = "";
  let previousSeats = "";
  let changed = true;

  function route(seed: bigint, delivery: ReceptionDelivery, seat: number) {
    return layoutKey(seed, JSON.stringify([delivery.key, delivery.agentId, seat]));
  }

  function quantities(elapsed: number) {
    const countByAgent = new Map<string, number>();
    const waiting = new Map<string, string>();
    eligible = [];
    if (state) {
      for (const delivery of state.deliveries) {
        const { key, agentId } = delivery;
        if (active?.delivery.key !== key && !dispatched.has(key)) {
          waiting.set(key, agentId);
          if (seats.includes(agentId)) {
            if (!eligibleAt.has(key)) eligibleAt.set(key, elapsed + 0.75);
            eligible.push(delivery);
          }
        }
      }
      for (const { key, agentId } of state.assigned)
        if (!dispatched.has(key) && !seats.includes(agentId)) waiting.set(key, agentId);
      eligible.sort((a, b) => Date.parse(a.receivedAt) - Date.parse(b.receivedAt));
    }
    for (const id of waiting.values()) countByAgent.set(id, (countByAgent.get(id) ?? 0) + 1);
    const pending = state?.pending.length ?? 0;
    desk.mailboxes.setCounts(pending, countByAgent, state?.label ?? "", state?.sharedLabel ?? "");
    canvas.dataset.officeMailboxSlots = JSON.stringify(people.map(({ id }) => ({ id, count: countByAgent.get(id) ?? 0 })));
    canvas.dataset.officeReceptionPending = String(pending);
    canvas.dataset.officeReceptionWaiting = String(waiting.size + pending);
  }

  return {
    update(next: ReceptionState | null, employees: readonly MailboxEmployee[], replacingRoster = false) {
      // During a full refresh the scene must drop all active identities, labels
      // and envelopes. Only a matching, re-authorized route can resume in place.
      if (!next && replacingRoster && active && !dispatched.has(active.delivery.key)) {
        const [seed] = crypto.getRandomValues(new BigUint64Array(1));
        suspended = {
          seed,
          route: route(seed, active.delivery, active.seat),
          seconds: desk.courierState().seconds,
        };
      } else if (!next && !replacingRoster) suspended = undefined;
      const moreWaiting = (next?.pending.length ?? 0) > (state?.pending.length ?? 0);
      state = next;
      people = employees;
      desk.mailboxes.setPeople(people);
      for (const key of next?.receipts ?? []) {
        if (received.has(key)) continue;
        received.add(key);
        receivedNew = true;
      }
      if (moreWaiting) desk.react("waiting");
      else if (receivedNew) desk.react("received");
      const allowed = new Set(next?.deliveries.map(({ key }) => key));
      if (active && !allowed.has(active.delivery.key)) active = null;
      if (arrival && !allowed.has(arrival.key)) arrival = undefined;
      desk.retainDeliveries(allowed);
      for (const key of eligibleAt.keys()) if (!allowed.has(key)) eligibleAt.delete(key);
      changed = true;
    },
    arrivalFor(seat: number, elapsed: number) {
      return arrival?.seat === seat ? (elapsed - arrival.since) / 1.28 : null;
    },
    tick(elapsed: number, dt: number, reduced: boolean) {
      if (arrival && (reduced || seats[arrival.seat] !== arrival.agentId || elapsed - arrival.since >= 1.28))
        arrival = undefined;
      let flight = desk.courierState();
      const seatKey = seats.join("/");
      if (active && (reduced || (seats[active.seat] !== active.delivery.agentId && flight.phase !== "returning"))) {
        desk.retainDeliveries(new Set(state?.deliveries.filter(({ key }) => key !== active?.delivery.key).map(({ key }) => key)));
        flight = desk.courierState();
      }
      if (flight.phase === "idle") active = null;
      if (changed || previousPhase !== flight.phase || previousSeats !== seatKey) {
        changed = false;
        previousPhase = flight.phase;
        previousSeats = seatKey;
        quantities(elapsed);
      }
      if (reduced) suspended = undefined;
      if (state && !active && !reduced && flight.phase === "idle") {
        const saved = suspended;
        suspended = undefined;
        const resume = saved && eligible.find(item =>
          route(saved.seed, item, seats.indexOf(item.agentId)) === saved.route);
        const delivery = resume ?? eligible[0];
        if (delivery && (resume || (eligibleAt.get(delivery.key) ?? Infinity) <= elapsed)) {
          const seat = seats.indexOf(delivery.agentId);
          const from = desk.mailboxes.pickupPoint(delivery.agentId);
          if (seat >= 0 && from) {
            active = { delivery, seat };
            desk.dispatch(delivery.key, destination(seat), from, resume ? saved.seconds : undefined);
          }
        }
      }
      if (receivedNew) {
        receivedNew = false;
        if (state && elapsed - ringAt > 0.52) {
          ringAt = elapsed;
          chimes++;
          if (!state.muted && chime.play()) sounded++;
        }
      }
      desk.ringBell(reduced ? Infinity : elapsed - ringAt);
      desk.tick(reduced ? 0.5 : elapsed, reduced ? 0 : dt);
      flight = desk.courierState();
      if (previousPhase !== flight.phase && flight.phase === "pickup") {
        previousPhase = flight.phase;
        quantities(elapsed);
      }
      if (active && (flight.phase === "drop" || flight.phase === "returning") && !dispatched.has(active.delivery.key)) {
        const { key, agentId } = active.delivery;
        dispatched.add(key);
        if (!reduced && seats[active.seat] === agentId)
          arrival = { key, agentId, seat: active.seat, since: elapsed };
      }
      const fields = {
        officeCourierDeliveries: String(flight.started),
        officeCourierAssignment: flight.active ?? "",
        officeCourierPhase: flight.phase,
        officeCourierReaction: flight.reaction,
        officeCourierDrops: String(flight.drops),
        officeCourierRecipient: active?.delivery.agentId ?? "",
        officeReceptionReceipts: String(received.size),
        officeReceptionChimes: String(chimes),
        officeReceptionSounded: String(sounded),
      };
      for (const [key, value] of Object.entries(fields))
        if (canvas.dataset[key] !== value) canvas.dataset[key] = value;
    },
    dispose: chime.dispose,
  };
}
