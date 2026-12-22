import type { Appearance } from "../appearance";
import { ease, type GestureCurve, type GestureFrame } from "./gestures";

export const HABIT_DURATION = { glasses: 1.7, crown: 2.1, mug: 2.35 } as const;
export type GearHabit = keyof typeof HABIT_DURATION;
export type GearSlot = "head" | "face" | "hand";

const frames = new Set([
  "glasses", "sunglasses", "heart", "halfmoon", "labshield", "aviator",
  "cateye", "browline", "honeycomb", "swim-goggles",
]);

export function wornHabit(look: Appearance, slot?: GearSlot): GearHabit | null {
  if ((!slot || slot === "head") && look.head === "crown") return "crown";
  if ((!slot || slot === "face") && frames.has(look.face)) return "glasses";
  if ((!slot || slot === "hand") && look.hand === "mug") return "mug";
  return null;
}

function beat(p: number, start: number, end: number) {
  return p > start && p < end ? Math.sin(Math.PI * (p - start) / (end - start)) ** 2 : 0;
}

export interface HabitFrame extends GestureFrame {
  adjust: number;
}

export function habitCurve(kind: GearHabit, young: boolean): GestureCurve {
  return {
    duration: HABIT_DURATION[kind],
    frame(p): HabitFrame {
      if (kind === "mug") {
        const carry = ease((p - 0.08) / 0.35) * ease((0.96 - p) / 0.27);
        return {
          weight: carry,
          hands: [null, [0.152, young ? 0.363 : 0.407, young ? 0.539 : 0.535]],
          adjust: carry,
          tilt: 0.035, squash: -0.02 + 0.025 * beat(p, 0.39, 0.67),
          gazeX: 0.33, gazeY: -0.36,
          expression: p > 0.36 && p < 0.71 ? "sleep" : undefined,
        };
      }
      const reach = ease((p - 0.1) / 0.29) * ease((0.86 - p) / 0.31);
      const settle = ease(p / 0.17) * (1 - ease((p - 0.35) / 0.16));
      const nudge = beat(p, 0.35, 0.66);
      const crown = kind === "crown";
      const adjust = crown ? -0.165 * settle + 0.033 * nudge : -0.048 * settle + 0.017 * nudge;
      return {
        weight: reach,
        hands: [crown ? [-0.206, 1.035 - 0.22 * adjust, 0.096]
          : [-0.254, (young ? 0.547 : 0.591) + adjust, young ? 0.525 : 0.493], null],
        adjust, tilt: -0.033, squash: -0.02, gazeX: -0.36, gazeY: crown ? 0.6 : -0.11,
        expression: crown ? (p > 0.53 && p < 0.78 ? "happy" : undefined)
          : (p > 0.52 && p < 0.72 ? "wink" : undefined),
      };
    },
  };
}
