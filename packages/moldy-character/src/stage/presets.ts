import * as T from "three";
import { defaultAppearance, type Appearance, type Expression } from "../appearance";
import { createEmployee } from "../character/model";
import { MoldyKit } from "../kit";
import { createRenderer, fitShape, lightScene, stageEnvironment, type MoldyCharacter } from "./scene";

export type StagePreset = "editor" | "login" | "avatar";

interface PresetSpec {
  turntable: boolean;
  camera: readonly [number, number, number];
  target: readonly [number, number, number];
  halfHeight(aspect: number): number;
  maxDpr: number;
  onDemand: boolean;
  failIfMajorPerformanceCaveat: boolean;
  shadowMap: number;
  framing?: boolean;
}

const PRESETS: Record<StagePreset, PresetSpec> = {
  editor: {
    turntable: true,
    camera: [0.85, 1.86, 4.2],
    target: [0, 1.07, 0],
    halfHeight: (aspect) => Math.max(1.52, 1.3 / aspect),
    maxDpr: 2,
    onDemand: false,
    failIfMajorPerformanceCaveat: false,
    shadowMap: 512,
  },
  login: {
    turntable: false,
    camera: [0, 1.42, 4.2],
    target: [0, 0.69, 0],
    halfHeight: (aspect) => Math.max(1.2, 1.2 / aspect),
    maxDpr: 1.5,
    onDemand: true,
    failIfMajorPerformanceCaveat: true,
    shadowMap: 512,
  },
  avatar: {
    turntable: false,
    camera: [0.5, 1.98, 4.2],
    target: [0, 1.32, 0],
    halfHeight: () => 1.19,
    maxDpr: 1,
    onDemand: true,
    failIfMajorPerformanceCaveat: false,
    shadowMap: 1024,
    framing: true,
  },
};

const BLINK_PERIOD = 4.1;
const BLINK_FRAMES = 0.16;

export interface StageOptions {
  kit?: MoldyKit;
  environment?: T.Texture;
  maxDpr?: number;
  onDemand?: boolean;
  failIfMajorPerformanceCaveat?: boolean;
  size?: { width: number; height: number };
  background?: string;
  time?: number;
  clock?: () => number;
  manual?: boolean;
  turntable?: boolean;
  onContextLoss?: (lost: boolean) => void;
}

export interface MoldyStage {
  readonly canvas: HTMLCanvasElement;
  readonly character: MoldyCharacter | null;
  readonly contextLost: boolean;
  show(id: string, appearance?: Appearance): MoldyCharacter;
  setAppearance(appearance: Appearance): void;
  setExpression(expression: Expression): void;
  setBackground(color: string | null): void;
  render(): void;
  dispose(): void;
}

export const AVATAR_FRAMING = {
  topMargin: 0.06,
  mouthAboveCenter: 0,
  minHalfHeight: 0.8,
} as const;

const framingCorner = new T.Vector3();
const framingBox = new T.Box3();
const framingMouth = new T.Vector3();

function avatarFrame(character: MoldyCharacter, camera: T.OrthographicCamera, target: T.Vector3) {
  character.root.updateMatrixWorld(true);
  const up = new T.Vector3(0, 1, 0).applyQuaternion(camera.quaternion);
  let top = -Infinity;
  character.root.traverseVisible((object) => {
    const mesh = object as T.Mesh;
    if (!mesh.isMesh || !mesh.geometry) return;
    if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
    framingBox.copy(mesh.geometry.boundingBox!).applyMatrix4(mesh.matrixWorld);
    for (let corner = 0; corner < 8; corner++) {
      framingCorner.set(
        corner & 1 ? framingBox.max.x : framingBox.min.x,
        corner & 2 ? framingBox.max.y : framingBox.min.y,
        corner & 4 ? framingBox.max.z : framingBox.min.z,
      );
      top = Math.max(top, framingCorner.dot(up));
    }
  });
  const mouth = character.mouthPoint(framingMouth).dot(up);
  const scale = character.root.scale.y / 1.32;
  const { topMargin, mouthAboveCenter, minHalfHeight } = AVATAR_FRAMING;
  const halfHeight = Math.max(minHalfHeight * scale, (top - mouth) / (1 - topMargin - mouthAboveCenter));
  const center = top - (1 - topMargin) * halfHeight;
  const shift = center - target.dot(up);
  camera.position.addScaledVector(up, shift);
  target.addScaledVector(up, shift);
  camera.left = -halfHeight;
  camera.right = halfHeight;
  camera.top = halfHeight;
  camera.bottom = -halfHeight;
  camera.updateProjectionMatrix();
}

export function createStage(
  preset: StagePreset,
  canvas: HTMLCanvasElement,
  options: StageOptions = {},
): MoldyStage {
  const spec = PRESETS[preset];
  if (!spec) throw new Error(`Unknown stage preset: ${preset}`);
  const renderer = createRenderer(canvas, {
    dpr: Math.min(window.devicePixelRatio || 1, options.maxDpr ?? spec.maxDpr),
    background: options.background,
    failIfMajorPerformanceCaveat: options.failIfMajorPerformanceCaveat ?? spec.failIfMajorPerformanceCaveat,
  });
  const ownsKit = !options.kit;
  const kit = options.kit ?? new MoldyKit();
  const ownsEnvironment = !options.environment;
  const environment = options.environment ?? stageEnvironment();

  const scene = new T.Scene();
  const turntable = kit.group(scene);
  const key = lightScene(scene, environment, { size: spec.shadowMap, radius: 4 });

  if (options.turntable ?? spec.turntable) {
    kit.cylinder(turntable, "#bb9671", 1.12, 1.07, 0.09, 0, -0.105, 0);
    kit.cylinder(turntable, "#e7cbaa", 1.14, 1.14, 0.075, 0, -0.038, 0);
  }
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 20);
  const aim = new T.Vector3(...spec.target);
  camera.position.set(...spec.camera);
  camera.lookAt(aim);
  function frame() {
    if (!spec.framing || !character) return;
    camera.position.set(...spec.camera);
    aim.set(...spec.target);
    camera.lookAt(aim);
    avatarFrame(character, camera, aim);
  }

  let character: MoldyCharacter | null = null;
  let lost = false;
  let disposed = false;
  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const onDemand = options.onDemand ?? spec.onDemand;
  const live = preset === "login" && options.time === undefined && !options.clock;
  let waking = false;
  let wakeUntil = 0;
  let blinkTimer: ReturnType<typeof setTimeout> | undefined;
  let unsubscribe: (() => void) | null = null;
  const clock = () => performance.now() / 1000;

  function fit(width: number, height: number) {
    if (!width || !height) return;
    const aspect = width / height;
    const halfHeight = spec.halfHeight(aspect);
    camera.left = -halfHeight * aspect;
    camera.right = halfHeight * aspect;
    camera.top = halfHeight;
    camera.bottom = -halfHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(width, height, false);
  }
  function draw(milliseconds: number) {
    if (lost || disposed || (!options.size && document.hidden)) return;
    const time =
      options.clock?.() ??
      options.time ??
      (live ? milliseconds / 1000 : motion.matches ? 0.5 : milliseconds / 1000);
    character?.update(time);
    frame();
    renderer.render(scene, camera);
  }
  function changed() {
    if (!options.manual) draw(performance.now());
  }
  function resize() {
    const { width, height } = canvas.getBoundingClientRect();
    if (!width || !height) return;
    fit(width, height);
    draw(performance.now());
  }
  function scheduleBlink(seconds: number) {
    clearTimeout(blinkTimer);
    if (!live || lost || disposed || document.hidden) return;
    const blink = (Math.floor(seconds / BLINK_PERIOD) + 1) * BLINK_PERIOD;
    const settle = character?.wakeAt() ?? Infinity;
    const next = Math.min(blink, settle > seconds ? settle : blink);
    blinkTimer = setTimeout(() => wake(next === blink ? BLINK_FRAMES : 0), Math.max(0, (next - seconds) * 1000));
  }
  function tick(milliseconds: number) {
    draw(milliseconds);
    const seconds = milliseconds / 1000;
    if (character?.busy(seconds) || seconds < wakeUntil) return;
    renderer.setAnimationLoop(null);
    waking = false;
    scheduleBlink(seconds);
  }
  function wake(seconds = 0) {
    if (!live || lost || disposed || document.hidden) return;
    wakeUntil = Math.max(wakeUntil, clock() + seconds);
    if (waking) return;
    waking = true;
    clearTimeout(blinkTimer);
    renderer.setAnimationLoop(tick);
  }
  function schedule() {
    if (live) {
      if (document.hidden || lost) {
        if (document.hidden) character?.cancelTyping();
        renderer.setAnimationLoop(null);
        waking = false;
        clearTimeout(blinkTimer);
      } else wake();
      return;
    }
    const animate = !onDemand && !lost && !document.hidden && !motion.matches;
    renderer.setAnimationLoop(animate ? draw : null);
    changed();
  }
  function onLost(event: Event) {
    event.preventDefault();
    lost = true;
    renderer.setAnimationLoop(null);
    waking = false;
    clearTimeout(blinkTimer);
    options.onContextLoss?.(true);
  }
  function onRestored() {
    lost = false;
    options.onContextLoss?.(false);
    if (options.size) draw(performance.now());
    else resize();
    schedule();
  }
  canvas.addEventListener("webglcontextlost", onLost);
  canvas.addEventListener("webglcontextrestored", onRestored);
  const observer = options.size ? null : new ResizeObserver(resize);
  observer?.observe(canvas);
  document.addEventListener("visibilitychange", schedule);
  motion.addEventListener("change", schedule);
  if (options.size) fit(options.size.width, options.size.height);
  else resize();
  schedule();

  return {
    canvas,
    get character() {
      return character;
    },
    get contextLost() {
      return lost || renderer.getContext().isContextLost();
    },
    show(id, appearance = defaultAppearance(id)) {
      unsubscribe?.();
      character?.dispose();
      character = createEmployee(
        kit,
        turntable,
        id,
        appearance,
        live
          ? { clock, reducedMotion: () => motion.matches }
          : options.clock
            ? { clock: options.clock }
            : {},
      );
      fitShape(character, appearance);
      unsubscribe = live ? character.onMotion(() => wake()) : null;
      changed();
      wake();
      return character;
    },
    setAppearance(appearance) {
      if (!character) return;
      fitShape(character, appearance);
      character.setAppearance(appearance);
      changed();
    },
    setBackground(color) {
      if (color) renderer.setClearColor(color, 1);
      else renderer.setClearColor(0x000000, 0);
      changed();
    },
    setExpression(expression) {
      character?.setExpression(expression);
      changed();
    },
    render() {
      draw(performance.now());
      wake();
    },
    dispose() {
      if (disposed) return;
      disposed = true;
      observer?.disconnect();
      document.removeEventListener("visibilitychange", schedule);
      motion.removeEventListener("change", schedule);
      canvas.removeEventListener("webglcontextlost", onLost);
      canvas.removeEventListener("webglcontextrestored", onRestored);
      renderer.setAnimationLoop(null);
      clearTimeout(blinkTimer);
      unsubscribe?.();
      unsubscribe = null;
      character?.dispose();
      character = null;
      if (ownsKit) kit.dispose();
      key.shadow.dispose();
      if (ownsEnvironment) environment.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
}
