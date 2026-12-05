import {
  CanvasTexture,
  LatheGeometry,
  MeshStandardMaterial,
  PlaneGeometry,
  SRGBColorSpace,
  Vector2,
  type Group,
} from "three";
import { honey } from "./furniture";
import type { ModelKit } from "./model";

function ovalTabletop() {
  const edge = [
    [0, -0.095],
    [0.963, -0.095],
    [0.989, -0.084],
    [1, -0.061],
    [1, 0.054],
    [0.994, 0.076],
    [0.976, 0.091],
    [0.953, 0.095],
    [0, 0.095],
  ];
  const top = new LatheGeometry(
    edge.map(([r, y]) => new Vector2(r, y)),
    64,
  );
  // Project the timber across the slab so the grain continues around its lip.
  const { position, uv } = top.attributes;
  for (let i = 0; i < position.count; i++) {
    uv.setXY(i, position.getX(i) / 2 + 0.5, position.getZ(i) / 2 + 0.5);
  }
  return top;
}

function keyboardFinish() {
  const panel = document.createElement("canvas");
  panel.width = 256;
  panel.height = 160;
  const ctx = panel.getContext("2d")!;
  ctx.fillStyle = "#88968c";
  ctx.fillRect(0, 0, 256, 160);
  ctx.fillStyle = "#495b56";
  for (let row = 0; row < 4; row++) {
    for (let col = 0; col < 12; col++) {
      ctx.fillRect(9 + 20 * col + (row % 2) * 3, 12 + 17 * row, 16, 13);
    }
  }
  ctx.fillRect(69, 80, 118, 12);
  ctx.strokeStyle = "#62776d";
  ctx.lineWidth = 2;
  ctx.strokeRect(83, 103, 90, 45);
  const map = new CanvasTexture(panel);
  map.colorSpace = SRGBColorSpace;
  map.anisotropy = 4;
  return new MeshStandardMaterial({ map, roughness: 0.54, metalness: 0.12 });
}

function screenFinish() {
  const pane = document.createElement("canvas");
  pane.width = 192;
  pane.height = 128;
  const ctx = pane.getContext("2d")!;
  const reflection = ctx.createLinearGradient(0, 0, 174, 102);
  reflection.addColorStop(0, "#849c96");
  reflection.addColorStop(0.43, "#576e69");
  reflection.addColorStop(0.46, "#4d6561");
  reflection.addColorStop(1, "#344a47");
  ctx.fillStyle = reflection;
  ctx.fillRect(0, 0, pane.width, pane.height);
  const map = new CanvasTexture(pane);
  map.colorSpace = SRGBColorSpace;
  return new MeshStandardMaterial({ map, roughness: 0.2, metalness: 0.2 });
}

export function meetingTabletop(k: ModelKit, meeting: Group) {
  k.shape(
    meeting,
    "meeting-tabletop",
    ovalTabletop,
    honey,
    0,
    1.12,
    0,
  ).scale.set(2.3, 1, 0.95);

  const laptop = k.group(meeting, 0.38, 1.22, -0.05);
  laptop.rotation.y = -0.28;
  k.box(laptop, "#88968c", 0.85, 0.046, 0.58, 0, 0.024, 0);
  const keys = k.shape(
    laptop,
    "laptop-keyboard",
    () => new PlaneGeometry(0.79, 0.51),
    "#88968c",
    0,
    0.048,
    0,
  );
  keys.rotation.x = -Math.PI / 2;
  keys.material = k.surface("meeting-keyboard", keyboardFinish);
  const lid = k.group(laptop, 0, 0.05, -0.27);
  lid.rotation.x = -0.16;
  k.box(lid, "#435451", 0.85, 0.56, 0.055, 0, 0.28, 0);
  const screen = k.box(lid, "#52665e", 0.76, 0.47, 0.015, 0, 0.28, 0.034);
  screen.material = k.surface("meeting-screen", screenFinish);
}
