/** Keep the outgoing member in their seat until their walk to the greenhouse completes. */
export interface SeatDeparture {
  readonly slot: number;
  readonly outgoingId: string;
  readonly incomingId: string;
}

type SuspendedLayout = {
  seed: bigint;
  seats: { key: bigint; slot: number; idleRank: number | null }[];
};

/** An ephemeral placement hint. Only a newly authorized roster can supply an employee ID. */
function seatKey(seed: bigint, id: string): bigint {
  let key = seed;
  for (let i = 0; i < id.length; i++)
    key = BigInt.asUintN(64, (key ^ BigInt(id.charCodeAt(i))) * 1099511628211n);
  return key;
}

export class RoomSeats {
  private readonly occupants: (string | null)[];
  private readonly idleSince = new Map<string, number>();
  private generation = 0;
  private roster: string[] = [];
  private active: Set<string> | null = null;
  private pending: SeatDeparture | null = null;
  private suspended: SuspendedLayout | null = null;

  constructor(capacity = 6) {
    this.occupants = Array<string | null>(capacity).fill(null);
  }

  get slots(): readonly (string | null)[] {
    return this.occupants;
  }

  get departure(): SeatDeparture | null {
    return this.pending;
  }

  /** A null active set means the roster is authorized but current work is unknown. */
  reconcile(
    roster: readonly string[],
    active: ReadonlySet<string> | null,
  ): void {
    const members = new Set(roster);
    this.roster = [...members];
    const knownActive = active === null ? null : new Set(active);
    this.active = knownActive;
    if (this.suspended) this.restoreAuthorizedSeats(this.suspended, members);
    this.generation++;

    for (const [slot, id] of this.occupants.entries()) {
      if (id !== null && !members.has(id)) {
        this.occupants[slot] = null;
        this.idleSince.delete(id);
      }
    }

    const seated = new Set(this.occupants);
    const outside = this.roster.filter((id) => !seated.has(id));
    const waiting = knownActive
      ? [
          ...outside.filter((id) => knownActive.has(id)),
          ...outside.filter((id) => !knownActive.has(id)),
        ]
      : outside;
    let next = 0;
    for (const [slot, current] of this.occupants.entries()) {
      const id = current ?? waiting[next++];
      if (id === undefined) continue;
      this.occupants[slot] = id;
      if (knownActive?.has(id)) this.idleSince.delete(id);
      else if (knownActive && !this.idleSince.has(id))
        this.idleSince.set(id, this.generation);
    }
    this.planDeparture();
  }

  private planDeparture(): void {
    const active = this.active;
    if (active === null) {
      this.pending = null;
      return;
    }

    const seated = new Set(this.occupants);
    const outside = this.roster.filter(
      (id) => !seated.has(id) && active.has(id),
    );
    if (
      this.pending &&
      this.occupants[this.pending.slot] === this.pending.outgoingId &&
      !active.has(this.pending.outgoingId) &&
      outside.includes(this.pending.incomingId)
    )
      return;

    this.pending = null;
    if (!outside.length) return;
    let oldest = Infinity;
    for (const [slot, id] of this.occupants.entries()) {
      if (id === null) continue;
      const since = this.idleSince.get(id);
      if (since !== undefined && since < oldest) {
        oldest = since;
        this.pending = { slot, outgoingId: id, incomingId: outside[0] };
      }
    }
  }

  /** A stale arrival from a cancelled walk cannot replace the current occupant. */
  finishDeparture(departure: SeatDeparture): boolean {
    if (departure !== this.pending) return false;
    this.occupants[departure.slot] = departure.incomingId;
    this.idleSince.delete(departure.outgoingId);
    this.pending = null;
    this.planDeparture();
    return true;
  }

  /** Hide every occupant and discard their data while recovering the same verified room scope. */
  suspend(): void {
    if (this.suspended || this.occupants.every((id) => id === null)) return;
    const [seed] = crypto.getRandomValues(new BigUint64Array(1));
    const idleOrder = [...new Set(this.idleSince.values())].sort(
      (a, b) => a - b,
    );
    const seats: SuspendedLayout["seats"] = [];
    for (const [slot, id] of this.occupants.entries()) {
      if (id === null) continue;
      const since = this.idleSince.get(id);
      seats.push({
        key: seatKey(seed, id),
        slot,
        idleRank: since === undefined ? null : idleOrder.indexOf(since),
      });
    }
    this.clear();
    this.suspended = { seed, seats };
  }

  private restoreAuthorizedSeats(
    layout: SuspendedLayout,
    members: ReadonlySet<string>,
  ): void {
    this.suspended = null;
    const authorized = new Map<bigint, string | null>();
    for (const id of members) {
      const key = seatKey(layout.seed, id);
      // An ambiguous hint cannot establish which of two authorized members occupied a seat.
      authorized.set(key, authorized.has(key) ? null : id);
    }
    for (const { key, slot, idleRank } of layout.seats) {
      const id = authorized.get(key);
      if (id == null) continue;
      authorized.delete(key);
      this.occupants[slot] = id;
      if (idleRank !== null) {
        this.idleSince.set(id, idleRank);
        this.generation = Math.max(this.generation, idleRank);
      }
    }
  }

  clear(): void {
    this.suspended = null;
    this.occupants.fill(null);
    this.idleSince.clear();
    this.roster = [];
    this.active = null;
    this.pending = null;
    this.generation = 0;
  }
}
