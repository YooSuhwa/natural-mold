import * as T from "three";
import { defaultAppearance, type Appearance, type Expression } from "../appearance";
import { bodyDimensions } from "../character/shape";
import { createEmployee } from "../character/model";
import { MoldyKit } from "../kit";

export type StagePreset = "editor";

export interface StageOptions {
  kit?: MoldyKit;
  environment?: T.Texture;
  maxDpr?: number;
  onDemand?: boolean;
  failIfMajorPerformanceCaveat?: boolean;
  size?: { width: number; height: number };
  time?: number;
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
  if (preset !== "editor") throw new Error(`Unknown stage preset: ${preset}`);
  const renderer = new T.WebGLRenderer({
    canvas,
    antialias: true,
    alpha: true,
    failIfMajorPerformanceCaveat: options.failIfMajorPerformanceCaveat ?? false,
  });
  const ownsKit = !options.kit;
  const kit = options.kit ?? new MoldyKit();
  const ownsEnvironment = !options.environment;
  const environment = options.environment ?? stageEnvironment();
  renderer.setClearColor(0x000000, 0);
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, options.maxDpr ?? 2));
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

  kit.cylinder(turntable, "#bb9671", 1.12, 1.07, 0.09, 0, -0.105, 0);
  kit.cylinder(turntable, "#e7cbaa", 1.14, 1.14, 0.075, 0, -0.038, 0);
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 20);
  camera.position.set(0.85, 1.86, 4.2);
  camera.lookAt(0, 1.07, 0);

  let character: MoldyCharacter | null = null;
  let lost = false;
  let disposed = false;
  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const onDemand = options.onDemand ?? false;

  function fit(width: number, height: number) {
    if (!width || !height) return;
    const aspect = width / height;
    const halfHeight = Math.max(1.52, 1.3 / aspect);
    camera.left = -halfHeight * aspect;
    camera.right = halfHeight * aspect;
    camera.top = halfHeight;
    camera.bottom = -halfHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(width, height, false);
  }
  function draw(milliseconds: number) {
    if (lost || disposed || (!options.size && document.hidden)) return;
    const time = options.time ?? (motion.matches ? 0.5 : milliseconds / 1000);
    character?.update(time);
    renderer.render(scene, camera);
  }
  function resize() {
    const { width, height } = canvas.getBoundingClientRect();
    if (!width || !height) return;
    fit(width, height);
    draw(performance.now());
  }
  function schedule() {
    const animate = !onDemand && !lost && !document.hidden && !motion.matches;
    renderer.setAnimationLoop(animate ? draw : null);
    draw(performance.now());
  }
  function onLost(event: Event) {
    event.preventDefault();
    lost = true;
    renderer.setAnimationLoop(null);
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
      character?.dispose();
      character = createEmployee(kit, turntable, id, appearance);
      fitShape(character, appearance);
      draw(performance.now());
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
