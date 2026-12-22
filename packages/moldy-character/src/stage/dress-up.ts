import * as T from "three";
import { itemSlots, sameAppearance, type Appearance, type Expression, type ItemSlot } from "../appearance";
import { createEmployee } from "../character/model";
import { MoldyKit } from "../kit";
import type { Gesture } from "../motion/gestures";
import { createRenderer, fitShape, lightScene, stageEnvironment } from "./scene";

export type DressUpView = "shape" | ItemSlot;
export type DressUpCue = "wear" | "swirl";

export interface DressUpGround {
  disc: string;
  side: string;
  shade: number;
}

export interface DressUpOptions {
  zoom?: number;
  lift?: number;
  inset?: (height: number) => { top: number; bottom: number };
  onContextLoss?: (lost: boolean) => void;
}

export interface DressUpStage {
  show(appearance: Appearance, cue?: DressUpCue): void;
  arrive(appearance: Appearance): void;
  aim(view: DressUpView): void;
  paintGround(ground: DressUpGround): void;
  pause(on: boolean): void;
  turn(radians: number): void;
  release(velocity?: number): void;
  nudge(direction: 1 | -1): void;
  face(): void;
  gaze(x: number, y: number): void;
  greet(): void;
  poke(): void;
  cheer(): void;
  dispose(): void;
}

interface Framing {
  y: number;
  half: number;
  yaw: number;
}

const FRAMING: Record<DressUpView, Framing> = {
  shape: { y: 0.84, half: 1.36, yaw: 0 },
  top: { y: 1.3, half: 1.02, yaw: 0 },
  head: { y: 1.2, half: 1.02, yaw: 0.12 },
  face: { y: 0.98, half: 0.88, yaw: 0 },
  neck: { y: 0.82, half: 0.96, yaw: 0 },
  hand: { y: 0.78, half: 1.04, yaw: -0.2 },
};
const NARROW = 0.86;
const BARE = { top: "none", head: "none", face: "none", neck: "none", hand: "none" } as const;
const WEAR_ORDER: readonly ItemSlot[] = ["head", "face", "neck", "hand", "top"];
const POKES: readonly (readonly [Gesture, Expression])[] = [
  ["wave", "happy"],
  ["finger_heart", "happy"],
  ["sway", "happy"],
  ["sheepish", "neutral"],
  ["stretch", "neutral"],
  ["hop", "surprised"],
];

const FULL_TURN = Math.PI * 2;
const TOP_SPEED = 7;
const STILL_TIME = 0.5;
const LONGEST_STEP = 0.25;
const DROP_TIME = 0.42;
const SWIRL_TIME = 0.86;
const SWIRL_SWAP = 0.46;
const HABIT_DELAY = 1.25;
const GREETING_DELAY = 0.26;
const ARRIVAL_DELAY = 0.42;
const ARRIVAL_STEP = 0.26;

const SLOW_FRAME = 1 / 20;
const PACE_FRAMES = 24;
const LOWEST_RATIO = 0.75;

const nearest = (yaw: number) => yaw - FULL_TURN * Math.round(yaw / FULL_TURN);
const settle = (progress: number) => {
  const left = Math.min(1, Math.max(0, progress)) - 1;
  return 1 + 2.4 * left ** 3 + 1.4 * left ** 2;
};
const glide = (progress: number) =>
  progress < 0.5 ? 2 * progress ** 2 : 1 - (2 - 2 * progress) ** 2 / 2;

function createGround(scene: T.Scene) {
  const paint = () => new T.MeshBasicMaterial({ color: "#ffffff", toneMapped: false });
  const top = new T.Mesh(new T.CircleGeometry(1.16, 96), paint());
  const side = new T.Mesh(new T.CylinderGeometry(1.16, 1.12, 0.1, 96, 1, true), paint());
  const cast = new T.Mesh(
    new T.CircleGeometry(1.155, 96),
    new T.ShadowMaterial({ opacity: 0.17, toneMapped: false }),
  );
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 128;
  const context = canvas.getContext("2d")!;
  const fade = context.createRadialGradient(64, 64, 18, 64, 64, 64);
  fade.addColorStop(0, "rgba(20,30,40,0.34)");
  fade.addColorStop(0.62, "rgba(20,30,40,0.16)");
  fade.addColorStop(1, "rgba(20,30,40,0)");
  context.fillStyle = fade;
  context.fillRect(0, 0, 128, 128);
  const map = new T.CanvasTexture(canvas);
  const contact = new T.Mesh(
    new T.PlaneGeometry(2.05, 1.9),
    new T.MeshBasicMaterial({ map, transparent: true, depthWrite: false, toneMapped: false }),
  );
  for (const flat of [top, cast, contact]) flat.rotation.x = -Math.PI / 2;
  side.position.y = -0.0505;
  cast.position.y = 0.002;
  cast.receiveShadow = true;
  contact.position.set(0.02, 0.004, 0.02);
  const parts = [top, side, cast, contact];
  scene.add(...parts);
  return {
    paint(ground: DressUpGround) {
      top.material.color.set(ground.disc);
      side.material.color.set(ground.side);
      cast.material.opacity = ground.shade;
    },
    dispose() {
      for (const part of parts) {
        part.geometry.dispose();
        part.material.dispose();
      }
      map.dispose();
    },
  };
}

interface Drop {
  item: T.Object3D;
  start: number;
  y: number;
  z: number;
  scale: T.Vector3;
}

export function createDressUpStage(
  canvas: HTMLCanvasElement,
  id: string,
  appearance: Appearance,
  options: DressUpOptions = {},
): DressUpStage {
  let ratio = Math.min(window.devicePixelRatio || 1, 2);
  const renderer = createRenderer(canvas, { dpr: ratio });
  const kit = new MoldyKit();
  const environment = stageEnvironment();
  const scene = new T.Scene();
  const key = lightScene(scene, environment, { size: 1024, radius: 8, blurSamples: 12 });
  const table = kit.group(scene);
  const ground = createGround(scene);
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 30);
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");

  let time = 0;
  let last = performance.now() / 1000;
  let looping = false;
  let paused = false;
  let lost = false;
  let disposed = false;
  let awake = 0;
  let paceFrames = 0;
  let paceAverage = 0;

  const character = createEmployee(kit, table, id, appearance, {
    clock: () => time,
    reducedMotion: () => reduced.matches,
  });
  fitShape(character, appearance);

  let target = appearance;
  let shown = appearance;
  let view: DressUpView = "shape";
  const at = { ...FRAMING.shape };
  let width = 1;
  let height = 1;
  let yaw = 0;
  let speed = 0;
  let held = false;
  let homing = true;
  let swirl: { start: number; from: number; swapped: boolean } | null = null;
  let calmAt = 0;
  let pokes = 0;
  let cues: { at: number; run: () => void }[] = [];
  const drops = new Map<ItemSlot, Drop>();

  function after(seconds: number, run: () => void) {
    cues.push({ at: time + seconds, run });
    wake(seconds);
  }
  function play(gesture: Gesture) {
    if (!reduced.matches) void character.play(gesture);
  }
  function feel(expression: Expression, seconds: number) {
    character.setExpression(expression);
    calmAt = time + seconds;
    wake(seconds);
  }
  function hold() {
    character.holdUp(shown.hand !== "none" || view === "hand");
  }
  function put(next: Appearance) {
    const changed = itemSlots.filter((slot) => shown[slot] !== next[slot]);
    if (shown.shape !== next.shape) fitShape(character, next);
    character.setAppearance(next);
    shown = next;
    hold();
    for (const slot of changed) {
      const item = character.root.getObjectByName("wardrobe-" + slot)?.children[0];
      if (!item || next[slot] === "none" || reduced.matches) continue;
      const { y, z } = item.position;
      drops.set(slot, { item, start: time, y, z, scale: item.scale.clone() });
    }
    wake();
  }
  function wear() {
    const changed = itemSlots.filter((slot) => shown[slot] !== target[slot]);
    const worn = changed.filter((slot) => target[slot] !== "none").at(-1);
    const reshaped = shown.shape !== target.shape;
    if (worn || reshaped) play("hop");
    else if (changed.length) play("nod");
    put(target);
    if (!worn) return;
    feel("happy", 1.1);
    if (worn === "head" || worn === "face" || worn === "hand")
      after(HABIT_DELAY, () => character.gearHabit(worn));
  }
  function fall(slot: ItemSlot, { item, start, y, z, scale }: Drop) {
    const progress = reduced.matches ? 1 : Math.min(1, (time - start) / DROP_TIME);
    const left = 1 - settle(progress);
    if (slot === "top" || slot === "head") item.position.y = y + left * 0.3;
    else item.position.z = z + left * 0.18;
    if (slot === "hand") item.scale.copy(scale).multiplyScalar(1 - 0.4 * left);
    if (progress === 1) drops.delete(slot);
  }

  function spin(step: number, ease: number) {
    if (swirl) {
      const progress = reduced.matches ? 1 : Math.min(1, (time - swirl.start) / SWIRL_TIME);
      if (!swirl.swapped && progress >= SWIRL_SWAP) {
        swirl.swapped = true;
        put(target);
      }
      yaw = swirl.from + FULL_TURN * glide(progress);
      if (progress < 1) return;
      yaw -= FULL_TURN;
      swirl = null;
      homing = true;
    } else if (homing) {
      if (!held) yaw += (FRAMING[view].yaw - yaw) * ease;
    } else if (!held) {
      yaw += speed * step;
      speed *= Math.exp(-step * 3.2);
    }
  }
  function frame() {
    const inset = options.inset?.(height) ?? { top: 0, bottom: 0 };
    const free = Math.max(80, height - inset.top - inset.bottom);
    const fit = Math.max(at.half, (at.half * NARROW) / Math.max(width / free, 0.2)) / (options.zoom ?? 1);
    const half = (fit * height) / free;
    const reach = (half * width) / height;
    Object.assign(camera, { left: -reach, right: reach, top: half, bottom: -half });
    const lift = ((inset.top - inset.bottom) / height + (options.lift ?? 0)) * half;
    camera.position.set(0.25, at.y + 0.92 + lift, 4.4);
    camera.lookAt(0, at.y + lift, 0);
    camera.updateProjectionMatrix();
  }
  function draw(step: number) {
    if (lost || disposed) return;
    const ease = reduced.matches ? 1 : 1 - Math.exp(-step * 7.5);
    at.y += (FRAMING[view].y - at.y) * ease;
    at.half += (FRAMING[view].half - at.half) * ease;
    spin(step, ease);
    table.rotation.y = yaw;
    if (calmAt && time > calmAt) {
      calmAt = 0;
      character.setExpression("neutral");
    }
    character.update(reduced.matches ? STILL_TIME : time);
    for (const [slot, drop] of drops) fall(slot, drop);
    frame();
    renderer.render(scene, camera);
  }
  function keepPace(interval: number) {
    if (interval > 2) return;
    paceAverage += (interval - paceAverage) / Math.min(++paceFrames, PACE_FRAMES);
    if (paceFrames < PACE_FRAMES || paceAverage < SLOW_FRAME || ratio <= LOWEST_RATIO) return;
    ratio = Math.max(LOWEST_RATIO, ratio * 0.62);
    paceFrames = paceAverage = 0;
    renderer.setPixelRatio(ratio);
  }
  function tick() {
    const now = performance.now() / 1000;
    const interval = Math.max(0, now - last);
    last = now;
    const step = Math.min(LONGEST_STEP, interval);
    time += step;
    keepPace(interval);
    const due = cues.filter((cue) => cue.at <= time);
    cues = cues.filter((cue) => cue.at > time);
    for (const cue of due) cue.run();
    draw(step);
    if (reduced.matches && time > awake) halt();
  }
  function halt() {
    looping = false;
    renderer.setAnimationLoop(null);
  }
  function wake(seconds = 0) {
    awake = Math.max(awake, time + seconds);
    if (looping || paused || lost || disposed) return;
    looping = true;
    last = performance.now() / 1000;
    renderer.setAnimationLoop(tick);
  }

  function measure() {
    const box = canvas.getBoundingClientRect();
    if (!box.width || !box.height) return false;
    width = box.width;
    height = box.height;
    renderer.setSize(width, height, false);
    return true;
  }
  function onLost(event: Event) {
    event.preventDefault();
    lost = true;
    halt();
    options.onContextLoss?.(true);
  }
  function onRestored() {
    lost = false;
    options.onContextLoss?.(false);
    wake();
  }
  function stopSwirl() {
    if (!swirl) return;
    if (!swirl.swapped) put(target);
    swirl = null;
    yaw = nearest(yaw);
    homing = true;
  }
  const onPreference = () => wake();
  canvas.addEventListener("webglcontextlost", onLost);
  canvas.addEventListener("webglcontextrestored", onRestored);
  reduced.addEventListener("change", onPreference);
  const observer = new ResizeObserver(() => {
    if (measure()) draw(0);
  });
  observer.observe(canvas);
  measure();
  hold();
  wake();

  return {
    show(next, cue = "wear") {
      if (sameAppearance(next, target)) return;
      stopSwirl();
      cues = [];
      target = next;
      if (cue === "wear" || reduced.matches) return wear();
      swirl = { start: time, from: yaw, swapped: false };
      held = false;
      after(SWIRL_TIME, () => {
        feel("happy", 1.2);
        play("cheer");
      });
    },
    arrive(next) {
      cues = [];
      target = next;
      if (reduced.matches) return put(next);
      let dressed: Appearance = { ...next, ...BARE };
      put(dressed);
      let delay = ARRIVAL_DELAY;
      for (const slot of WEAR_ORDER) {
        if (next[slot] === "none") continue;
        const step = (dressed = { ...dressed, [slot]: next[slot] });
        after(delay, () => {
          if (slot === "hand") play("nod");
          put(step);
        });
        delay += ARRIVAL_STEP;
      }
      after(delay, () => {
        feel("happy", 1.6);
        play("cheer");
      });
    },
    aim(next) {
      if (next === view) return;
      if (next === "hand" || view === "hand") play("nod");
      view = next;
      homing = true;
      speed = 0;
      hold();
      wake();
    },
    paintGround(colors) {
      ground.paint(colors);
      wake();
    },
    pause(on) {
      paused = on;
      if (on) halt();
      else wake();
    },
    turn(radians) {
      held = true;
      homing = false;
      yaw += radians;
      wake();
    },
    release(velocity = 0) {
      held = false;
      speed = reduced.matches ? 0 : T.MathUtils.clamp(velocity, -TOP_SPEED, TOP_SPEED);
    },
    nudge(direction) {
      homing = false;
      if (reduced.matches) yaw += direction * 0.5;
      else speed = direction * 1.7;
      wake();
    },
    face() {
      yaw = nearest(yaw);
      held = false;
      homing = true;
      wake();
    },
    gaze(x, y) {
      if (!reduced.matches) character.setGaze({ x, y, source: "pointer" });
    },
    greet() {
      after(GREETING_DELAY, () => {
        feel("happy", 1.5);
        play("wave");
      });
    },
    poke() {
      const [gesture, expression] = POKES[pokes++ % POKES.length];
      feel(expression, 1.7);
      play(gesture);
    },
    cheer() {
      feel("happy", 1.6);
      play("cheer");
    },
    dispose() {
      if (disposed) return;
      halt();
      disposed = true;
      observer.disconnect();
      reduced.removeEventListener("change", onPreference);
      canvas.removeEventListener("webglcontextlost", onLost);
      canvas.removeEventListener("webglcontextrestored", onRestored);
      character.dispose();
      ground.dispose();
      kit.dispose();
      key.shadow.dispose();
      environment.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
}
