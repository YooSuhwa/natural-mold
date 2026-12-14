import {
  CatmullRomCurve3, DoubleSide, Float32BufferAttribute, Mesh, MeshStandardMaterial, PlaneGeometry,
  Shape, ShapeGeometry, SphereGeometry, TubeGeometry, Vector3, type Group, type MeshBasicMaterial,
} from "three";
import { mergeGeometries } from "three/addons/utils/BufferGeometryUtils.js";
import type { ModelKit } from "./model";
import { foliage } from "./houseplants";

const oak = "#b97842", honey = "#e2aa6d", brass = "#b89453", sage = "#467565";
export const gardenCenter = -0.48;
const center = gardenCenter, radius = 2.13;
export const gardenBack = center - radius;
export const gardenEnd = 2.25;
const eaves = 2.66;
const crown = 1.04;

function windowPane(k: ModelKit, parent: Group, material: MeshBasicMaterial, section: number) {
  const pane: Mesh = k.shape(parent, "nursery-window-" + section, () => {
    const geo = new PlaneGeometry(4.27, 1.57);
    const uv = geo.attributes.uv;
    for (let i = 0; i < uv.count; i++) uv.setX(i, (uv.getX(i) + section) / 3);
    return geo;
  }, sage, 0, 1.79, 0.058);
  pane.material = material;
  pane.castShadow = pane.receiveShadow = false;
}

function archBar(k: ModelKit, house: Group, z: number, outer: boolean) {
  const points = Array.from({ length: 17 }, (_, i) => new Vector3(
    radius * Math.cos(Math.PI * i / 16), crown * Math.sin(Math.PI * i / 16), 0,
  ));
  k.shape(house, "nursery-arch-" + outer, () => new TubeGeometry(
    new CatmullRomCurve3(points), 40, outer ? 0.075 : 0.033, 10, false,
  ), outer ? oak : sage, center, eaves, z);
}

function roof() {
  const panel = new PlaneGeometry(1, 1, 40, 1);
  const pos = panel.attributes.position;
  for (let i = 0; i < pos.count; i++) {
    const angle = (pos.getX(i) + 0.5) * Math.PI;
    pos.setXYZ(i, radius * Math.cos(angle), crown * Math.sin(angle), pos.getY(i) * gardenEnd * 2);
  }
  panel.computeVertexNormals();
  return panel;
}

// One shared mesh per flower head keeps the beds inexpensive in the overview.
export function petals() {
  const parts = Array.from({ length: 7 }, (_, i) => {
    const a = 2 * Math.PI * i / 7;
    return new SphereGeometry(1, 9, 6).scale(0.105, 0.045, 0.069)
      .rotateZ(0.18).translate(0.096, 0, 0).rotateY(a);
  });
  const head = mergeGeometries(parts);
  parts.forEach(part => part.dispose());
  return head;
}

function flowerBox(k: ModelKit, house: Group, side: number) {
  const box = k.group(house, center, 0.16, side * (gardenEnd - 0.23));
  k.box(box, oak, 3.97, 0.39, 0.49, 0, 0.2, 0);
  k.box(box, honey, 4.02, 0.08, 0.54, 0, 0.4, 0);
  k.box(box, "#674531", 3.82, 0.05, 0.42, 0, 0.433, 0);
  const flowers = k.group(box);
  for (let i = 0; i < 13; i++) {
    const x = (i - 6) * 0.291, z = 0.09 * Math.sin(i * 4.9);
    const h = 0.22 + 0.19 * (1 + Math.sin(i * side * 2.46)) / 2;
    const plant = k.group(flowers, x, 0.45, z);
    plant.rotation.y = i * 2.4;
    for (const sign of [-1, 1])
      k.oval(plant, sign > 0 ? "#94af51" : "#517b43", 0.16, 0.047, 0.08, sign * 0.09, 0.108, 0)
        .rotation.z = 0.72 * sign;
    if (i % 5 === 2) continue;
    k.cylinder(plant, "#6d974a", 0.012, 0.016, h, 0, h / 2, 0);
    const flower = k.group(plant, 0, h, 0);
    flower.rotation.z = 0.69 * Math.cos(2.34 * i);
    flower.rotation.x = 0.6;
    flower.rotation.y = -plant.rotation.y;
    flower.scale.setScalar(0.61 + 0.24 * Math.cos(i * 0.67) ** 2);
    k.shape(flower, "nursery-daisy", petals, ["#fff2d1", "#ef987b", "#f7b15a", "#e47174"][i % 4], 0, 0, 0);
    k.oval(flower, "#eca036", 0.072, 0.048, 0.072, 0, 0.026, 0);
  }
  // Each stationary bed uses a single draw call, including leaves and stems.
  flowers.removeFromParent();
  flowers.updateMatrixWorld(true);
  const bed = k.shape(box, "garden-bed-" + side, () => {
    const parts = flowers.children.flatMap(plant => {
      const meshes: ReturnType<ModelKit["shape"]>[] = [];
      plant.traverse(node => { if (node instanceof Mesh) meshes.push(node); });
      return meshes.map(mesh => {
        const part = mesh.geometry.clone().applyMatrix4(mesh.matrixWorld);
        const rgb = new Float32Array(part.attributes.position.count * 3);
        for (let i = 0; i < rgb.length; i += 3) mesh.material.color.toArray(rgb, i);
        part.setAttribute("color", new Float32BufferAttribute(rgb, 3));
        return part;
      });
    });
    const combined = mergeGeometries(parts);
    parts.forEach(part => part.dispose());
    return combined;
  }, sage, 0, 0, 0);
  bed.material = k.surface("garden-beds", () => new MeshStandardMaterial({ vertexColors: true }));
}

function crest(k: ModelKit, parent: Group, x: number, y: number, z: number) {
  const medal = k.group(parent, x, y, z);
  k.cylinder(medal, brass, 0.245, 0.245, 0.082, 0, 0, 0).rotation.x = Math.PI / 2;
  k.cylinder(medal, sage, 0.212, 0.212, 0.04, 0, 0, 0.04).rotation.x = Math.PI / 2;
  k.box(medal, "#fff1bb", 0.027, 0.145, 0.02, 0, -0.04, 0.071);
  for (const side of [-1, 1])
    k.oval(medal, "#fff1bb", 0.09, 0.048, 0.023, side * 0.067, 0.052, 0.075).rotation.z = side * 0.54;
}

export function conservatory(k: ModelKit, house: Group, landscape: MeshBasicMaterial) {
  const bulbs = k.surface("garden-lights", () => new MeshStandardMaterial({
    color: "#ffe19c", emissive: "#ffd58d", emissiveIntensity: 0.12,
  }));
  const glass = k.surface("greenhouse-clear-glass", () => new MeshStandardMaterial({
    color: "#b6eee3", transparent: true, opacity: 0.125, roughness: 0.14,
    depthWrite: false, side: DoubleSide, envMapIntensity: 0.33,
  }));
  const pane = (part: Mesh) => {
    part.material = glass;
    part.castShadow = part.receiveShadow = false;
  };
  // Continue the office's oak plinth and nosing across the door threshold.
  k.box(house, oak, 4.62, 0.47, 4.86, center, -0.165, 0, 0.09);
  k.box(house, honey, 4.62, 0.097, 4.86, center, 0.086, 0);
  for (let row = 0; row < 5; row++)
    for (let col = 0; col < 5; col++)
      k.box(house, (row + col) % 2 ? "#e8cfaa" : "#f2dec0", 0.837, 0.026, 0.88,
        center + (col - 2) * 0.85, 0.148, (row - 2) * 0.895, 0.012);

  pane(k.shape(house, "garden-barrel-roof", roof, sage, center, eaves, 0));
  for (let i = -2; i <= 2; i++)
    archBar(k, house, i * gardenEnd / 2, Math.abs(i) === 2);
  k.box(house, sage, 0.09, 0.07, 4.62, center, eaves + crown, 0);
  k.box(house, brass, 0.057, 0.025, 4.65, center, eaves + crown + 0.037, 0);
  for (const side of [-1, 1]) {
    const z = side * gardenEnd;
    for (let i = 1; i <= 9; i++) {
      const a = Math.PI * i / 10, x = radius * Math.cos(a), y = eaves + crown * Math.sin(a);
      const light = k.oval(house, brass, 0.046, 0.046, 0.046, center + x, y, z + side * 0.066);
      light.material = bulbs;
      light.castShadow = false;
    }
    flowerBox(k, house, side);
    k.box(house, sage, 4.33, 0.36, 0.105, center, 0.33, z);
    k.box(house, honey, 4.39, 0.078, 0.149, center, 0.55, z);
    if (side > 0) {
      pane(k.box(house, sage, 4.25, 2, 0.012, center, 1.59, z, 0));
    } else {
      const end = k.group(house, center, 0, z);
      k.box(end, "#c09165", 4.25, 2.02, 0.09, 0, 1.59, 0);
      windowPane(k, end, landscape, 2);
      k.box(end, honey, 4.31, 0.09, 0.145, 0, 0.98, 0.113);
      k.box(end, honey, 4.31, 0.066, 0.092, 0, 2.18, 0.09);
    }
    pane(k.shape(house, "garden-transom", () => {
      const half = new Shape();
      half.absellipse(0, 0, radius, crown, 0, Math.PI, false);
      return new ShapeGeometry(half, 20);
    }, sage, center, eaves, z));
    k.box(house, oak, 4.38, 0.12, 0.122, center, eaves, z);
    for (const dir of [-1, 1]) {
      const post = center + radius * dir;
      k.box(house, oak, 0.16, 2.59, 0.16, post, 1.42, z);
      k.box(house, honey, 0.206, 0.135, 0.206, post, 2.52, z);
      k.box(house, brass, 0.19, 0.056, 0.19, post, 0.64, z);
      k.box(house, sage, 0.057, 2.07, 0.052, center + dir * 1.27, 1.59, side < 0 ? z + 0.083 : z);
      const dx = 1.24;
      const dy = crown * Math.sqrt(1 - (dx / radius) ** 2);
      k.box(house, sage, 0.044, Math.hypot(dx, dy), 0.047, center + dir * dx / 2, eaves + dy / 2, z)
        .rotation.z = -dir * Math.atan2(dx, dy);
    }
    const face = k.group(house, center, eaves, z);
    if (side < 0) face.rotation.y = Math.PI;
    crest(k, face, 0, 0.04, 0.066);
    const x = center + radius * side;
    k.box(house, oak, 0.15, 0.135, 4.64, x, eaves, 0);
    k.box(house, honey, 0.175, 0.046, 4.67, x, eaves + 0.073, 0);
    const basket = k.group(house, gardenBack + 0.41, 1.97, side * 1.59);
    k.box(house, oak, 0.52, 0.066, 0.071, gardenBack + 0.22, 2.64, side * 1.59);
    basket.scale.setScalar(0.59);
    basket.rotation.y = 1.1;
    foliage(k, basket, true);
    for (const edge of [-1, 1])
      k.cylinder(basket, brass, 0.017, 0.017, 1.1, edge * 0.165, 0.63, 0).rotation.z = edge * 0.26;
  }

  // Use the same animated landscape and weather material as the office windows.
  const back = k.group(house, gardenBack, 0, 0);
  back.rotation.y = Math.PI / 2;
  k.box(back, "#be885d", 4.49, 2.57, 0.098, 0, 1.39, 0);
  windowPane(k, back, landscape, 1);
  for (const x of [-1.11, 0, 1.11])
    k.box(back, honey, 0.076, 1.68, 0.092, x, 1.81, 0.089);
  k.box(back, honey, 4.37, 0.066, 0.097, 0, 2.18, 0.09);
  k.box(back, honey, 4.37, 0.09, 0.26, 0, 0.98, 0.12);
  const front = k.group(house, 1.65, 0, 0);
  front.rotation.y = Math.PI / 2;
  for (const side of [-1, 1]) {
    const x = 1.61 * side;
    k.box(front, oak, 1.28, 0.52, 0.11, x, 0.42, 0);
    k.box(front, honey, 1.3, 0.07, 0.17, x, 0.7, 0);
    pane(k.box(front, sage, 1.28, 1.87, 0.015, x, 1.66, 0, 0));
    k.box(front, oak, 0.129, 2.48, 0.14, side * 0.96, 1.39, 0);
  }
  k.box(front, sage, 2.25, 0.23, 0.28, 0, 2.73, 0.21);
  k.box(front, honey, 2.38, 0.07, 0.35, 0, 2.88, 0.21);
  crest(k, front, 0, 2.76, 0.39);
  k.box(front, brass, 1.78, 0.018, 0.35, 0, 0.163, 0);
  return bulbs;
}
