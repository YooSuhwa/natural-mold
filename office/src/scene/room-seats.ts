/** Keep the outgoing member in their seat until their walk to the greenhouse completes. */
export interface SeatDeparture {
  readonly slot: number;
  readonly outgoingId: string;
  readonly incomingId: string;
}

export class RoomSeats {
  private readonly occupants: (string | null)[];
  private readonly idleSince = new Map<string, number>();
  private generation = 0;
  private roster: string[] = [];
  private active: Set<string> | null = null;
  private pending: SeatDeparture | null = null;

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

  clear(): void {
    this.occupants.fill(null);
    this.idleSince.clear();
    this.roster = [];
    this.active = null;
    this.pending = null;
    this.generation = 0;
  }
}
