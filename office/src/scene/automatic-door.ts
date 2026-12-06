import type { FloorPoint } from "./navigation";

export type DoorKind = "entrance" | "greenhouse";

type Occupant = { position: FloorPoint; radius: number };

/** Both west-wall doors slide along Z. The sensor spans the panel and its pulls. */
export class AutomaticDoor {
  private fraction = 0;
  private hold = 0;
  constructor(readonly center: FloorPoint) {}

  get openness() {
    return this.fraction;
  }

  private overlapsBody(position: FloorPoint, radius: number) {
    return (
      Math.abs(position.x - this.center.x) <= radius + 0.16 &&
      Math.abs(position.z - this.center.z) <= radius + 0.89
    );
  }

  advance(seconds: number, occupants: readonly Occupant[]) {
    if (
      occupants.some(({ position, radius }) =>
        this.overlapsBody(position, radius),
      )
    ) {
      this.hold = 0.45;
    }
    this.fraction =
      this.hold > 0
        ? Math.min(1, this.fraction + seconds / 0.65)
        : Math.max(0, this.fraction - seconds / 0.85);
    this.hold = Math.max(0, this.hold - seconds);
  }

  allowsStep(from: FloorPoint, next: FloorPoint, radius: number) {
    const previous = Math.abs(from.x - this.center.x);
    const distance = Math.abs(next.x - this.center.x);
    if (
      distance < previous &&
      distance <= radius + 1.05 &&
      Math.abs(next.z - this.center.z) <= radius + 0.89
    ) {
      this.hold = 0.45;
    }
    if (!this.overlapsBody(next, radius)) return true;
    this.hold = 0.45;
    return this.fraction === 1;
  }
}
