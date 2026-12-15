import type { OfficeTraffic } from "./traffic";

export interface Shift {
  start: string;
  end: string;
}

function minutes(time: string) {
  return Number(time.slice(0, 2)) * 60 + Number(time.slice(-2));
}

export function validShift(value: unknown): value is Shift {
  const valid = (t: unknown) => typeof t === "string" && /^([01]\d|2[0-3]):[0-5]\d$/.test(t);
  return !!value && typeof value === "object" && "start" in value && "end" in value &&
    valid(value.start) && valid(value.end) && value.start !== value.end;
}

export function onShift(shift: Shift | null, now: Date) {
  if (!shift) return true;
  const time = now.getHours() * 60 + now.getMinutes();
  const start = minutes(shift.start), end = minutes(shift.end);
  return start < end ? time >= start && time < end : time >= start || time < end;
}

type Journey = "leaving" | "away" | "entering";
type Duty = "hold" | "on" | "off";
type Occupant = { id: string; radius: number };

// Seats belong to the room roster. Only a physical occupant checks in or out.
export class Commute {
  private readonly journeys = new Map<number, Journey>();
  private readonly delay = new Map<number, number>();

  reset(slot: number) {
    this.journeys.delete(slot);
    this.delay.delete(slot);
  }

  startAway(slot: number, traffic: OfficeTraffic) {
    traffic.setOccupant(slot, null);
    this.journeys.set(slot, "away");
    this.delay.delete(slot);
  }

  stage(slot: number) {
    return this.journeys.get(slot);
  }

  get active() {
    return this.journeys.size > 0;
  }

  tick(
    traffic: OfficeTraffic,
    dt: number,
    duty: (slot: number) => Duty,
    occupant: (slot: number) => Occupant,
    reduced: boolean,
    reserved: boolean,
  ): boolean {
    const entrance = traffic.floor.visits.entrance;
    let changed = false;
    let nextExit = -1, nextEntry = -1;
    for (const [slot, m] of traffic.members.entries()) {
      const stage = this.stage(slot);
      if (!stage && !m.active) continue;
      const required = duty(slot);
      if (required === "hold") continue;
      const home = traffic.floor.desks[slot];
      if (reduced) {
        if (required === "off" && stage !== "away") {
          this.startAway(slot, traffic);
          changed = true;
        } else if (required === "on" && stage) {
          traffic.setOccupant(slot, occupant(slot));
          this.reset(slot);
          changed = true;
        }
        continue;
      }
      if (stage === "away") {
        if (required === "on" && nextEntry === -1) nextEntry = slot;
      } else if (stage === "entering") {
        if (m.occupied === home && m.phase === "using") {
          this.reset(slot);
          changed = true;
        }
      } else if (stage === "leaving") {
        if (required === "on") {
          this.journeys.set(slot, "entering");
          traffic.send(slot, home);
          this.delay.delete(slot);
          changed = true;
        } else if (m.occupied === entrance && m.phase === "using") {
          const wait = (this.delay.get(slot) ?? 0) + dt;
          this.delay.set(slot, wait);
          if (wait < 1.25 || traffic.doors.entrance.openness > 0.02) continue;
          this.startAway(slot, traffic);
          changed = true;
        }
      } else if (required === "off" && m.occupied === home && m.phase === "using" &&
        (nextExit < 0 || m.position.distanceToSquared(entrance.use) <
          traffic.members[nextExit].position.distanceToSquared(entrance.use))) {
        nextExit = slot;
      }
    }
    if (reduced || reserved || [...this.journeys.values()].includes("leaving")) return changed;
    // Keep the doorway free for a new hire, and prioritize returning workers.
    if (traffic.members.some(m => m.active &&
      (m.occupied === entrance || m.position.distanceToSquared(entrance.approach) < 2.56))) return changed;
    if (nextEntry !== -1) {
      traffic.setOccupant(nextEntry, occupant(nextEntry), entrance);
      traffic.send(nextEntry, traffic.floor.desks[nextEntry]);
      this.journeys.set(nextEntry, "entering");
      return true;
    }
    if (nextExit !== -1) {
      this.journeys.set(nextExit, "leaving");
      traffic.send(nextExit, entrance);
      return true;
    }
    return changed;
  }
}
