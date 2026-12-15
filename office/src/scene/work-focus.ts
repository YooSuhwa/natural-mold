import { MathUtils, Vector3 } from "three";

export interface WorkFocus {
  kind: "courier" | "meeting" | "handoff";
  target: Vector3;
  offset: Vector3;
}

// Keep both people in frame as they converge from opposite sides of the room.
// Use the actual seats, not a preselected pair or a fixed room size.
export function pairFocus(
  kind: "meeting" | "handoff",
  a: Vector3,
  b: Vector3,
  walking: boolean,
  board: Vector3,
  aspect: number,
): WorkFocus {
  const meeting = kind === "meeting";
  const target = a.clone().lerp(b, 0.5);
  target.y = meeting ? 1.02 : 0.72;
  if (!meeting && !walking) target.z += 0.39;
  const spread = a.distanceTo(b);
  const wide = walking ? MathUtils.smoothstep(spread, 2.8, 7.5) : 0;
  if (meeting) target.lerp(board, (1 - wide) * 0.2);
  const offset = meeting ? new Vector3(-0.29, 0.52, 1) : new Vector3(0.04, 1.73, 1);
  offset.lerp(new Vector3(0.14, 1.32, 1), wide).normalize();
  const distance = Math.max(
    (meeting ? 8.7 : 6.15) * Math.max(1, 0.97 / aspect),
    (spread + 2.45) / (Math.min(1.48, aspect) * 0.53),
  );
  return { kind, target, offset: offset.multiplyScalar(distance) };
}

// Stay on the same side of the exchange and frame the hand returning to the shelf.
export function filingFocus(
  receiver: Vector3,
  pickup: Vector3,
  direction: number,
  aspect: number,
  filingTime: number,
): WorkFocus {
  // Wait for the employee to turn. Orbiting too early puts the carried
  // letter behind the chat composer for the whole walk across the aisle.
  const turn = MathUtils.smoothstep(filingTime, 0.22, 0.92);
  const target = pickup.clone().lerp(receiver, 0.69);
  target.y = 0.64 + 0.2 * turn;
  target.z += 0.62 - 0.91 * turn;
  const distance = 6.55 * Math.max(1, 0.9 / aspect);
  const offset = new Vector3(0.04, 1.73, 1)
    .lerp(new Vector3(0.86 * direction, 1.39, 0.94), turn).setLength(distance);
  return { kind: "handoff", target, offset };
}

export function courierFocus(
  { position, approach }: { position: Vector3; approach: number },
  aspect: number,
): WorkFocus {
  const high = MathUtils.smoothstep(position.y, 2.15, 3.42);
  const target = position.clone();
  // At the desk a head-on view puts the bird directly in front of the
  // recipient. Orbit during flight and settle before the letter is released.
  target.y += 0.56 - 0.28 * high - 0.35 * approach;
  target.z -= 1.06 * approach;
  const offset = new Vector3(3.28, 3.38, 6.98)
    .lerp(new Vector3(6.42, 4.78, 4.1), approach)
    .multiplyScalar((1 + high * 0.38) * Math.max(1, 0.9 / aspect));
  return { kind: "courier", target, offset };
}
