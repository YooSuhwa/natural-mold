import { REST_PALM } from "../characters/moldy/jelly-hand";
import { MathUtils, Vector3, type Group } from "three";
import { mannerFor } from "../manner";
import type { createEmployee } from "../characters/moldy/model";
import type { ModelKit } from "./model";

export type Ending = "completed" | "failed" | "canceled" | "rejected";
export type Reaction = Ending | "approved" | "answered" | "welcome" | "startled" | "wake" | "habit";
export const endingDuration = 2.15;

export function foldedReport(k: ModelKit, desk: Group) {
  const file = k.group(desk, 0.64, 1.28, -0.28);
  file.name = "completed-report";
  file.visible = false;
  k.box(file, "#477d68", 0.45, 0.018, 0.33, 0, 0, 0, 0.009);
  k.box(file, "#fff3d4", 0.42, 0.014, 0.31, 0, 0.014, 0, 0.007);
  const fold = k.group(file, 0, 0.024, 0.14);
  k.box(fold, "#ffefc7", 0.414, 0.012, 0.29, 0, 0, -0.145, 0.006);
  for (let n = 0; n < 3; n++)
    k.box(fold, "#aa8968", n === 2 ? 0.084 : 0.136, 0.005, 0.013, -0.101, 0.008, -0.2 + 0.046 * n);
  // Two-sided seal stays legible across the desk.
  for (const s of [-1, 1]) {
    k.cylinder(fold, "#348362", 0.084, 0.084, 0.012, 0.105, s * 0.012, -0.145);
    for (const [x, z, size, tilt] of [[-0.026, 0.012, 0.05, -0.8], [0.013, 0, 0.089, 0.85]])
      k.box(fold, "#fff5da", size, 0.005, 0.018, 0.105 + s * x, s * 0.02, -0.145 + z).rotation.y = tilt * s;
  }
  return {
    file,
    open(progress: number, tidy: boolean) {
      const rise = MathUtils.smoothstep(progress, 0.04, 0.53);
      const settle = MathUtils.smoothstep(progress, 0.62, 0.9);
      fold.rotation.x = 1.45 * rise - 0.37 * settle;
      file.rotation.y = (tidy ? -0.32 : -0.16) * (1 - settle) - 0.08;
    },
  };
}

const palm = new Vector3(), partner = new Vector3();
export function deskReaction(actor: ReturnType<typeof createEmployee>, id: string,
  kind: Reaction, p: number, target?: Vector3) {
  const style = mannerFor(id);
  const pulse = Math.sin(Math.PI * p);
  const beat = Math.sin(2 * Math.PI * p);
  const lift = MathUtils.smoothstep(p, 0.15, 0.43) * (1 - MathUtils.smoothstep(p, 0.64, 1));
  const habit = kind === "habit";
  const cheer = kind === "completed" || kind === "approved";
  const curious = kind === "startled";
  const hello = kind === "welcome" || (habit && style === "social");
  const sleepy = kind === "wake" || (habit && style === "sleepy");
  const nod = kind === "answered";
  const big = style === "bouncy" || style === "social";
  const tidy = style === "tidy" && kind === "completed";
  const wave = hello || (big && cheer);
  const bounce = (cheer || hello || habit) && big ? 0.095 * beat ** 2 : 0;
  const angle = target ? Math.atan2(target.x - actor.root.position.x, target.z - actor.root.position.z)
    - actor.root.rotation.y : 0;
  const yaw = MathUtils.clamp(Math.atan2(Math.sin(angle), Math.cos(angle)), -0.78, 0.78);
  const pitch = habit && sleepy ? 0.18 * lift - 0.055 * Math.sin(3 * Math.PI * p) :
    nod ? 0.16 * beat ** 2 : sleepy ? -0.14 * beat :
    cheer ? 0.095 * beat : (curious ? -0.105 : 0.12) * pulse;
  actor.setExpression(habit && style === "thoughtful" ? "think" :
    habit && style === "tidy" ? "focus" : sleepy && p < 0.55 ? "sleep" : curious && p < 0.56 ? "surprised" :
    kind === "failed" ? "error" : kind === "rejected" ? "sad" :
    kind === "canceled" ? "think" : wave && p > 0.42 && p < 0.64 ? "wink" : "happy");
  actor.setLeisurePose(pitch, (style === "thoughtful" || curious ? 0.115 : 0.035) * pulse,
    bounce, yaw * pulse);
  actor.swaySprout(pulse * (big ? 0.27 : 0.12) * Math.sin(p * Math.PI * (curious ? 9 : 4)));
  actor.lookAtPoint(target ?? null);
  const raise = wave ? 0.58 : sleepy ? 0.39 : habit && style === "thoughtful" ? 0.22
    : cheer && !tidy ? 0.21 : 0;
  const active = MathUtils.smoothstep(p, 0, 0.23) * (1 - MathUtils.smoothstep(p, 0.75, 1));
  const pondering = style === "thoughtful" && (habit || nod);
  const tuck = sleepy || pondering;
  const stretch = style === "bouncy" && (cheer || habit);
  const left = palm.set(-REST_PALM.x, REST_PALM.y, REST_PALM.z).lerp(partner.set(
    tuck ? -0.21 : -0.57 + (wave ? 0.084 * Math.sin(18 * p) : 0),
    tuck ? 0.39 : 0.24 + raise,
    tuck ? 0.56 : 0.36,
  ), active);
  const right = stretch ? actor.bodyPoint(partner.copy(REST_PALM)
    .lerp({ x: 0.555, y: 0.76, z: 0.375 }, lift)) : null;
  actor.reach(actor.bodyPoint(left), right);
}
