import { REST_PALM } from "../characters/moldy/jelly-hand";
import { MathUtils, Vector3 } from "three";
import { mannerFor } from "../manner";
import type { createEmployee } from "../characters/moldy/model";
import type { bodyDimensions } from "../characters/moldy/shape";

export const growthSeconds = 5.2;
type Newcomer = ReturnType<typeof createEmployee>;

export function emerge(
  actor: Newcomer,
  body: ReturnType<typeof bodyDimensions>,
  pot: Vector3,
  landing: Vector3,
  age: number,
) {
  const { root } = actor;
  const ease = (start: number, end: number) => MathUtils.smoothstep(age, start, end);
  const pulse = (start: number, end: number) =>
    Math.sin(Math.PI * MathUtils.clamp((age - start) / (end - start), 0, 1));
  const rise = ease(0.08, 1.92);
  const crouch = pulse(2.31, 2.83);
  const hop = MathUtils.clamp((age - 2.81) / 0.83, 0, 1);
  const settle = pulse(3.64, 3.98);
  const size = 0.41 + 0.21 * rise + 0.38 * ease(3.85, 4.91);
  const compression = 1 - 0.095 * crouch - 0.11 * settle + 0.026 * pulse(3.98, 4.35);
  const width = body.widthScale * size / Math.sqrt(compression);
  root.scale.set(width, body.heightScale * size * compression, width);
  root.position.lerpVectors(pot, landing, 1 - (1 - hop) ** 1.47);
  root.position.y = MathUtils.lerp(pot.y + 0.04 - 0.694 * (1 - rise), landing.y, hop)
    + 2.12 * hop * (1 - hop)
    // Keep the incoming crown below the soil while the waiting bud folds away.
    - 0.21 * (1 - ease(0, 0.46));
  root.rotation.y = 1.03 - 0.23 * pulse(1.86, 2.56) + (Math.PI / 2 - 1.03) * ease(2.32, 2.91)
    - 0.19 * pulse(4, 5.15);
  actor.setLeisurePose(0.085 * crouch - 0.046 * pulse(2.81, 3.64), 0.1 * pulse(1.8, 2.37), 0, 0);
  actor.setExpression(age < 1.72 ? "sleep" : age < 2.38 ? "neutral" : age < 2.82 ? "focus"
    : age < 3.62 ? "happy" : age < 3.89 ? "sleep" : age < 4.65 ? "happy" : "neutral");
  actor.swaySprout(0.19 * Math.sin(age * 6.4) * (0.36 + 0.75 * pulse(0.38, 1.58) + settle) * (1 - ease(4.8, 5.2)));
  const manner = mannerFor(root.userData.employeeId);
  if (age > 4.1 && manner === "bouncy") {
    actor.swaySprout(0.26 * Math.sin((age - 4.1) * 10) * pulse(4.1, growthSeconds));
  }
  const swing = pulse(2.7, 3.77), greet = pulse(4.08, 4.98);
  const friendly = manner === "social" || manner === "bouncy";
  if (manner === "social" && greet > 0.86) actor.setExpression("wink");
  if (manner === "sleepy" && greet > 0.65) actor.setExpression("sleep");
  const hand = (side: number, up: number) => {
    const palm = new Vector3().copy(REST_PALM);
    palm.lerp({ x: 0.63, y: 0.56, z: 0.365 }, Math.min(1, up));
    palm.x = side * (palm.x + (friendly ? 0.08 * Math.sin(age * 13) * greet : 0));
    palm.y += 0.43 * Math.max(0, up - 1);
    return actor.bodyPoint(palm);
  };
  actor.setHandOccupied(age < 3.85);
  actor.reach(hand(-1, swing + (manner === "bouncy" ? greet : 0)),
    hand(1, swing + (friendly ? 1.55 : 1) * greet));
  return size;
}
