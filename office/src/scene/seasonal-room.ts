import * as T from "three";
import type { ModelKit } from "./model";
import type { OfficeSkin } from "./office-skin";

type Palette = { cord: string; bulbs: readonly string[] };
const christmasLights = { cord: "#3c5541", bulbs: ["#ffcb74", "#ffc3a0"] };
const halloweenLights = { cord: "#634050", bulbs: ["#ff9d42", "#cb7fb7"] };

function bulb(k: ModelKit, parent: T.Group, color: string, x: number, y: number, z: number, size: number) {
  const glass = k.oval(parent, color, size, size * 1.15, size, x, y, z);
  glass.material = k.surface("seasonal-bulb-" + color, () => new T.MeshStandardMaterial({
    color,
    emissive: color,
    emissiveIntensity: 0.52,
    roughness: 0.32,
  }));
  glass.castShadow = false;
}

function cord(k: ModelKit, parent: T.Group, a: T.Vector3, b: T.Vector3, color: string, width: number) {
  const middle = a.clone().lerp(b, 0.5);
  const link = k.cylinder(parent, color, width, width, 1, middle.x, middle.y, middle.z);
  const direction = b.clone().sub(a);
  link.scale.y = direction.length();
  link.quaternion.setFromUnitVectors(new T.Vector3(0, 1, 0), direction.normalize());
  link.castShadow = false;
}

function garland(k: ModelKit, parent: T.Group, x: number, y: number, z: number, width: number, palette: Palette, flags: boolean) {
  const points = Array.from({ length: 15 }, (_, i) => {
    const phase = i / 14;
    return new T.Vector3(x + (phase - 0.5) * width, y - Math.sin(phase * Math.PI) * 0.42, z);
  });
  for (let i = 1; i < points.length; i++) {
    const point = points[i];
    cord(k, parent, points[i - 1], point, palette.cord, flags ? 0.021 : 0.038);
    if (flags && i % 2) {
      const flag = k.cylinder(parent, i % 4 === 1 ? "#aa522d" : "#69445f", 0, 0.135, 0.25,
        point.x, point.y - 0.14, point.z);
      flag.scale.z = 0.19;
      flag.rotation.z = Math.PI;
    } else {
      bulb(k, parent, palette.bulbs[i % palette.bulbs.length], point.x, point.y - 0.045, point.z + 0.04, 0.045);
      if (!flags) {
        const needle = k.oval(parent, i % 2 ? "#456347" : "#315842", 0.2, 0.048, 0.083,
          point.x - 0.095, point.y, point.z);
        needle.rotation.z = 0.38 * (i % 2 ? 1 : -1);
      }
    }
  }
}

function star() {
  const shape = new T.Shape();
  for (let i = 0; i < 10; i++) {
    const angle = Math.PI / 2 + i * Math.PI / 5;
    const radius = i % 2 ? 0.13 : 0.285;
    const x = Math.cos(angle) * radius;
    const y = Math.sin(angle) * radius;
    if (i === 0) shape.moveTo(x, y);
    else shape.lineTo(x, y);
  }
  shape.closePath();
  return new T.ExtrudeGeometry(shape, { depth: 0.055, bevelThickness: 0.025, bevelSize: 0.021, bevelSegments: 2 });
}

function tree(k: ModelKit, parent: T.Group) {
  k.cylinder(parent, "#93604a", 0.53, 0.39, 0.39, 0, 0.195, 0);
  k.cylinder(parent, "#dba682", 0.56, 0.56, 0.08, 0, 0.37, 0);
  k.cylinder(parent, "#785237", 0.1, 0.14, 0.72, 0, 0.6, 0);
  for (const [index, radius] of [0.92, 0.79, 0.63, 0.46, 0.28].entries()) {
    const y = 0.87 + index * 0.43;
    k.cylinder(parent, index % 2 ? "#4b7356" : "#527e59", radius * 0.15, radius, 0.84, 0, y + 0.27, 0);
    for (let i = 0; i < 8; i++) {
      const angle = (i / 8 + index * 0.035) * Math.PI * 2;
      const x = Math.cos(angle) * radius * 0.83;
      const z = Math.sin(angle) * radius * 0.83;
      const branch = k.oval(parent, i % 3 ? "#426f51" : "#658a5c",
        0.29 * radius, 0.13, 0.23 * radius, x, y - 0.06, z);
      branch.rotation.y = -angle;
      if (i % 2 === 0) {
        const color = ["#ac474b", "#eed49e", "#c26959"][((i / 2) + index) % 3];
        k.oval(parent, color, 0.077, 0.087, 0.077, x * 1.13, y + 0.02, z * 1.13);
      } else {
        bulb(k, parent, christmasLights.bulbs[i % 3 === 0 ? 1 : 0], x * 1.15, y - 0.065, z * 1.15, 0.041);
      }
    }
  }
  k.shape(parent, "office-holiday-star", star, "#dfaa42", 0, 3.25, 0).rotation.y = 0.55;
  for (const [x, z, w, h, wrap, ribbon] of [
    [-0.78, 0.28, 0.5, 0.42, "#aa4b4c", "#f5cf86"],
    [0.57, -0.59, 0.63, 0.43, "#e6b379", "#9d4943"],
    [0.75, 0.25, 0.5, 0.29, "#4e776e", "#ead7ac"],
  ] as const) {
    const gift = k.group(parent, x, 0, z);
    gift.rotation.y = x * 0.72;
    k.box(gift, wrap, w, h, w * 0.8, 0, h / 2, 0);
    k.box(gift, ribbon, w + 0.015, 0.023, 0.067, 0, h, 0, 0.008);
    k.box(gift, ribbon, 0.067, h + 0.017, w * 0.81, 0, h / 2, 0, 0.01);
    for (const side of [-1, 1])
      k.oval(gift, ribbon, 0.073, 0.028, 0.043, side * 0.053, h + 0.035, 0)
        .rotation.z = side * 0.32;
  }
}

function wreath(k: ModelKit, wall: T.Group) {
  const ring = k.group(wall, 9.9, 2.97, 0.34);
  for (let i = 0; i < 16; i++) {
    const angle = i * Math.PI / 8;
    const x = Math.cos(angle) * 0.46;
    const y = Math.sin(angle) * 0.46;
    k.oval(ring, i % 2 ? "#477052" : "#577954", 0.095, 0.18, 0.09, x, y, 0)
      .rotation.z = angle + 0.4;
    if (i % 3 === 0) bulb(k, ring, "#da8152", x, y, 0.08, 0.042);
  }
  for (const side of [-1, 1])
    k.oval(ring, "#bc5b58", 0.16, 0.075, 0.056, side * 0.12, -0.43, 0.09)
      .rotation.z = -side * 0.40;
}

function pumpkin(k: ModelKit, parent: T.Group, x: number, y: number, z: number, size: number, color: string) {
  const g = k.group(parent, x, y, z);
  g.rotation.y = 0.5 + x * 0.3;
  g.scale.setScalar(size);
  k.oval(g, color, 0.41, 0.36, 0.39, 0, 0.33, 0);
  for (let i = 0; i < 10; i++) {
    const angle = i * Math.PI / 5;
    k.oval(g, color, 0.22, 0.32, 0.22, Math.cos(angle) * 0.22, 0.32, Math.sin(angle) * 0.22);
  }
  k.cylinder(g, "#626148", 0.058, 0.081, 0.16, 0, 0.71, 0).rotation.z = -0.19;
  for (const side of [-1, 1]) {
    const eye = k.oval(g, "#6c3427", 0.089, 0.081, 0.03, side * 0.14, 0.41, 0.402);
    eye.rotation.z = side * 0.31;
    bulb(k, g, "#ffbf57", side * 0.14, 0.413, 0.425, 0.046);
  }
  k.oval(g, "#6c3427", 0.158, 0.078, 0.025, 0, 0.237, 0.413);
  for (const dx of [-0.073, 0, 0.073])
    bulb(k, g, "#ffb44e", dx, 0.236 - (dx === 0 ? 0.016 : 0), 0.434, 0.032);
}

function lanterns(k: ModelKit, parent: T.Group) {
  k.box(parent, "#946349", 1.76, 0.10, 1.12, 0, 0.05, 0, 0.041);
  const riser = k.cylinder(parent, "#ad7854", 0.45, 0.49, 0.29, 0.12, 0.23, -0.22);
  riser.material = k.surface("office-autumn-stump", () => new T.MeshStandardMaterial({
    color: "#996249", roughness: 0.82,
  }));
  pumpkin(k, parent, 0.12, 0.37, -0.22, 1.44, "#d47b36");
  pumpkin(k, parent, -0.57, 0.1, 0.26, 0.83, "#db8f44");
  pumpkin(k, parent, 0.63, 0.1, 0.34, 0.59, "#e5a963");
}

export function seasonalRoom(k: ModelKit, root: T.Group, backWall: T.Group) {
  let selected: OfficeSkin = "default";
  const decorations = new Map<Exclude<OfficeSkin, "default">, T.Group[]>();
  return function setSkin(skin: OfficeSkin) {
    if (selected === skin) return;
    if (selected !== "default")
      for (const group of decorations.get(selected) ?? []) group.visible = false;
    selected = skin;
    if (skin === "default") return;
    let groups = decorations.get(skin);
    if (!groups) {
      const showcase = k.group(root, 13.18, 0, 6.43);
      showcase.scale.set(0.68, 0.9, 0.72);
      const wall = k.group(backWall);
      for (const group of [showcase, wall]) group.userData.officeDecoration = true;
      showcase.name = "office-" + skin + "-lounge";
      wall.name = "office-" + skin + "-wall";
      if (skin === "christmas") {
        tree(k, showcase);
        wreath(k, wall);
        garland(k, wall, -8.3, 3.18, 0.41, 5.1, christmasLights, false);
        garland(k, wall, 4.2, 3.18, 0.41, 5.1, christmasLights, false);
      } else {
        lanterns(k, showcase);
        garland(k, wall, -8.3, 3.16, 0.41, 5.1, halloweenLights, true);
        garland(k, wall, 4.2, 3.16, 0.41, 5.1, halloweenLights, true);
      }
      groups = [showcase, wall];
      decorations.set(skin, groups);
    }
    for (const group of groups) group.visible = true;
  };
}
