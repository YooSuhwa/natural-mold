import * as T from "three";
import type { ModelKit } from "./model";
import type { OfficeSkin } from "./office-skin";
import { gardenCenter, gardenEnd } from "./conservatory";
import { reindeerRelief, santaRelief, wallBats } from "./seasonal-trim";
import { seasonalTables, type SeasonalTableAnchors } from "./seasonal-tables";

type Palette = { cord: string; bulbs: readonly string[] };
const christmasLights = { cord: "#2d553e", bulbs: ["#ffcf79", "#ed6d71", "#f9e3a8"] };
const halloweenLights = { cord: "#634050", bulbs: ["#ff9d42", "#be7dce"] };

function bulb(k: ModelKit, parent: T.Group, color: string, x: number, y: number, z: number, size: number) {
  const glass = k.oval(parent, color, size, size * 1.15, size, x, y, z);
  glass.material = k.surface("seasonal-bulb-" + color, () => new T.MeshStandardMaterial({
    color,
    emissive: color,
    emissiveIntensity: 0.52,
    roughness: 0.32,
  }));
  glass.castShadow = false;
  return glass;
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
      const flag = k.cylinder(parent, i % 4 === 1 ? "#bb622e" : "#724172", 0, 0.185, 0.35,
        point.x, point.y - 0.16, point.z);
      flag.scale.z = 0.19;
      flag.rotation.z = Math.PI;
    } else {
      const color = palette.bulbs[(flags ? i / 2 : i) % palette.bulbs.length];
      bulb(k, parent, color, point.x, point.y - 0.068, point.z + 0.055, flags ? 0.08 : 0.063);
      if (!flags) {
        const needle = k.oval(parent, i % 2 ? "#456347" : "#315842", width / 27, 0.087, 0.095,
          point.x - 0.095, point.y, point.z);
        needle.rotation.z = 0.38 * (i % 2 ? 1 : -1);
        if (i % 3 === 0)
          k.oval(parent, "#ad3b46", 0.078, 0.062, 0.055, point.x, point.y + 0.042, point.z + 0.057);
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
  const lights = christmasLights.bulbs.map((color, index) =>
    k.surface("office-tree-lights-" + index, () => new T.MeshStandardMaterial({
      color, emissive: color, emissiveIntensity: 0.84, roughness: 0.27,
    })),
  );
  k.cylinder(parent, "#93604a", 0.53, 0.39, 0.39, 0, 0.195, 0);
  k.cylinder(parent, "#dba682", 0.56, 0.56, 0.08, 0, 0.37, 0);
  k.cylinder(parent, "#785237", 0.1, 0.14, 0.72, 0, 0.6, 0);
  for (const [index, radius] of [0.9, 0.81, 0.67, 0.54, 0.39, 0.24].entries()) {
    const y = 0.95 + index * 0.42;
    k.cylinder(parent, index % 2 ? "#305d43" : "#3d694b", radius * 0.17, radius, 0.87, 0, y + 0.27, 0);
    for (let i = 0; i < 10; i++) {
      const angle = (i / 10 + index * 0.038) * Math.PI * 2;
      const x = Math.cos(angle) * radius * 0.90;
      const z = Math.sin(angle) * radius * 0.90;
      const branch = k.oval(parent, i % 3 ? "#32634a" : "#477954",
        0.24 * radius, 0.14, 0.25 * radius, x, y - 0.085, z);
      branch.rotation.y = -angle;
      branch.rotation.z = 0.24;
      if (i % 2 === 0) {
        const color = ["#bf3c48", "#e8b759", "#f4dfaf"][((i / 2) + index) % 3];
        const bauble = k.oval(parent, color, 0.098, 0.105, 0.098, x * 1.14, y + 0.015, z * 1.14);
        bauble.material = k.surface("office-tree-bauble-" + color, () => new T.MeshStandardMaterial({
          color, metalness: 0.28, roughness: 0.27,
        }));
      } else {
        const lamp = k.oval(parent, "#ffcf79", 0.058, 0.063, 0.058, x * 1.18, y - 0.11, z * 1.18);
        lamp.material = lights[(i + index) % lights.length];
        lamp.name = "office-tree-twinkle-" + ((i + index) % lights.length);
        lamp.castShadow = false;
      }
    }
  }
  const topper = k.shape(parent, "office-holiday-star", star, "#edbf59", 0, 3.86, 0);
  topper.name = "office-christmas-star";
  topper.rotation.y = 0.60;
  topper.scale.setScalar(1.19);
  topper.material = k.surface("office-gold-star", () => new T.MeshStandardMaterial({
    color: "#efc65a", emissive: "#f0a139", emissiveIntensity: 0.43,
    metalness: 0.32, roughness: 0.35,
  }));
  const cornerLight = new T.PointLight(0xffbc71, 8, 5.8, 2);
  cornerLight.position.set(0.33, 1.48, -0.43);
  parent.add(cornerLight);
  return { lights, cornerLight };
}

function gifts(k: ModelKit, parent: T.Group) {
  for (const [x, z, w, h, wrap, ribbon] of [
    [-0.24, 0.67, 0.50, 0.34, "#b9454d", "#f5cf86"],
    [0.65, -0.39, 0.66, 0.51, "#bd464f", "#f4d389"],
    [0.70, 0.22, 0.55, 0.39, "#45796d", "#e6cf96"],
    [0.82, 0.73, 0.37, 0.29, "#e3bb80", "#a74244"],
    [0.31, 0.65, 0.38, 0.37, "#e1d2ad", "#567b67"],
  ] as const) {
    const gift = k.group(parent, x, 0, z);
    gift.name = "office-christmas-gift";
    gift.rotation.y = x * 0.72;
    k.box(gift, wrap, w, h, w * 0.8, 0, h / 2, 0);
    k.box(gift, ribbon, w + 0.015, 0.023, 0.067, 0, h, 0, 0.008);
    k.box(gift, ribbon, 0.067, h + 0.017, w * 0.81, 0, h / 2, 0, 0.01);
    for (const side of [-1, 1])
      k.oval(gift, ribbon, 0.073, 0.028, 0.043, side * 0.053, h + 0.035, 0)
        .rotation.z = side * 0.32;
  }
}

function wreath(k: ModelKit, wall: T.Group, x: number, y: number, z: number, scale = 1) {
  const ring = k.group(wall, x, y, z);
  ring.name = "office-christmas-wreath";
  ring.scale.setScalar(scale);
  for (let i = 0; i < 20; i++) {
    const angle = i * Math.PI / 10;
    const x = Math.cos(angle) * 0.43;
    const y = Math.sin(angle) * 0.43;
    k.oval(ring, i % 2 ? "#345e43" : "#456e48", 0.109, 0.198, 0.112, x, y, 0)
      .rotation.z = angle + 0.4;
    if (i % 2 === 0) bulb(k, ring, i % 3 ? "#c44847" : "#f2ba66", x, y, 0.10, 0.052);
  }
  for (const side of [-1, 1])
    k.oval(ring, "#bf4350", 0.19, 0.089, 0.056, side * 0.13, -0.42, 0.11)
      .rotation.z = -side * 0.40;
}

function pumpkin(k: ModelKit, parent: T.Group, x: number, y: number, z: number, size: number, color: string) {
  const g = k.group(parent, x, y, z);
  g.name = "office-halloween-pumpkin";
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
  const light = new T.PointLight(0xf38f42, 7, 5, 2);
  light.position.set(-0.1, 1.3, 0.36);
  parent.add(light);
}

function wallLantern(k: ModelKit, parent: T.Group, x: number, y: number, z: number, color: string) {
  const lamp = k.group(parent, x, y, z);
  k.box(lamp, "#624450", 0.095, 0.035, 0.39, 0, 0.48, -0.13);
  k.cylinder(lamp, "#674454", 0.023, 0.023, 0.24, 0, 0.35, 0);
  bulb(k, lamp, color, 0, 0, 0, 0.22);
  for (const y of [-0.2, 0.19])
    k.cylinder(lamp, "#785044", 0.17, 0.17, 0.061, 0, y, 0);
  for (let v = 0; v < 6; v++) {
    const angle = v * Math.PI / 3;
    const rib = k.oval(lamp, "#87554e", 0.023, 0.193, 0.026,
      Math.cos(angle) * 0.211, 0, Math.sin(angle) * 0.211);
    rib.rotation.z = -Math.cos(angle) * 0.17;
  }
}

function holidayBorders(k: ModelKit, group: T.Group, winter: boolean) {
  const textile = k.surface(winter ? "winter-weave" : "harvest-weave", () => {
    const canvas = document.createElement("canvas");
    canvas.width = 1024;
    canvas.height = 768;
    const c = canvas.getContext("2d")!;
    c.strokeStyle = winter ? "#ebcd88" : "#ffa552";
    c.lineWidth = 4;
    for (const inset of [14, 21, 49]) c.strokeRect(inset, inset, 1024 - inset * 2, 768 - inset * 2);
    for (let edge = 0; edge < 4; edge++) {
      const length = edge % 2 ? 768 : 1024;
      c.save();
      c.translate(edge === 1 || edge === 2 ? 1024 : 0, edge > 1 ? 768 : 0);
      c.rotate(edge * Math.PI / 2);
      for (let x = 64; x < length - 32; x += 32) {
        c.save();
        c.translate(x, 35);
        c.rotate(Math.PI / 4);
        c.fillStyle = x % 64 ? winter ? "#eee5c2" : "#ffe2a8" : winter ? "#c7413b" : "#ed7f33";
        c.fillRect(-7, -7, 14, 14);
        c.restore();
      }
      c.restore();
    }
    const map = new T.CanvasTexture(canvas);
    map.colorSpace = T.SRGBColorSpace;
    map.anisotropy = 4;
    return new T.MeshStandardMaterial({ map, transparent: true, depthWrite: false });
  });
  for (const [x, y, z, w, d] of [[-3.7, 0.079, -1.32, 11.8, 8.75], [6.3, 0.049, -4, 6.6, 5.7], [7, 0.079, 5.35, 7, 4.6]]) {
    const patch = k.shape(group, "rug-border", () => new T.PlaneGeometry(1, 1), "#fff", x, y, z);
    patch.rotation.x = -Math.PI / 2;
    patch.scale.set(w, d, 1);
    patch.material = textile;
    patch.castShadow = false;
  }
}

function littleGhost(k: ModelKit, parent: T.Group) {
  const ivory = "#fff2d9";
  k.oval(parent, ivory, 0.23, 0.275, 0.18, 0, 0, 0);
  for (const side of [-1, 1]) {
    k.oval(parent, "#412c52", 0.024, 0.041, 0.016, side * 0.081, 0.02, 0.166);
    k.oval(parent, "#ffb583", 0.035, 0.016, 0.019, side * 0.127, -0.04, 0.143);
    k.oval(parent, ivory, 0.097, 0.06, 0.059, side * 0.21, -0.012, 0).rotation.z = side * 0.48;
  }
  for (let i = -1; i <= 1; i++) k.oval(parent, ivory, 0.085, 0.104, 0.096, i * 0.146, -0.176, 0.03);
  k.oval(parent, "#644050", 0.026, 0.03, 0.018, 0, -0.03, 0.176);
}

interface SeasonalAnchors {
  root: T.Group;
  back: T.Group;
  west: T.Group;
  greenhouse: T.Group;
  cornerPlant: T.Group;
  tables: SeasonalTableAnchors;
  desks: T.Group[];
}

function dressConservatory(k: ModelKit, greenhouse: T.Group, winter: boolean, pendants: T.Group[]) {
  const trim = k.group(greenhouse, gardenCenter, 2.69, gardenEnd + 0.14);
  trim.name = winter ? "winter-conservatory" : "harvest-conservatory";
  trim.userData.officeDecoration = true;
  for (const side of [-1, 1]) {
    const strand = k.group(trim, side * 1.2, 0, 0);
    garland(k, strand, 0, 0, 0, 1.8, winter ? christmasLights : halloweenLights, !winter);
    const hanger = k.group(trim, side * 1.78, -0.07, 0.09);
    cord(k, hanger, new T.Vector3(), new T.Vector3(0, -0.61, 0), "#bc945f", 0.012);
    const charm = k.group(hanger, 0, -0.71, 0);
    if (winter) {
      k.cylinder(charm, "#d0a34f", 0.10, 0.21, 0.28, 0, 0, 0);
      k.cylinder(charm, "#ffda74", 0.224, 0.231, 0.042, 0, -0.13, 0);
      bulb(k, charm, "#ffcf79", 0, -0.182, 0, 0.074);
      for (const sign of [-1, 1])
        k.oval(charm, "#c83d45", 0.134, 0.067, 0.064, sign * 0.097, 0.144, 0.06).rotation.z = sign * 0.38;
    } else {
      littleGhost(k, charm);
      pumpkin(k, trim, side * 1.77, -2.06, 0.025, 0.54, "#d87730");
    }
    pendants.push(hanger);
  }
  if (winter) wreath(k, trim, 0, 0.045, 0.047, 0.84);
  else wallBats(k, trim, 0, 0.41, 0.035);
  return trim;
}

export function seasonalRoom(k: ModelKit, { root, back, west, greenhouse, cornerPlant, tables, desks }: SeasonalAnchors) {
  let selected: OfficeSkin = "default";
  let treeLights: ReturnType<typeof tree> | undefined;
  let elapsed = 0;
  const pendants: T.Group[] = [];
  const decorations = new Map<Exclude<OfficeSkin, "default">, T.Group[]>();
  function setSkin(skin: OfficeSkin) {
    if (selected === skin) return;
    if (selected !== "default")
      for (const group of decorations.get(selected) ?? []) group.visible = false;
    selected = skin;
    cornerPlant.visible = skin !== "christmas";
    elapsed = 0;
    if (skin === "default") return;
    let groups = decorations.get(skin);
    if (!groups) {
      const showcase = k.group(root);
      const wall = k.group(back);
      const side = k.group(west);
      groups = [showcase, wall, side];
      for (const group of groups) group.userData.officeDecoration = true;
      showcase.name = "office-" + skin + "-lounge";
      wall.name = "office-" + skin + "-wall";
      if (skin === "christmas") {
        showcase.position.copy(cornerPlant.position);
        const branches = k.group(showcase);
        branches.scale.set(0.81, 0.98, 0.76);
        treeLights = tree(k, branches);
        gifts(k, showcase);
        wreath(k, side, 1.68, 2.68, 0.23, 0.91);
        wreath(k, wall, 9.97, 2.97, 0.3, 0.79);
        santaRelief(k, side, -2.78, 2.90, 0.34);
        reindeerRelief(k, wall, 12.42, 2.69, 0.32);
        garland(k, wall, -8.23, 3.31, 0.42, 7.2, christmasLights, false);
        garland(k, wall, 4.45, 3.33, 0.42, 6.1, christmasLights, false);
        garland(k, side, 4.93, 3.31, 0.42, 5.7, christmasLights, false);
      } else {
        showcase.position.set(13.18, 0, 6.43);
        showcase.scale.set(0.68, 1.12, 0.72);
        lanterns(k, showcase);
        wallBats(k, side, -2.79, 2.9, 0.32);
        wallBats(k, wall, 10.22, 2.95, 0.34);
        for (const x of [-1.60, 1.68]) wallLantern(k, side, x, 2.67, 0.43, "#ff9e49");
        wallLantern(k, wall, 12.38, 2.68, 0.48, "#f3a05c");
        wallLantern(k, wall, -3.94, 2.88, 0.39, "#c380d5");
        garland(k, wall, -8.3, 3.23, 0.41, 7.2, halloweenLights, true);
        garland(k, wall, 4.5, 3.26, 0.41, 6.1, halloweenLights, true);
        garland(k, side, 4.95, 3.28, 0.41, 5.7, halloweenLights, true);
      }
      const winter = skin === "christmas";
      const borders = k.group(root);
      groups.push(borders, dressConservatory(k, greenhouse, winter, pendants));
      // A stitched binding runs along the cut edge of the wooden diorama.
      for (const side of [false, true]) {
        const edge = k.group(borders, side ? 14.01 : 0, -0.19, side ? 0 : 9.01);
        if (side) edge.rotation.y = Math.PI / 2;
        const span = side ? 18 : 28;
        k.box(edge, winter ? "#9f3040" : "#482351", span, 0.255, 0.035, 0, 0, 0);
        for (const y of [-0.094, 0.094])
          k.box(edge, winter ? "#ffd684" : "#fc973d", span, 0.021, 0.045, 0, y, 0);
      }
      holidayBorders(k, borders, winter);
      for (const [parent, center, width] of [[wall, 0, 28], [side, 4.95, 8], [side, -2.76, 3.5]] as const) {
        k.box(parent, winter ? "#315543" : "#412649", width, 0.21, 0.21, center, 3.48, 0.14);
        k.box(parent, winter ? "#fff5e8" : "#e58034", width, 0.085, 0.27, center, 3.61, 0.14);
      }
      for (const [index, x] of [-12.3, -9.7, -6.6, -3.25, -0.25, 2.6, 5.85, 8.1, 11.36].entries()) {
        const cordHeight = index % 2 ? 0.46 : 0.73;
        const mobile = k.group(wall, x, 3.49, 0.46);
        const ornament = k.group(mobile, 0, -cordHeight, 0);
        k.cylinder(mobile, "#c59762", 0.013, 0.013, cordHeight, 0, -cordHeight / 2, 0);
        if (!winter) {
          if (index % 2) wallBats(k, ornament, 0, 0, 0);
          else littleGhost(k, ornament);
        } else if (index % 2) {
          const sock = k.group(ornament);
          sock.rotation.z = -0.3;
          k.box(sock, "#af2e3d", 0.27, 0.44, 0.135, 0, -0.04, 0, 0.064);
          k.box(sock, "#fff2d5", 0.34, 0.14, 0.17, 0, 0.17, 0);
          k.oval(sock, "#c7323f", 0.235, 0.121, 0.09, 0.1, -0.214, 0);
        } else {
          const light = k.shape(ornament, "office-holiday-star", star, "#edbf59", 0, 0, 0);
          light.material = k.surface("star-pendant", () =>
            new T.MeshStandardMaterial({ color: "#ffd781", emissive: "#ffad38", emissiveIntensity: 0.72 }));
        }
        pendants.push(mobile);
      }
      for (const desk of desks) {
        const ribbon = k.group(desk, 0, 1.13, 0.6);
        groups.push(ribbon);
        k.box(ribbon, winter ? "#ad303e" : "#4c3159", 2.44, 0.135, 0.021, 0, 0, 0);
        k.box(ribbon, winter ? "#efc66b" : "#f3a042", 2.44, 0.022, 0.026, 0, 0, 0.004);
        if (winter) {
          for (const side of [-1, 1]) {
            k.oval(ribbon, "#c83641", 0.17, 0.097, 0.058, side * 0.131, 0.013, 0.04).rotation.z = side * 0.25;
          }
          k.oval(ribbon, "#ffc260", 0.069, 0.067, 0.061, 0, 0.01, 0.085);
        } else {
          const charm = k.group(ribbon, 0, -0.01, 0.095);
          charm.scale.setScalar(0.48);
          littleGhost(k, charm);
        }
      }
      groups.push(...seasonalTables(k, tables, skin));
      decorations.set(skin, groups);
    }
    for (const group of groups) group.visible = true;
  }
  return {
    setSkin,
    tick(delta: number, reducedMotion: boolean) {
      if (selected === "default") return;
      if (!reducedMotion) elapsed += delta;
      for (const [i, group] of pendants.entries()) {
        if (group.parent?.visible)
          group.rotation.z = reducedMotion ? 0 : Math.sin(elapsed * 1.41 + i * 2.2) * 0.075;
      }
      if (selected === "halloween") {
        halloweenLights.bulbs.forEach((color, index) => {
          const material = k.surface("seasonal-bulb-" + color, () =>
            new T.MeshStandardMaterial({ color, emissive: color, roughness: 0.32 }));
          material.emissiveIntensity = reducedMotion ? 0.52 :
            0.57 + 0.17 * Math.sin(elapsed * 2.8 + index * 2) + 0.038 * Math.sin(elapsed * 7.4);
        });
        return;
      }
      if (!treeLights) return;
      for (const [index, lamp] of treeLights.lights.entries()) {
        const sweep = reducedMotion ? 0.53 : (1 + Math.sin(elapsed * (1.8 + index * 0.37) + index * 2.17)) / 2;
        lamp.emissiveIntensity = 0.32 + sweep * 1.25;
      }
      treeLights.cornerLight.intensity = 4 + treeLights.lights[0].emissiveIntensity * 4;
    },
  };
}
