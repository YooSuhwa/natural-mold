import type { Expression } from "../appearance";

export type LoginReaction = "success" | "failure";

export const COVER_CLOSE = 0.69;
export const COVER_OPEN = 0.63;
export const PEEK_IN = 0.45;
export const PEEK_OUT = 0.48;
export const STROKE = 0.36;
export const MIN_KEY_GAP = 0.088;
export const FAILURE_GAP = 4.5;
export const FAILURE_HOLD = 0.49;
export const CHEER = 1.3;

export function ease(x: number) {
  const t = Math.min(1, Math.max(0, x));
  return t * t * (3 - 2 * t);
}

class Track {
  from = 0;
  to = 0;
  at = 0;
  duration = 0;
  sample(now: number) {
    return this.duration ? this.from + (this.to - this.from) * ease((now - this.at) / this.duration) : this.to;
  }
  aim(target: number, now: number, travel: number, instant: boolean) {
    const value = this.sample(now);
    if (instant) {
      this.to = target;
      this.duration = 0;
      return target;
    }
    if (this.to !== target) {
      this.from = value;
      this.to = target;
      this.at = now;
      this.duration = travel * Math.sqrt(Math.abs(target - value));
    } else if (now >= this.at + this.duration) this.duration = 0;
    return value;
  }
  moving(now: number) {
    return this.duration > 0 && now < this.at + this.duration;
  }
}

class Spring {
  x = 0;
  v = 0;
  constructor(
    private readonly k: number,
    private readonly c: number,
  ) {}
  step(dt: number) {
    for (let left = dt; left > 1e-9; left -= 1 / 240) {
      const h = Math.min(left, 1 / 240);
      this.v += (-this.k * this.x - this.c * this.v) * h;
      this.x += this.v * h;
    }
  }
  settled() {
    return Math.abs(this.x) < 1e-4 && Math.abs(this.v) < 1e-3;
  }
  reset() {
    this.x = this.v = 0;
  }
}

export interface LoginFrame {
  cover: number;
  reveal: number;
  lids: number;
  dip: number;
  beat: number;
  squash: number;
  tilt: number;
  hop: number;
}

export const RESTING_FRAME: Readonly<LoginFrame> = {
  cover: 0,
  reveal: 0,
  lids: 0,
  dip: 0,
  beat: 0,
  squash: 0,
  tilt: 0,
  hop: 0,
};

export function createLoginMotion(reduced: () => boolean = () => false) {
  let covered = false;
  let revealed = false;
  let finished = false;
  const cover = new Track();
  const reveal = new Track();
  let handAt = -Infinity;
  let lastBeat = -Infinity;
  let direction = 1;
  const squash = new Spring(260, 14);
  const tilt = new Spring(120, 14);
  const hop = new Spring(300, 18);
  let used = false;
  let lastStep: number | null = null;
  let lastFailure = -Infinity;
  let pending: { expression: Expression; at: number } | null = null;
  const frame: LoginFrame = { ...RESTING_FRAME };

  function start(now: number) {
    used = true;
    if (lastStep === null || now - lastStep > 0.05) lastStep = now;
  }

  function sampleTracks(now: number) {
    const instant = reduced();
    const amount = cover.aim(covered ? 1 : 0, now, covered ? COVER_CLOSE : COVER_OPEN, instant);
    const glance = reveal.aim(revealed ? 1 : 0, now, revealed ? PEEK_IN : PEEK_OUT, instant);
    frame.cover = ease((amount - 0.12) / 0.88);
    frame.reveal = glance * ease((amount - 0.45) / 0.55);
    frame.lids = ease(amount / 0.35) * (1 - 0.7 * ease((frame.reveal - 0.18) / 0.77));
    frame.dip = ease((amount - 0.04) / 0.83);
  }

  return {
    get covered() {
      return covered;
    },
    get finished() {
      return finished;
    },
    get used() {
      return used;
    },
    setEyesCovered(nextCovered: boolean, nextRevealed: boolean, now: number) {
      nextRevealed = nextCovered && nextRevealed;
      if (finished || (covered === nextCovered && revealed === nextRevealed)) return false;
      start(now);
      sampleTracks(now);
      covered = nextCovered;
      revealed = nextRevealed;
      if (covered) handAt = lastBeat = -Infinity;
      sampleTracks(now);
      return true;
    },
    typingImpulse(now: number) {
      if (finished || covered || reduced()) return false;
      const gap = now - lastBeat;
      if (gap < MIN_KEY_GAP) return false;
      start(now);
      lastBeat = now;
      if (now - handAt >= STROKE) handAt = now;
      direction *= -1;
      const strength = Math.max(0.4, Math.min(1, gap / 0.24));
      squash.v = Math.max(-0.87, squash.v - 0.69 * strength);
      tilt.v = Math.max(-0.37, Math.min(0.37, tilt.v + 0.29 * strength * direction));
      return true;
    },
    cancelTyping() {
      handAt = lastBeat = -Infinity;
    },
    react(kind: LoginReaction, now: number): Expression | null {
      if (finished) return null;
      start(now);
      if (kind === "success") {
        sampleTracks(now);
        finished = true;
        covered = revealed = false;
        handAt = lastBeat = -Infinity;
        sampleTracks(now);
        pending = null;
        if (!reduced()) {
          hop.v = 3.2;
          squash.v = 2.0;
        }
        return "happy";
      }
      const shown: Expression = now - lastFailure > FAILURE_GAP ? "surprised" : "neutral";
      lastFailure = now;
      pending = { expression: "neutral", at: now + FAILURE_HOLD };
      return shown;
    },
    takeExpression(now: number): Expression | null {
      if (!pending || now < pending.at) return null;
      const next = pending.expression;
      pending = null;
      return next;
    },
    step(now: number) {
      const dt = lastStep === null || now <= lastStep ? 0 : Math.min(0.05, now - lastStep);
      lastStep = now;
      if (reduced()) {
        squash.reset();
        tilt.reset();
        hop.reset();
      } else {
        squash.step(dt);
        tilt.step(dt);
        hop.step(dt);
      }
      sampleTracks(now);
      const phase = (now - handAt) / STROKE;
      frame.beat = phase >= 0 && phase < 1 && !covered ? Math.sin(Math.PI * phase) ** 2 : 0;
      frame.squash = squash.x;
      frame.tilt = tilt.x;
      frame.hop = Math.max(0, hop.x);
      return frame;
    },
    busy(now: number) {
      return (
        cover.moving(now) ||
        reveal.moving(now) ||
        now - handAt < STROKE ||
        !squash.settled() ||
        !tilt.settled() ||
        !hop.settled() ||
        pending !== null
      );
    },
  };
}
