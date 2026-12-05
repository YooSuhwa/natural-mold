import type { OfficeTraffic } from "./traffic";

export type WorkState = "unknown" | "idle" | "busy";
export type WaterPhase = "approaching" | "filling" | "drinking";

export class WaterBreak {
  readonly work: WorkState[];
  readonly waiting: number[] = [];
  owner: number | null = null;
  phase: WaterPhase = "approaching";
  elapsed = 0;
  constructor(readonly traffic: OfficeTraffic) {
    this.work = traffic.members.map(() => "unknown");
  }

  updateWork(index: number, state: WorkState) {
    if (!this.traffic.members[index]?.active) return;
    this.work[index] = state;
    if (state !== "idle") this.cancel(index);
  }

  request(index: number) {
    if (
      !this.traffic.members[index]?.active ||
      this.work[index] !== "idle" ||
      this.owner === index ||
      this.waiting.includes(index)
    )
      return false;
    this.waiting.push(index);
    this.schedule();
    return true;
  }

  private fillingCan = false;

  /** Watering plants and filling a drinking cup use the same outlet. */
  get outletFree() {
    return !this.fillingCan && this.owner === null && this.waiting.length === 0;
  }

  reserveForCan() {
    if (!this.outletFree) return false;
    this.fillingCan = true;
    return true;
  }

  releaseCan() {
    this.fillingCan = false;
    this.schedule();
  }

  private schedule() {
    if (!this.fillingCan && this.owner === null && this.waiting.length) {
      this.owner = this.waiting.shift()!;
      this.elapsed = 0;
      this.phase = "approaching";
      this.traffic.send(this.owner, this.traffic.floor.water);
    }
    if (this.waiting.length)
      this.traffic.send(this.waiting[0], this.traffic.floor.waterWait);
  }

  cancel(index: number) {
    const pos = this.waiting.indexOf(index);
    if (pos >= 0) this.waiting.splice(pos, 1);
    if (this.owner !== index && pos < 0) return;
    if (this.owner === index) {
      this.owner = null;
      this.elapsed = 0;
      this.phase = "approaching";
    }
    this.traffic.send(index, this.traffic.floor.desks[index]);
    this.schedule();
  }

  reset() {
    const all = [...this.waiting];
    if (this.owner !== null) all.push(this.owner);
    this.waiting.length = 0;
    this.fillingCan = false;
    this.owner = null;
    this.elapsed = 0;
    this.phase = "approaching";
    for (const i of all) this.traffic.send(i, this.traffic.floor.desks[i]);
  }

  tick(dt: number) {
    const owner = this.owner;
    if (owner === null) return;
    const member = this.traffic.members[owner];
    if (
      member.occupied !== this.traffic.floor.water ||
      member.phase !== "using"
    )
      return;
    member.heading = Math.PI / 2;
    if (this.phase === "approaching") {
      this.phase = "filling";
      this.elapsed = 0;
    } else this.elapsed += dt;
    if (this.phase === "filling" && this.elapsed >= 2.4) {
      this.phase = "drinking";
      this.elapsed = 0;
    }
    if (this.phase === "drinking" && this.elapsed >= 3.2) this.cancel(owner);
  }
}
