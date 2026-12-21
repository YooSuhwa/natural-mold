import type { Expression } from "../appearance";
import { beat, CHEER_CURVE, ease, palm, type GestureFrame } from "./gestures";

export const STATES = {
  idle: { expression: "neutral" },
  think: { expression: "think" },
  work: { expression: "focus" },
  listen: { expression: "neutral" },
  answer: { expression: "neutral" },
  wait: { expression: "nervous" },
  done: { expression: "happy" },
  error: { expression: "error" },
  sleep: { expression: "sleep" },
} as const satisfies Record<string, { expression: Expression }>;

export type ConversationState = keyof typeof STATES;

function impulse(t: number, velocity: number, stiffness: number, damping: number) {
  const rate = damping / 2;
  const frequency = Math.sqrt(stiffness - rate * rate);
  return (velocity * Math.exp(-rate * t) * Math.sin(frequency * t)) / frequency;
}

export function stateFrame(state: ConversationState, elapsed: number): GestureFrame {
  const t = Math.max(0, elapsed);
  const expression = STATES[state].expression;
  const weight = ease(t / 0.22);
  switch (state) {
    case "idle":
      return { expression, weight: 0, hands: [null, null] };
    case "think": {
      const glance = beat(t % 3.2, 0.6, 1.55);
      return {
        expression,
        weight,
        hands: [palm(-1, 0.64, 0.045 * glance), palm(1, 0.06, 0.0192 * Math.sin(t * 1.3 + 1.1))],
        tilt: -0.071 - 0.018 * glance,
        gazeX: 0.49,
        gazeY: 0.52 + 0.08 * glance,
      };
    }
    case "work": {
      const phase = t % 1.96;
      const left = beat(phase, 0.04, 0.51) + 0.74 * beat(phase, 0.92, 1.31);
      const right = beat(phase, 0.43, 0.89) + 0.53 * beat(phase, 1.24, 1.64);
      return {
        expression,
        weight,
        hands: [
          palm(-1, 0.22 + 0.25 * left, 0.07 - 0.17 * left),
          palm(1, 0.19 + 0.24 * right, 0.04 - 0.16 * right),
        ],
        tilt: 0.027 * (right - left),
        squash: 0.005 - 0.017 * (left + right),
        gazeX: 0.15 * (right - left),
        gazeY: -0.32,
      };
    }
    case "listen":
      return {
        expression,
        weight,
        tilt: 0.025,
        hands: [
          palm(-1, 0.44, 0.045 * 0.55 * Math.sin(t * 1.6)),
          palm(1, 0.08, 0.06 * 0.45 * Math.sin(t * 1.3 + 1.1)),
        ],
      };
    case "answer": {
      const phrase = t % 2.65;
      const gesture = beat(phrase, 0.04, 0.9) + 0.64 * beat(phrase, 1.08, 1.87);
      const reply = beat(phrase, 0.7, 1.52);
      return {
        expression,
        weight,
        hands: [palm(-1, 0.64 + 0.2 * gesture, 0.13 * gesture), palm(1, 0.14 + 0.21 * reply, -0.08 * reply)],
        tilt: 0.024 * gesture,
        squash: -0.011 * gesture,
        gazeY: 0.035 * gesture,
      };
    }
    case "wait":
      return {
        expression,
        weight,
        hands: [palm(-1, 1, 0.22 * Math.sin(t * 9)), palm(1, 0.12, 0.06 * Math.sin(t * 1.3 + 1.1))],
      };
    case "done": {
      if (t >= CHEER_CURVE.duration) return { expression, weight: 0, hands: [null, null] };
      return {
        ...CHEER_CURVE.frame(t / CHEER_CURVE.duration),
        expression,
        lift: Math.max(0, impulse(t, 3.2, 300, 18)),
        squash: impulse(t, 2, 260, 14),
      };
    }
    case "error":
      return {
        expression,
        weight: ease(t / 0.04),
        hands: [palm(-1, 0.05), palm(1, 0.05)],
        shift: Math.sin(t * 46) * 0.035 * Math.max(0, 1 - t / 0.5),
      };
    case "sleep":
      return {
        expression,
        weight,
        hands: [palm(-1, 0), palm(1, 0)],
        tilt: 0.035,
        squash: -0.025 + 0.015 * Math.sin(t * 1.1),
        gazeY: -0.25,
      };
  }
}
