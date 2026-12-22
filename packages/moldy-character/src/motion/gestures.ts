import * as T from "three";
import type { Expression } from "../appearance";
import { REST_PALM } from "../character/jelly-hand";

export type Gesture = keyof typeof curves;

type Point = readonly [number, number, number];

export interface GestureFrame {
  weight: number;
  tilt?: number;
  squash?: number;
  lift?: number;
  shift?: number;
  gazeX?: number;
  gazeY?: number;
  expression?: Expression;
  heart?: number;
  heartSide?: -1 | 1;
  hands: readonly [Point | null, Point | null];
}

export interface GestureCurve {
  duration: number;
  frame(progress: number): GestureFrame;
}

export const GESTURE_CARRY = 0.224;

export function ease(x: number) {
  const t = T.MathUtils.clamp(x, 0, 1);
  return t * t * (3 - 2 * t);
}

export function envelope(progress: number) {
  return ease(progress / 0.14) * ease((1 - progress) / 0.19);
}

export const CHEER_CURVE: GestureCurve = {
  duration: 1.3,
  frame(progress) {
    const time = progress * 1.3;
    return {
      weight: envelope(progress),
      hands: [
        [-0.6 - 0.07 * Math.sin(time * 10), 0.84, 0.34],
        [0.6 + 0.07 * Math.sin(time * 10 + 1.2), 0.84, 0.34],
      ],
    };
  },
};

export function beat(time: number, start: number, end: number) {
  const p = (time - start) / (end - start);
  return p > 0 && p < 1 ? Math.sin(Math.PI * p) ** 2 : 0;
}

export function palm(side: -1 | 1, raise: number, wrist = 0): Point {
  return [
    side * (REST_PALM.x + 0.14 * raise + 0.265 * wrist),
    REST_PALM.y + 0.68 * raise + 0.11 * Math.abs(wrist),
    REST_PALM.z - 0.15 * raise + 0.094 * wrist,
  ];
}

function reachTo(rest: Point, goal: Point, reach: number, side: -1 | 1): Point {
  const arc = Math.sin(Math.PI * reach);
  return [
    rest[0] + (goal[0] - rest[0]) * reach + side * 0.055 * arc,
    rest[1] + (goal[1] - rest[1]) * reach - 0.049 * arc,
    rest[2] + (goal[2] - rest[2]) * reach + 0.072 * arc,
  ];
}

function curve(duration: number, sample: (p: number) => Omit<GestureFrame, "weight">): GestureCurve {
  return {
    duration,
    frame: (p) => ({ weight: envelope(p), ...sample(p) }),
  };
}

function face(p: number, expression: Expression) {
  return p > 0.18 && p < 0.84 ? expression : undefined;
}

export function fingerHeartCurve(side: -1 | 1): GestureCurve {
  return curve(2.85, (p) => {
    const reach = ease((p - 0.105) / 0.285) * ease((0.975 - p) / 0.23);
    const pinch = ease((p - 0.267) / 0.2) * ease((0.875 - p) / 0.145);
    const glance = beat(p, 0.01, 0.4);
    const hand = reachTo(palm(side, side < 0 ? 0.68 : 0.38), [side * 0.47, 0.47, 0.63], reach, side);
    return {
      hands: [
        side < 0 ? hand : palm(-1, 0.23 - 0.07 * reach, -0.13 * reach),
        side > 0 ? hand : palm(1, 0.08 + 0.12 * reach, 0.08 * reach),
      ],
      heart: pinch,
      heartSide: side,
      expression: p >= 0.4 && p < 0.77 ? "wink" : undefined,
      gazeX: side * (0.53 * glance - 0.045 * pinch),
      gazeY: -0.28 * glance + 0.07 * pinch,
      tilt: side * (-0.026 * glance + 0.065 * pinch),
      squash: -0.029 * glance + 0.018 * reach - 0.012 * beat(p, 0.69, 0.88),
    };
  });
}

const curves = {
  wave: {
    duration: 1.6,
    frame(progress) {
      const stroke = Math.sin(progress * Math.PI * 4);
      const follow = Math.sin(progress * Math.PI * 4 - 0.85);
      return {
        weight: envelope(progress),
        hands: [
          [-0.6 - 0.085 * stroke, 0.84 + 0.035 * Math.abs(stroke), 0.34 + 0.03 * stroke],
          [0.47 + 0.01 * follow, 0.21, 0.49],
        ],
      };
    },
  },
  finger_heart: fingerHeartCurve(1),
  nod: curve(0.92, (p) => {
    const stroke = beat(p, 0.01, 0.48) + 0.53 * beat(p, 0.44, 0.9);
    return { hands: [null, null], squash: -0.082 * stroke, gazeY: -0.68 * stroke, tilt: 0.029 * stroke };
  }),
  hop: curve(1.12, (p) => {
    const stroke = beat(p, 0.12, 0.68);
    return {
      hands: [palm(-1, 0.62 + 0.38 * stroke, 0.15 * stroke), palm(1, 0.14 + 0.84 * stroke, 0.12 * stroke)],
      lift: 0.235 * stroke,
      squash: -0.1 * beat(p, 0, 0.23) + 0.059 * stroke - 0.12 * beat(p, 0.62, 0.93),
    };
  }),
  bow: curve(1.65, (p) => {
    const stroke = ease(p / 0.42) * ease((1 - p) / 0.31);
    return {
      hands: [palm(-1, 0.13, -0.16 * stroke), palm(1, 0.08, -0.13 * stroke)],
      squash: -0.17 * stroke,
      gazeY: -0.96 * stroke,
      tilt: 0.038 * stroke,
      expression: face(p, "happy"),
    };
  }),
  sway: curve(2.1, (p) => {
    const stroke = Math.sin(4 * Math.PI * p),
      reply = Math.cos(4 * Math.PI * p);
    return {
      hands: [palm(-1, 0.55 + 0.32 * stroke, 0.19 * reply), palm(1, 0.46 - 0.32 * stroke, -0.17 * reply)],
      tilt: 0.126 * stroke,
      shift: 0.034 * stroke,
      squash: -0.046 * Math.abs(stroke),
      gazeX: 0.52 * stroke,
    };
  }),
  stretch: curve(2.26, (p) => {
    const stroke = ease((p - 0.09) / 0.31) * ease((1 - p) / 0.24);
    return {
      hands: [
        palm(-1, 0.42 + 0.58 * stroke, 0.2 * stroke),
        palm(1, 0.16 + 0.82 * ease((p - 0.18) / 0.36), 0.17 * stroke),
      ],
      squash: 0.105 * stroke - 0.04 * beat(p, 0, 0.21),
      gazeY: 0.65 * stroke,
      tilt: -0.054 * stroke,
      expression: face(p, "sleep"),
    };
  }),
  cheer: curve(1.67, (p) => {
    const stroke = beat(p, 0.05, 0.57) + 0.82 * beat(p, 0.47, 0.99);
    return {
      hands: [palm(-1, 0.29 + 0.71 * stroke, 0.26 * stroke), palm(1, 0.25 + 0.74 * stroke, 0.24 * stroke)],
      squash: 0.047 * stroke - 0.048 * beat(p, 0.42, 0.65),
      gazeY: 0.44 * stroke,
      expression: face(p, "happy"),
    };
  }),
  shiver: curve(1.25, (p) => {
    const stroke = Math.sin(p * Math.PI * 12) * (1 - 0.42 * p);
    return {
      hands: [palm(-1, 0.38, -0.31 * stroke), palm(1, 0.29, 0.25 * stroke)],
      shift: 0.031 * stroke,
      tilt: -0.059 * stroke,
      squash: -0.057,
      expression: face(p, "nervous"),
    };
  }),
  doze: curve(2.44, (p) => {
    const stroke = ease(p / 0.59) * ease((0.77 - p) / 0.09),
      reply = beat(p, 0.65, 0.94);
    return {
      hands: [palm(-1, 0.21 + 0.56 * reply, -0.13 * stroke), palm(1, 0.06 + 0.3 * reply, -0.09 * stroke)],
      tilt: 0.134 * stroke - 0.065 * reply,
      squash: -0.109 * stroke + 0.04 * reply,
      gazeY: -0.69 * stroke + 0.4 * reply,
      expression: face(p, p < 0.7 ? "sleep" : "surprised"),
    };
  }),
  droop: curve(2.35, (p) => {
    const stroke = ease((p - 0.13) / 0.43);
    return {
      hands: [
        palm(-1, 0.75 - 0.74 * ease((p - 0.08) / 0.35), -0.22 * stroke),
        palm(1, 0.14 + 0.13 * beat(p, 0.02, 0.34) - 0.13 * ease((p - 0.25) / 0.29), -0.16 * stroke),
      ],
      gazeY: -0.96 * ease(p / 0.31),
      gazeX: -0.19 * stroke,
      squash: -0.143 * stroke,
      tilt: 0.077 * stroke,
      shift: 0.018 * stroke,
      expression: p >= 0.17 && p < 0.85 ? "sad" : undefined,
    };
  }),
  hesitate: curve(2.46, (p) => {
    const stroke = beat(p, 0.07, 0.45),
      reply = beat(p, 0.49, 0.84);
    return {
      hands: [
        palm(-1, 0.22 + 0.48 * stroke - 0.1 * reply, -0.16 * stroke + 0.09 * reply),
        palm(1, 0.11 + 0.42 * reply, 0.18 * reply),
      ],
      tilt: -0.106 * stroke + 0.075 * reply,
      shift: -0.042 * stroke + 0.028 * reply,
      gazeX: -0.83 * beat(p, 0.01, 0.41) + 0.79 * beat(p, 0.41, 0.81),
      gazeY: -0.37 * (1 - 0.65 * stroke),
      squash: -0.053 - 0.023 * reply,
      expression: p >= 0.13 && p < 0.83 ? "think" : undefined,
    };
  }),
  sigh: curve(2.58, (p) => {
    const stroke = ease((p - 0.04) / 0.25) * ease((0.6 - p) / 0.24),
      reply = ease((p - 0.35) / 0.38);
    return {
      hands: [
        palm(-1, 0.5 + 0.34 * stroke - 0.46 * reply, 0.13 * stroke - 0.12 * reply),
        palm(1, 0.15 + 0.47 * stroke - 0.13 * reply, 0.14 * stroke - 0.12 * reply),
      ],
      squash: 0.092 * stroke - 0.123 * reply,
      tilt: -0.029 * stroke + 0.047 * reply,
      gazeY: 0.42 * stroke - 0.65 * reply,
      expression: p >= 0.34 && p < 0.82 ? "sleep" : undefined,
    };
  }),
  sheepish: curve(2.22, (p) => {
    const reach = ease((p - 0.09) / 0.26) * ease((0.91 - p) / 0.22);
    const rub = 0.08 * beat(p, 0.3, 0.54) + 0.058 * beat(p, 0.52, 0.73);
    return {
      hands: [
        reachTo(palm(-1, 0.75), [-0.29, 0.49 + 0.6 * rub, 0.49], reach, -1),
        palm(1, 0.095 + 0.23 * beat(p, 0.14, 0.52), 0.22 * beat(p, 0.22, 0.59) - 0.12 * beat(p, 0.61, 0.88)),
      ],
      gazeX: 0.78 * reach,
      gazeY: -0.48 * reach,
      tilt: 0.101 * reach,
      squash: -0.069 * reach,
      shift: 0.019 * reach,
      expression: p >= 0.2 && p < 0.81 ? "nervous" : undefined,
    };
  }),
} satisfies Record<string, GestureCurve>;

export const GESTURES: Record<Gesture, GestureCurve> = curves;

interface Active {
  curve: GestureCurve;
  start: number | null;
  from: [T.Vector3, T.Vector3];
  resolve: () => void;
}

export function createGesturePlayer() {
  let active: Active | null = null;
  let current: GestureFrame | null = null;
  const point = new T.Vector3();
  function finish() {
    const done = active;
    active = null;
    current = null;
    done?.resolve();
  }
  return {
    get frame() {
      return current;
    },
    get playing() {
      return active !== null;
    },
    play(gesture: Gesture | GestureCurve) {
      const curve = typeof gesture === "string" ? GESTURES[gesture] : gesture;
      if (!curve) return Promise.reject(new Error(`Unknown gesture: ${gesture}`));
      finish();
      return new Promise<void>((resolve) => {
        active = { curve, start: null, from: [new T.Vector3(), new T.Vector3()], resolve };
      });
    },
    step(
      elapsed: number,
      home: readonly [T.Vector3, T.Vector3],
      shown: readonly [T.Vector3, T.Vector3],
      out: [T.Vector3, T.Vector3],
    ) {
      if (!active) return false;
      if (active.start === null || elapsed < active.start) {
        active.start = elapsed;
        active.from[0].copy(shown[0]);
        active.from[1].copy(shown[1]);
      }
      if (elapsed >= active.start + active.curve.duration) {
        out[0].copy(home[0]);
        out[1].copy(home[1]);
        finish();
        return true;
      }
      const progress = (elapsed - active.start) / active.curve.duration;
      const frame = active.curve.frame(progress);
      current = frame;
      const carry = 1 - ease(progress / 0.14);
      for (const i of [0, 1] as const) {
        const target = frame.hands[i];
        out[i].copy(home[i]);
        if (target) out[i].lerp(point.set(...target), frame.weight);
        out[i].addScaledVector(point.subVectors(active.from[i], home[i]), carry);
      }
      return true;
    },
    stop() {
      finish();
    },
  };
}
