import type * as T from "three";
import type { Appearance, Expression } from "./appearance";
import type { MoldyKit } from "./kit";
import { createStage, type MoldyStage, type StagePreset } from "./stage/presets";

export const CAPTURE_VERSION = 1;
export const CAPTURE_SIZE = 512;
export const CAPTURE_TIME = 0.5;
export const CAPTURE_TIMEOUT_MS = 10_000;
export const CAPTURE_MIN_COVERAGE = 0.072;
export const CAPTURE_KEEP_MS = 30_000;
const COVERAGE_PROBE = 128;
export const AVATAR_BACKGROUNDS = ["#f4ede3", "#e3edf7", "#f6e8ee", "#3f4b5c"] as const;
export const AVATAR_BACKGROUND_CONTRAST = 25;

export interface CaptureItem {
  id: string;
  appearance: Appearance;
  expression?: Expression;
}

export interface CaptureSpec {
  preset?: StagePreset;
  size?: number;
  type?: string;
  time?: number;
  background?: string | null;
  holdUp?: boolean;
  minCoverage?: number;
  timeoutMs?: number;
  kit?: MoldyKit;
  environment?: T.Texture;
}

export type CaptureFailure = "timeout" | "context-lost" | "empty" | "encode";

export class CaptureError extends Error {
  constructor(readonly reason: CaptureFailure) {
    super(`Character capture failed: ${reason}`);
    this.name = "CaptureError";
  }
}

function lab(hex: string) {
  const value = Number.parseInt(hex.replace("#", "").padEnd(6, "0").slice(0, 6), 16);
  const linear = (channel: number) => {
    const c = channel / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  const [r, g, b] = [linear((value >> 16) & 255), linear((value >> 8) & 255), linear(value & 255)];
  const f = (v: number) => (v > 0.008856 ? Math.cbrt(v) : 7.787 * v + 16 / 116);
  const x = f((0.4124 * r + 0.3576 * g + 0.1805 * b) / 0.95047);
  const y = f(0.2126 * r + 0.7152 * g + 0.0722 * b);
  const z = f((0.0193 * r + 0.1192 * g + 0.9505 * b) / 1.08883);
  return [116 * y - 16, 500 * (x - y), 200 * (y - z)] as const;
}

export function colorDistance(a: string, b: string) {
  const [l1, a1, b1] = lab(a);
  const [l2, a2, b2] = lab(b);
  return Math.hypot(l1 - l2, a1 - a2, b1 - b2);
}

export function avatarBackground(tint: string) {
  const distances = AVATAR_BACKGROUNDS.map((color) => colorDistance(tint, color));
  const first = distances.findIndex((distance) => distance >= AVATAR_BACKGROUND_CONTRAST);
  return AVATAR_BACKGROUNDS[first >= 0 ? first : distances.indexOf(Math.max(...distances))];
}

function encode(canvas: HTMLCanvasElement, type: string) {
  return new Promise<Blob>((resolve, reject) =>
    canvas.toBlob((blob) => (blob ? resolve(blob) : reject(new CaptureError("encode"))), type),
  );
}

function coverage(canvas: HTMLCanvasElement, background: string | null) {
  const probe = document.createElement("canvas");
  probe.width = probe.height = COVERAGE_PROBE;
  const context = probe.getContext("2d", { willReadFrequently: true });
  if (!context) return 0;
  context.imageSmoothingEnabled = false;
  context.drawImage(canvas, 0, 0, COVERAGE_PROBE, COVERAGE_PROBE);
  const pixels = context.getImageData(0, 0, probe.width, probe.height).data;
  const color = background ? Number.parseInt(background.slice(1, 7), 16) : 0;
  const [r, g, b] = [(color >> 16) & 255, (color >> 8) & 255, color & 255];
  let covered = 0;
  for (let i = 0; i < pixels.length; i += 4) {
    if (background && pixels[i + 3] < 255) return 0;
    const differs = background
      ? Math.abs(pixels[i] - r) > 2 || Math.abs(pixels[i + 1] - g) > 2 || Math.abs(pixels[i + 2] - b) > 2
      : pixels[i + 3] > 0;
    if (differs) covered++;
  }
  return covered / (pixels.length / 4);
}

interface Held {
  key: string;
  stage: MoldyStage;
  canvas: HTMLCanvasElement;
  timer?: ReturnType<typeof setTimeout>;
}

let held: Held | null = null;
let queue: Promise<unknown> = Promise.resolve();

export function releaseCaptureStage() {
  if (!held) return;
  clearTimeout(held.timer);
  held.stage.dispose();
  held = null;
}

function borrow(preset: StagePreset, size: number, time: number, spec: CaptureSpec) {
  const key = [preset, size, time].join(":");
  const shared = !spec.kit && !spec.environment;
  if (shared && held?.key === key && !held.stage.contextLost) {
    clearTimeout(held.timer);
    return held;
  }
  if (shared) releaseCaptureStage();
  const canvas = document.createElement("canvas");
  const stage = createStage(preset, canvas, {
    kit: spec.kit,
    environment: spec.environment,
    maxDpr: 1,
    onDemand: true,
    manual: true,
    size: { width: size, height: size },
    time,
  });
  const entry = { key, stage, canvas };
  if (shared) held = entry;
  return entry;
}

function giveBack(entry: Held, failed: boolean) {
  if (entry !== held) {
    entry.stage.dispose();
    return;
  }
  if (failed) releaseCaptureStage();
  else entry.timer = setTimeout(releaseCaptureStage, CAPTURE_KEEP_MS);
}

async function run(items: readonly CaptureItem[], spec: CaptureSpec) {
  const preset = spec.preset ?? "avatar";
  const avatar = preset === "avatar";
  const size = spec.size ?? CAPTURE_SIZE;
  const type = spec.type ?? "image/png";
  const minCoverage = spec.minCoverage ?? (avatar ? CAPTURE_MIN_COVERAGE : 0);
  const entry = borrow(preset, size, spec.time ?? CAPTURE_TIME, spec);
  const { stage, canvas } = entry;
  const one = async (item: CaptureItem) => {
    const background = spec.background === undefined ? (avatar ? avatarBackground(item.appearance.tint) : null) : spec.background;
    stage.setBackground(background);
    const moldy = stage.show(item.id, item.appearance);
    moldy.holdUp(spec.holdUp ?? avatar);
    stage.setExpression(item.expression ?? "neutral");
    stage.render();
    if (stage.contextLost) throw new CaptureError("context-lost");
    if (minCoverage > 0 && coverage(canvas, background) < minCoverage) throw new CaptureError("empty");
    const image = await encode(canvas, type);
    if (stage.contextLost) throw new CaptureError("context-lost");
    return image;
  };
  let timer: ReturnType<typeof setTimeout> | undefined;
  const limit = spec.timeoutMs ?? CAPTURE_TIMEOUT_MS;
  let failed = true;
  try {
    const images: Blob[] = [];
    for (const item of items) {
      const expired = new Promise<never>((_, reject) => {
        timer = setTimeout(() => reject(new CaptureError("timeout")), limit);
      });
      images.push(await Promise.race([one(item), expired]));
      clearTimeout(timer);
    }
    failed = false;
    return images;
  } finally {
    clearTimeout(timer);
    giveBack(entry, failed);
  }
}

export function capture(items: readonly CaptureItem[], spec: CaptureSpec = {}) {
  const result = queue.then(() => run(items, spec));
  queue = result.catch(() => undefined);
  return result;
}
