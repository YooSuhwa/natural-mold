import * as T from "three";
import { defaultAppearance, type Appearance, type Expression } from "../appearance";
import { bodyDimensions } from "../character/shape";
import { createEmployee } from "../character/model";
import { MoldyKit } from "../kit";

export type StagePreset = "editor" | "login";

interface PresetSpec {
  turntable: boolean;
  camera: readonly [number, number, number];
  target: readonly [number, number, number];
  halfHeight(aspect: number): number;
  maxDpr: number;
  onDemand: boolean;
  failIfMajorPerformanceCaveat: boolean;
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
  },
  login: {
    turntable: false,
    camera: [0, 1.42, 4.2],
    target: [0, 0.69, 0],
    halfHeight: (aspect) => Math.max(1.2, 1.2 / aspect),
    maxDpr: 1.5,
    onDemand: true,
    failIfMajorPerformanceCaveat: true,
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
  time?: number;
  clock?: () => number;
  onContextLoss?: (lost: boolean) => void;
}

export type MoldyCharacter = ReturnType<typeof createEmployee>;

export interface MoldyStage {
  readonly canvas: HTMLCanvasElement;
  readonly character: MoldyCharacter | null;
  readonly contextLost: boolean;
  show(id: string, appearance?: Appearance): MoldyCharacter;
  setAppearance(appearance: Appearance): void;
  setExpression(expression: Expression): void;
  render(): void;
  dispose(): void;
}

export function stageEnvironment() {
  const sky = document.createElement("canvas");
  sky.width = 256;
  sky.height = 128;
  const c = sky.getContext("2d")!;
  const room = c.createLinearGradient(0, 0, 0, 128);
  room.addColorStop(0, "#e6e4dc");
  room.addColorStop(0.48, "#b9ab97");
  room.addColorStop(1, "#6f5844");
  c.fillStyle = room;
  c.fillRect(0, 0, 256, 128);
  const reflection = new T.CanvasTexture(sky);
  reflection.colorSpace = T.SRGBColorSpace;
  reflection.mapping = T.EquirectangularReflectionMapping;
  return reflection;
}

function fitShape(character: MoldyCharacter, appearance: Appearance) {
  const { widthScale, heightScale } = bodyDimensions(appearance.shape);
  character.root.scale.set(widthScale, heightScale, widthScale);
}

export function createStage(
  preset: StagePreset,
  canvas: HTMLCanvasElement,
  options: StageOptions = {},
): MoldyStage {
  const spec = PRESETS[preset];
  if (!spec) throw new Error(`Unknown stage preset: ${preset}`);
  const renderer = new T.WebGLRenderer({
    canvas,
    antialias: true,
    alpha: true,
    failIfMajorPerformanceCaveat: options.failIfMajorPerformanceCaveat ?? spec.failIfMajorPerformanceCaveat,
  });
  const ownsKit = !options.kit;
  const kit = options.kit ?? new MoldyKit();
  const ownsEnvironment = !options.environment;
  const environment = options.environment ?? stageEnvironment();
  renderer.setClearColor(0x000000, 0);
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, options.maxDpr ?? spec.maxDpr));
  renderer.toneMapping = T.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = T.VSMShadowMap;

  const scene = new T.Scene();
  const turntable = kit.group(scene);
  scene.environment = environment;
  scene.environmentIntensity = 0.45;

  const key = new T.DirectionalLight(0xfff4de, 2.6);
  key.position.set(-2.2, 4, 3.5);
  key.castShadow = true;
  key.shadow.mapSize.set(512, 512);
  Object.assign(key.shadow.camera, {
    left: -2,
    right: 2,
    top: 2.4,
    bottom: -2,
    near: 0.2,
    far: 10,
  });
  key.shadow.camera.updateProjectionMatrix();
  key.shadow.bias = -0.001;
  key.shadow.normalBias = 0.014;
  key.shadow.radius = 4;
  const rim = new T.DirectionalLight(0xf7e6c6, 1.4);
  rim.position.set(2, 3, -2);
  scene.add(new T.HemisphereLight(0xfff7e7, 0xd5ba99, 1.45), key, rim);

  if (spec.turntable) {
    kit.cylinder(turntable, "#bb9671", 1.12, 1.07, 0.09, 0, -0.105, 0);
    kit.cylinder(turntable, "#e7cbaa", 1.14, 1.14, 0.075, 0, -0.038, 0);
  }
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 20);
  camera.position.set(...spec.camera);
  camera.lookAt(...spec.target);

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
    renderer.render(scene, camera);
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
    draw(performance.now());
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
      draw(performance.now());
      wake();
      return character;
    },
    setAppearance(appearance) {
      if (!character) return;
      fitShape(character, appearance);
      character.setAppearance(appearance);
      draw(performance.now());
    },
    setExpression(expression) {
      character?.setExpression(expression);
      draw(performance.now());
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
