import { AutomaticDoor, type DoorKind } from "./automatic-door";
import { MathUtils, Vector3 } from "three";
import {
  clearPath,
  distance,
  findRoute,
  sharePassage,
  type FloorPoint,
} from "./navigation";
import type { officeFloor, Place } from "./office-floor";

type Floor = ReturnType<typeof officeFloor>;
type Phase = "using" | "leaving" | "walking" | "entering";
type Member = {
  active: boolean;
  held?: boolean;
  id: string;
  radius: number;
  position: Vector3;
  heading: number;
  speed: number;
  occupied: Place | null;
  target: Place;
  journey: Place | null;
  phase: Phase;
  path: FloorPoint[];
  retry: number;
  yielding: boolean;
};

export class OfficeTraffic {
  readonly members: Member[];
  readonly doors: Record<DoorKind, AutomaticDoor>;
  private queue: Member[] = [];
  private line: "meeting" | "approval" | "desks" = "desks";
  private rotation = 0;

  constructor(
    readonly floor: Floor,
    cast: readonly { id: string; radius: number }[],
  ) {
    this.doors = {
      entrance: new AutomaticDoor(floor.doorways.entrance),
      greenhouse: new AutomaticDoor(floor.doorways.greenhouse),
    };
    this.members = cast.map(({ id, radius }, i) => {
      const desk = floor.desks[i];
      return {
        active: true,
        id,
        radius,
        position: desk.use.clone(),
        heading: 0,
        speed: 0,
        occupied: desk,
        target: desk,
        journey: null,
        phase: "using",
        path: [],
        retry: 0,
        yielding: false,
      };
    });
  }

  setOccupant(index: number, occupant: { id: string; radius: number } | null, start: Place = this.floor.desks[index]) {
    const member = this.members[index];
    this.queue = this.queue.filter((waiting) => waiting !== member);
    member.active = occupant !== null;
    member.held = false;
    member.id = occupant?.id ?? "";
    member.radius = occupant?.radius ?? 0;
    member.speed = 0;
    member.position.copy(start.use);
    member.heading = start === this.floor.visits.entrance ? Math.PI / 2 : 0;
    member.occupied = occupant ? start : null;
    member.target = start;
    member.journey = null;
    member.phase = "using";
    member.path = [];
    member.retry = 0;
    member.yielding = false;
  }

  private request(m: Member, place: Place) {
    if (m.target.id === place.id) return;
    m.target = place;
    m.retry = 0;
  }

  send(index: number, place: Place) {
    const m = this.members[index];
    if (!m.active) return;
    this.request(m, place);
    if (m.phase === "walking" && m.journey !== place) {
      m.journey = null;
      m.path = [];
      m.retry = 0;
    }
  }

  hold(index: number, held: boolean) {
    this.members[index].held = held;
  }

  gather(at: "meeting" | "approval" | "desks") {
    this.queue = at === "desks" ? [] : this.members.filter((m) => m.active);
    this.line = at;
    const seats =
      at === "meeting"
        ? [...this.floor.meeting, ...this.floor.meetingWait]
        : this.floor.approval;
    this.members.forEach((m, i) => {
      if (m.active)
        this.request(
          m,
          at === "desks" ? this.floor.desks[i] : seats[this.queue.indexOf(m)],
        );
    });
  }

  release() {
    const member = this.queue[0];
    if (
      !member ||
      member.occupied !== member.target ||
      member.phase !== "using"
    )
      return false;
    const vacated = member.target;
    this.queue.shift();
    this.request(member, this.floor.desks[this.members.indexOf(member)]);
    if (this.line === "meeting") {
      const waiting = this.queue.filter((m) =>
        this.floor.meetingWait.includes(m.target),
      );
      waiting.forEach((m, i) =>
        this.request(m, i === 0 ? vacated : this.floor.meetingWait[i - 1]),
      );
    } else {
      this.queue.forEach((m, i) => this.request(m, this.floor.approval[i]));
    }
    return true;
  }

  tick(seconds: number) {
    const active = this.members.filter((member) => member.active);
    let remaining = Math.min(seconds, 0.2);
    while (remaining > 1e-8) {
      const dt = Math.min(remaining, 0.04);
      this.doors.entrance.advance(dt, active);
      this.doors.greenhouse.advance(dt, active);
      for (let i = 0; i < active.length; i++) {
        const member = active[(i + this.rotation) % active.length];
        if (!member.held) this.advance(member, dt);
      }
      this.rotation = (this.rotation + 1) % Math.max(active.length, 1);
      remaining -= dt;
    }
  }

  private remaining(m: Member) {
    if (!m.journey || m.held) return [m.position, m.position];
    const points: FloorPoint[] = [m.position];
    if (m.phase === "leaving" && m.occupied) points.push(m.occupied.approach);
    points.push(...m.path, m.journey.use);
    return points;
  }

  private overlapsReservation(
    member: Member,
    route: FloorPoint[],
    radius: number,
  ) {
    for (const other of this.members) {
      if (other === member || !other.active) continue;
      const reserved = this.remaining(other);
      for (let i = 1; i < route.length; i++)
        for (let j = 1; j < reserved.length; j++)
          if (
            sharePassage(
              route[i - 1],
              route[i],
              reserved[j - 1],
              reserved[j],
              radius + other.radius,
            )
          )
            return true;
    }
    return false;
  }

  tryResize(index: number, radius: number): boolean {
    const m = this.members[index];
    if (!m?.active || !Number.isFinite(radius) || radius <= 0) return false;
    if (radius > m.radius) {
      const route = this.remaining(m);
      const { left, right, back, front } = this.floor.limits;
      if (
        route.some(
          (p) =>
            p.x - radius < left ||
            p.x + radius > right ||
            p.z - radius < back ||
            p.z + radius > front,
        )
      )
        return false;
      for (let i = 1; i < route.length; i++) {
        let chair: Place["chair"];
        if (!m.journey || (i === 1 && m.phase === "leaving")) {
          chair = m.occupied?.chair;
        } else if (i === route.length - 1) {
          chair = m.journey.chair;
        }
        const boxes = chair
          ? this.floor.boxes.filter((box) => box !== chair)
          : this.floor.boxes;
        if (!clearPath(route[i - 1], route[i], radius, boxes)) return false;
      }
      if (this.overlapsReservation(m, route, radius)) return false;
      if (
        !Object.values(this.doors).every((door) =>
          door.allowsStep(m.position, m.position, radius),
        )
      )
        return false;
    }
    m.radius = radius;
    return true;
  }

  private depart(m: Member) {
    const others = this.members.filter((p) => p.active && p !== m);
    const people = others.map((p) => ({
      x: p.position.x,
      z: p.position.z,
      radius: p.radius,
    }));
    const dock = m.occupied;
    const origin = dock?.approach ?? m.position;
    const validDock = (a: FloorPoint, b: FloorPoint, place: Place | null) =>
      clearPath(
        a,
        b,
        m.radius,
        this.floor.boxes.filter((box) => box !== place?.chair),
        people,
      );
    if (
      !validDock(m.position, origin, dock) ||
      !validDock(m.target.approach, m.target.use, m.target)
    )
      return false;
    const path = findRoute(
      origin,
      m.target.approach,
      m.radius,
      this.floor.boxes,
      this.floor.limits,
      people,
    );
    if (!path) return false;
    const planned = [m.position, origin, ...path, m.target.use];
    if (this.overlapsReservation(m, planned, m.radius)) return false;
    m.journey = m.target;
    m.path = path;
    m.phase = dock ? "leaving" : "walking";
    return true;
  }

  private advance(m: Member, dt: number) {
    if (!m.journey) {
      if (m.occupied === m.target) {
        m.yielding = false;
        return;
      }
      m.retry -= dt;
      if (m.retry > 0) return;
      if (!this.depart(m)) {
        m.yielding = true;
        m.retry = 0.32;
        return;
      }
    }
    const dock = m.occupied;
    let destination: FloorPoint;
    if (m.phase === "leaving" && dock) destination = dock.approach;
    else if (m.phase === "entering" && dock) destination = dock.use;
    else destination = m.path[0];
    const length = distance(destination, m.position);
    const docking = m.phase === "entering";
    const working = m.target === this.floor.presenter || this.floor.meeting.includes(m.target) ||
      m.target.id.startsWith("handoff-");
    const limit = docking && dock?.chair ? 1.95 : working ? 3.6 : 2.65;
    const remaining = docking ? length : m.phase === "walking" && m.journey && m.path.length === 1
      ? length + distance(m.journey.use, m.journey.approach) : Infinity;
    // Brake for the destination, not the intermediate pathfinding vertices.
    m.speed = Math.min(limit, m.speed + (m.phase === "leaving" ? 24 : 13) * dt, Math.sqrt(20 * remaining));
    const delta = Math.min(length, dt * m.speed);
    const fraction = length ? delta / length : 1;
    const next = {
      x: m.position.x + (destination.x - m.position.x) * fraction,
      z: m.position.z + (destination.z - m.position.z) * fraction,
    };
    m.yielding = false;
    if (delta > 1e-5) {
      const sitting = m.phase === "entering" && dock?.chair;
      const goal = sitting
        ? (dock.id.startsWith("meeting-") && dock.use.z > this.floor.meeting[0].use.z ? Math.PI : 0)
        : Math.atan2(next.x - m.position.x, next.z - m.position.z);
      const turn = goal - m.heading;
      m.heading += MathUtils.clamp(Math.atan2(Math.sin(turn), Math.cos(turn)), -7 * dt, 7 * dt);
    }
    if (
      !this.doors.entrance.allowsStep(m.position, next, m.radius) ||
      !this.doors.greenhouse.allowsStep(m.position, next, m.radius)
    ) {
      m.yielding = true;
      m.speed = 0;
      return;
    }
    m.position.x = next.x;
    m.position.z = next.z;
    if (dock && (m.phase === "leaving" || m.phase === "entering")) {
      const leg = distance(dock.use, dock.approach);
      const approach = leg ? 1 - distance(m.position, dock.use) / leg : 1;
      if (dock.chair) {
        // Clear the near edge before sliding onto the seat.
        const lift = MathUtils.smoothstep(approach, 0, 0.24);
        m.position.y = dock.use.y * lift + 0.043 * Math.sin(Math.PI * MathUtils.clamp(approach, 0, 1));
      } else if (dock === this.floor.visits.greenhouse) {
        m.position.y = dock.use.y * MathUtils.smoothstep(approach, 0.12, 0.59);
      } else m.position.y = dock.use.y * Math.max(0, approach);
    }
    if (length - delta > 1e-5) return;
    if (m.phase === "leaving") {
      m.occupied = null;
      m.phase = "walking";
      m.position.y = 0;
      if (m.target !== m.journey) {
        m.journey = null;
        m.path = [];
        m.retry = 0;
      }
    } else if (m.phase === "entering") {
      m.phase = "using";
      m.speed = 0;
      m.journey = null;
      m.retry = 0;
      m.position.copy(dock!.use);
      if (dock!.chair)
        m.heading =
          dock!.id.startsWith("meeting-") &&
          dock!.use.z > this.floor.meeting[0].use.z
            ? Math.PI
            : 0;
    } else {
      m.path.shift();
      if (!m.path.length) {
        m.occupied = m.journey;
        m.phase = "entering";
      }
    }
  }
}
