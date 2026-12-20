import * as T from "three";

export type Gesture = "wave";

type Point = readonly [number, number, number];

export interface GestureFrame {
  weight: number;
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

export const GESTURES: Record<Gesture, GestureCurve> = {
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
};

interface Active {
  curve: GestureCurve;
  start: number | null;
  from: [T.Vector3, T.Vector3];
  resolve: () => void;
}

export function createGesturePlayer() {
  let active: Active | null = null;
  const point = new T.Vector3();
  function finish() {
    const done = active;
    active = null;
    done?.resolve();
  }
  return {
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
      const progress = (elapsed - active.start) / active.curve.duration;
      if (progress >= 1) {
        out[0].copy(home[0]);
        out[1].copy(home[1]);
        finish();
        return true;
      }
      const frame = active.curve.frame(progress);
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
