import * as T from "three";
import type { Appearance } from "../appearance";
import type { createEmployee } from "../character/model";
import { bodyDimensions } from "../character/shape";

export type MoldyCharacter = ReturnType<typeof createEmployee>;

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

export interface RendererSpec {
  dpr: number;
  background?: string;
  failIfMajorPerformanceCaveat?: boolean;
}

export function createRenderer(canvas: HTMLCanvasElement, spec: RendererSpec) {
  const renderer = new T.WebGLRenderer({
    canvas,
    antialias: true,
    alpha: true,
    failIfMajorPerformanceCaveat: spec.failIfMajorPerformanceCaveat ?? false,
  });
  if (spec.background) renderer.setClearColor(spec.background, 1);
  else renderer.setClearColor(0x000000, 0);
  renderer.setPixelRatio(spec.dpr);
  renderer.toneMapping = T.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = T.VSMShadowMap;
  return renderer;
}

export interface ShadowSpec {
  size: number;
  radius: number;
  blurSamples?: number;
}

export function lightScene(scene: T.Scene, environment: T.Texture, shadow: ShadowSpec) {
  scene.environment = environment;
  scene.environmentIntensity = 0.45;
  const key = new T.DirectionalLight(0xfff4de, 2.6);
  key.position.set(-2.2, 4, 3.5);
  key.castShadow = true;
  key.shadow.mapSize.set(shadow.size, shadow.size);
  Object.assign(key.shadow.camera, { left: -2, right: 2, top: 2.4, bottom: -2, near: 0.2, far: 10 });
  key.shadow.camera.updateProjectionMatrix();
  key.shadow.bias = -0.001;
  key.shadow.normalBias = 0.014;
  key.shadow.radius = shadow.radius;
  if (shadow.blurSamples) key.shadow.blurSamples = shadow.blurSamples;
  const rim = new T.DirectionalLight(0xf7e6c6, 1.4);
  rim.position.set(2, 3, -2);
  scene.add(new T.HemisphereLight(0xfff7e7, 0xd5ba99, 1.45), key, rim);
  return key;
}

export function fitShape(character: MoldyCharacter, appearance: Appearance) {
  const { widthScale, heightScale } = bodyDimensions(appearance.shape);
  character.root.scale.set(widthScale, heightScale, widthScale);
}
