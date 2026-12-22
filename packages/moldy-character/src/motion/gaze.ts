export type GazeSource = "caret" | "pointer";

export interface GazeTarget {
  x: number;
  y: number;
  source: GazeSource;
}

export const CARET_PRIORITY = 3;
export const GAZE_IDLE = 3;
export const GAZE_STEPS = 8;

class Spring {
  x = 0;
  v = 0;
  t = 0;
  step(dt: number) {
    for (let left = dt; left > 1e-9; left -= 1 / 240) {
      const h = Math.min(left, 1 / 240);
      this.v += (-90 * (this.x - this.t) - 16 * this.v) * h;
      this.x += this.v * h;
    }
  }
  settled() {
    return Math.abs(this.x - this.t) < 1e-3 && Math.abs(this.v) < 1e-2;
  }
  snap() {
    this.x = this.t;
    this.v = 0;
  }
}

const clamp = (value: number) => Math.max(-1, Math.min(1, Number.isFinite(value) ? value : 0));

export function quantize(value: number) {
  return Math.round(clamp(value) * GAZE_STEPS) / GAZE_STEPS || 0;
}

export function createGaze(reduced: () => boolean = () => false) {
  const x = new Spring();
  const y = new Spring();
  let caretAt = -Infinity;
  let heardAt = -Infinity;
  let lastStep: number | null = null;
  let used = false;

  function aim(tx: number, ty: number) {
    x.t = tx;
    y.t = ty;
  }

  return {
    get used() {
      return used;
    },
    set(target: GazeTarget | null, now: number) {
      if (reduced()) return false;
      if (!target) {
        if (!used) return false;
        if (lastStep === null || now - lastStep > 0.05) lastStep = now;
        aim(0, 0);
        heardAt = -Infinity;
        return true;
      }
      if (target.source === "pointer" && now - caretAt < CARET_PRIORITY) return false;
      if (target.source === "caret") caretAt = now;
      if (lastStep === null || now - lastStep > 0.05) lastStep = now;
      used = true;
      heardAt = now;
      aim(clamp(target.x), clamp(target.y));
      return true;
    },
    clear() {
      aim(0, 0);
      caretAt = heardAt = -Infinity;
    },
    step(now: number) {
      const idleAt = heardAt + GAZE_IDLE;
      if (lastStep !== null && now - lastStep > 0.05 && now >= idleAt && (x.t !== 0 || y.t !== 0))
        lastStep = Math.max(lastStep, idleAt);
      const dt = lastStep === null || now <= lastStep ? 0 : Math.min(0.05, now - lastStep);
      lastStep = now;
      if (reduced()) {
        aim(0, 0);
        x.snap();
        y.snap();
      } else {
        if (now - heardAt >= GAZE_IDLE) aim(0, 0);
        x.step(dt);
        y.step(dt);
      }
      if (used && x.t === 0 && y.t === 0 && x.settled() && y.settled()) {
        x.snap();
        y.snap();
        used = false;
      }
      return { x: quantize(x.x), y: quantize(y.x), rawX: x.x, rawY: y.x };
    },
    busy(now: number) {
      if (!used || reduced()) return false;
      if (!x.settled() || !y.settled()) return true;
      return now - heardAt >= GAZE_IDLE && (x.t !== 0 || y.t !== 0);
    },
    wakeAt() {
      return used && (x.t !== 0 || y.t !== 0) ? heardAt + GAZE_IDLE : null;
    },
  };
}
