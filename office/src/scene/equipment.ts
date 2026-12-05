import {
  Group,
  Mesh,
  PlaneGeometry,
  MeshStandardMaterial,
  PointLight,
  type MeshBasicMaterial,
} from "three";
import { ModelKit } from "./model";
import type { Daypart } from "./daypart";
import { honey, oak } from "./furniture";

export { arcade, pingPong } from "./games";

export function printerBench(k: ModelKit, g: Group) {
  // Printed sheets, a desktop printer and drawers share the back-wall bench.
  k.box(g, honey, 2.7, 1.08, 0.91, 0, 0.54, 0);
  for (const x of [-0.66, 0.66])
    for (const y of [0.28, 0.76]) {
      k.box(g, oak, 1.15, 0.39, 0.08, x, y, 0.46);
      k.box(g, "#ba945b", 0.22, 0.044, 0.055, x, y, 0.52);
    }
  k.box(g, "#7a8382", 0.86, 0.31, 0.57, -0.17, 1.24, 0);
  k.box(g, "#dedbc7", 0.74, 0.14, 0.52, -0.17, 1.47, -0.02);
  k.box(g, "#f6ebcd", 0.57, 0.03, 0.23, -0.17, 1.26, 0.36);
  const feed = k.group(g, -0.18, 1.53, -0.18);
  feed.rotation.x = -0.4;
  k.box(feed, "#dedac3", 0.68, 0.38, 0.045, 0, 0.15, 0);
  k.box(feed, "#f3e7cc", 0.51, 0.4, 0.016, 0, 0.25, 0.03);
}

export function serverRack(k: ModelKit, g: Group) {
  // The steel plinth bears the case directly on the finished floor.
  k.box(g, "#263037", 1.16, 0.12, 0.96, 0, 0.06, 0, 0.025);
  k.box(g, "#364047", 1.12, 1.92, 0.87, 0, 1.08, 0, 0.065);
  k.box(g, "#273439", 0.96, 1.71, 0.04, 0, 1.08, 0.44);
  for (let i = 0; i < 6; i++) {
    const y = 0.39 + i * 0.265;
    k.box(g, "#536064", 0.87, 0.18, 0.048, 0, y, 0.46);
    for (let n = 0; n < 4; n++)
      k.box(
        g,
        "#2d3b3f",
        0.34,
        0.017,
        0.02,
        -0.1,
        y - 0.045 + n * 0.03,
        0.488,
        0,
      );
    k.oval(
      g,
      i % 3 ? "#97cf93" : "#d4b566",
      0.028,
      0.028,
      0.014,
      0.3,
      y,
      0.496,
    );
  }
}

export function boardNotes(k: ModelKit, board: Group) {
  const g = k.group(board);
  for (const [x, y, color] of [
    [-1.22, 2.52, "#e9c376"],
    [-1.28, 2.03, "#dc9c86"],
    [-0.78, 2.23, "#98bcac"],
  ] as const) {
    k.box(g, color, 0.34, 0.29, 0.018, x, y, 0.183).rotation.z = x * 0.04;
  }
  for (const [x, y] of [
    [-0.32, 2.42],
    [0.27, 2.29],
    [0.88, 2.47],
  ]) {
    k.box(
      g,
      "#577873",
      0.39,
      0.032,
      0.016,
      x + 0.24,
      y - 0.062,
      0.185,
    ).rotation.z = -0.21;
    k.oval(g, "#58796f", 0.094, 0.094, 0.02, x, y, 0.19);
    k.oval(g, "#e6eee1", 0.06, 0.06, 0.02, x, y, 0.203);
  }
  k.box(g, "#7c9691", 0.89, 0.045, 0.018, 0.28, 1.94, 0.183);
  k.box(g, "#a4b2a8", 0.56, 0.036, 0.018, 0.12, 1.79, 0.183);
  k.box(board, oak, 1.5, 0.08, 0.21, 0, 1.43, 0.15);
  return g;
}

export function airlock(k: ModelKit, g: Group) {
  for (const x of [-0.94, 0.94]) k.box(g, oak, 0.12, 2.55, 0.21, x, 1.28, 0);
  k.box(g, honey, 2, 0.14, 0.2, 0, 2.57, 0);
  k.box(g, "#cba078", 1.99, 0.06, 0.42, 0, 0.045, 0);
}

export function officeWindow(
  k: ModelKit,
  wall: Group,
  x: number,
  pane: MeshBasicMaterial,
  section = 0,
) {
  const frame = k.group(wall, x, 2.23, 0.15);
  k.box(frame, "#815631", 3.87, 2.08, 0.18, 0, 0, 0);
  const opening = new PlaneGeometry(3.5, 1.75);
  const uv = opening.getAttribute("uv");
  for (let i = 0; i < uv.count; i++) uv.setX(i, (section + uv.getX(i)) / 3);
  const landscape = new Mesh(opening, pane);
  landscape.position.z = 0.106;
  frame.add(landscape);
  for (const side of [-1, 1]) {
    k.box(frame, oak, 0.145, 1.95, 0.17, side * 1.79, 0, 0.13);
    k.box(frame, "#e6ba81", 0.032, 1.77, 0.06, side * 1.722, 0, 0.201);
    k.box(frame, oak, 3.63, 0.13, 0.18, 0, side * 0.918, 0.13);
  }
  k.box(frame, "#e2aa6d", 0.083, 1.8, 0.13, 0, 0, 0.197);
  k.box(frame, "#c29465", 3.49, 0.06, 0.1, 0, 0.11, 0.174);
  k.box(frame, "#b89453", 0.06, 0.19, 0.075, 0.075, -0.27, 0.24);
  k.box(frame, honey, 4, 0.13, 0.46, 0, -1.015, 0.15);
  k.box(frame, oak, 3.8, 0.09, 0.32, 0, -1.12, 0.12);
  const lamp = k.group(wall, x + 2.26, 2.88, 0.12);
  const plate = k.cylinder(lamp, "#b89453", 0.135, 0.135, 0.058, 0, 0.09, 0.04);
  plate.rotation.x = Math.PI / 2;
  k.box(lamp, "#b89453", 0.05, 0.055, 0.28, 0, 0.09, 0.18);
  k.cylinder(lamp, "#815631", 0.085, 0.16, 0.09, 0, 0.06, 0.3);
  const opal = new MeshStandardMaterial({
    color: "#fff1cf",
    roughness: 0.46,
    emissive: "#ffbb76",
    emissiveIntensity: 0,
  });
  const glass = k.oval(lamp, "#f1dfbe", 0.14, 0.17, 0.14, 0, -0.07, 0.3);
  glass.material = opal;
  // Keep the pool of lamplight in place when the camera hides its cutaway wall.
  const spill = new PointLight(0xffcb87, 0, 12, 2);
  const room = wall.parent!;
  lamp.localToWorld(spill.position.set(0, -0.19, 0.45));
  room.worldToLocal(spill.position);
  room.add(spill);
  spill.visible = false;
  return {
    setDaypart(period: Daypart) {
      const evening = period === "evening",
        night = period === "night";
      opal.emissiveIntensity = night ? 2.4 : evening ? 1.1 : 0;
      spill.visible = night || evening;
      spill.intensity = night ? 15 : 5;
    },
    dispose() {
      opening.dispose();
      opal.dispose();
      spill.removeFromParent();
      spill.dispose();
    },
  };
}
