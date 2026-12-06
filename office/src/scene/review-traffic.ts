import type { OfficeApproval } from "../room-collaboration";
import type { FloorPoint } from "./navigation";
import type { Place } from "./office-floor";
import type { OfficeTraffic } from "./traffic";

type Approval = Pick<OfficeApproval, "id" | "assignmentId" | "agentId">;
type Eligible = (agentId: string, seat: number) => boolean;
type QueueEntry = { index: number; approval: Approval; place: Place };
type Claim = QueueEntry & { agentId: string };

/** Only the first six markers can receive an employee. A marker's position
 * belongs to its wait, even when its employee is absent or already in line. */
export class ReviewTraffic {
  private readonly line = new Map<string, QueueEntry>();
  private readonly claims = new Map<number, Claim>();
  private eligible: Eligible = () => false;

  constructor(
    private readonly traffic: OfficeTraffic,
    private readonly deskTarget?: FloorPoint,
    private readonly departFromCurrent = false,
  ) {}

  update(approvals: readonly Approval[], eligible: Eligible) {
    this.line.clear();
    this.eligible = eligible;
    const places = this.traffic.floor.approval;
    for (
      let index = 0;
      index < Math.min(places.length, approvals.length);
      index++
    ) {
      const approval = approvals[index];
      const id = approval.agentId;
      if (id && !this.line.has(id))
        this.line.set(id, { index, approval, place: places[index] });
    }
    this.tick();
  }

  clear() {
    this.line.clear();
    this.tick();
  }

  owns(seat: number) {
    const claim = this.claims.get(seat);
    const actor = this.traffic.members[seat];
    return Boolean(
      claim &&
      actor?.active &&
      actor.id === claim.agentId &&
      actor.target === claim.place,
    );
  }

  arrived(seat: number) {
    const actor = this.traffic.members[seat];
    return this.owns(seat) && actor.phase === "using" && actor.occupied === actor.target;
  }

  tick() {
    if (!this.line.size && !this.claims.size) return;
    for (const [seat, actor] of this.traffic.members.entries()) {
      const owned = this.owns(seat);
      const entry = actor.active ? this.line.get(actor.id) : undefined;
      const desk = this.traffic.floor.desks[seat];
      if (!entry || !this.eligible(actor.id, seat)) {
        // A seat change, nursery exit or a new destination may already have
        // handed this actor to another controller.
        if (owned) this.traffic.send(seat, desk);
        this.claims.delete(seat);
        continue;
      }
      if (!owned) {
        this.claims.delete(seat);
        if (!this.departFromCurrent && (
          actor.target !== desk ||
          actor.occupied !== desk ||
          actor.phase !== "using"
        ))
          continue;
      }
      if (actor.target !== entry.place) this.traffic.send(seat, entry.place);
      const previous = this.claims.get(seat);
      if (
        previous?.approval !== entry.approval ||
        previous.index !== entry.index
      )
        this.claims.set(seat, { ...entry, agentId: actor.id });
      if (actor.phase === "using" && actor.occupied === entry.place) {
        const target = this.deskTarget ?? this.traffic.floor.approval[0].use;
        actor.heading = Math.atan2(
          target.x - actor.position.x,
          target.z - actor.position.z,
        );
      }
    }
    this.unblockReorderedLine();
  }

  /** Two employees can trade places when one of several waits for the same
   * employee ends. Park one at their desk so both destinations can clear. */
  private unblockReorderedLine() {
    const actors = this.traffic.members;
    for (const seat of this.claims.keys()) {
      let current = seat;
      for (let n = 0; n < this.claims.size; n++) {
        const actor = actors[current];
        if (actor.phase !== "using" || actor.occupied === actor.target) break;
        const next = actors.findIndex(
          (other) => other.active && other.occupied === actor.target,
        );
        if (!this.claims.has(next)) break;
        if (next === seat) {
          this.traffic.send(seat, this.traffic.floor.desks[seat]);
          this.claims.delete(seat);
          break;
        }
        current = next;
      }
    }
  }

  snapshot() {
    return [...this.claims.entries()]
      .filter(([seat]) => this.owns(seat))
      .map(([seat, { index, approval, agentId, place }]) => {
        const actor = this.traffic.members[seat];
        return {
          index,
          targetId: approval.id,
          assignmentId: approval.assignmentId,
          agentId,
          seat,
          place: place.id,
          arrived: actor.phase === "using" && actor.occupied === place,
        };
      })
      .sort((a, b) => a.index - b.index);
  }
}
