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
  const shell = "#394249";
  const steel = k.surface("server-brushed-steel", () => new MeshStandardMaterial({
    color: "#626f75", metalness: 0.46, roughness: 0.53,
  }));
  const bezel = k.surface("server-bezel", () => new MeshStandardMaterial({
    color: "#535e67", metalness: 0.23, roughness: 0.47,
  }));
  g.name = "office-server-rack";
  k.box(g, "#263037", 1.4, 0.15, 1.11, 0, 0.075, 0, 0.042);
  k.box(g, shell, 1.31, 2.66, 1.0, 0, 1.48, 0, 0.06);
  k.box(g, "#738087", 1.31, 0.072, 1.0, 0, 2.79, 0.02, 0.027).material = steel;
  k.box(g, "#252c33", 1.14, 2.38, 0.043, 0, 1.48, 0.516, 0.008);
  for (const x of [-0.55, 0.55])
    k.box(g, "#6f7c81", 0.055, 2.35, 0.055, x, 1.46, 0.55, 0.009).material = steel;
  const lamps: Array<{ paint: MeshStandardMaterial; offset: number }> = [];
  for (let row = 0; row < 7; row++) {
    const y = 0.49 + row * 0.314;
    k.box(g, "#535e67", 0.97, 0.258, 0.072, 0, y, 0.535, 0.023).material = bezel;
    k.box(g, "#2d373e", 0.415, 0.134, 0.015, -0.16, y, 0.581, 0.018);
    for (const z of [-0.043, 0, 0.043])
      k.box(g, "#778389", 0.37, 0.01, 0.016, -0.16, y + z, 0.591, 0.002);
    k.box(g, "#a1abad", 0.06, 0.13, 0.055, 0.413, y, 0.605, 0.01).material = steel;
    k.box(g, "#29363d", 0.248, 0.089, 0.024, 0.217, y, 0.586, 0.017);
    for (let led = 0; led < 2; led++) {
      const color = led === 0 ? "#91db96" : "#65cddd";
      const paint = k.surface(`server-led-${row}-${led}`, () => new MeshStandardMaterial({
        color, emissive: color, emissiveIntensity: 0.38, roughness: 0.48,
      }));
      const light = k.box(g, color, 0.064, 0.037, 0.012, 0.156 + led * 0.12, y, 0.603, 0.007);
      light.material = paint;
      light.castShadow = false;
      lamps.push({ paint, offset: led === 0 && row % 2 === 0 ? 0 : 1 + row * 0.57 + led * 0.23 });
    }
  }
  // The rack is scenery. These small lenses never report room or server health.
  return {
    tick(time: number, reducedMotion: boolean) {
      for (const { paint, offset } of lamps) {
        const pulse = !reducedMotion && offset ? Math.max(0, Math.sin(time / offset + offset * 3)) : 0;
        paint.emissiveIntensity = 0.38 + 0.25 * pulse ** 5;
      }
    },
  };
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
