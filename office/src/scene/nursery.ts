import { MathUtils, MeshStandardMaterial, PointLight, type Group, type MeshBasicMaterial } from "three";
import { conservatory, gardenBack, gardenCenter, gardenEnd, petals } from "./conservatory";
import type { Daypart } from "./daypart";
import { fixture } from "./fixtures";
import type { ModelKit } from "./model";
import { foliage } from "./houseplants";

const sage = "#538577";
const brass = "#b89453";
const earthenware = "#b76644";
const soil = "#4c3b2e";
const benchX = gardenBack + 0.54;
const benchWidth = 0.81;
const benchLength = 3.11;
const doorwayHalf = 0.96;

function pottingBench(k: ModelKit, house: Group) {
  const bench = k.group(house, benchX, 0.14, 0);
  for (const x of [-0.31, 0.31]) {
    for (const z of [-1.41, 1.41])
      k.box(bench, sage, 0.09, 0.76, 0.09, x, 0.38, z);
    k.box(bench, sage, 0.08, 0.11, 2.9, x, 0.58, 0);
  }
  for (const y of [0.21, 0.76]) {
    for (const x of [-0.27, 0, 0.27])
      k.box(bench, "#ad845b", 0.25, 0.08, benchLength, x, y, 0);
  }
  const tray = k.group(bench, 0.01, 0.8, -1.065);
  k.box(tray, earthenware, 0.69, 0.2, 0.94, 0, 0.1, 0);
  k.box(tray, soil, 0.6, 0.035, 0.85, 0, 0.2, 0);
  for (const x of [-0.13, 0.13]) {
    for (const z of [-0.26, 0, 0.26]) {
      const bud = k.group(tray, x, 0.23, z);
      bud.rotation.y = z * 2.4 + x;
      for (const side of [-1, 1])
        k.oval(
          bud,
          side > 0 ? "#b1c55a" : "#698744",
          0.1,
          0.043,
          0.06,
          side * 0.06,
          0.046,
          0,
        ).rotation.z = side * 0.49;
    }
  }
  const mint = k.group(bench, -0.106, 0.8, 0.09);
  mint.scale.setScalar(0.85);
  foliage(k, mint, false, true);
  const flowers = k.group(bench, 0.02, 0.8, 1.12);
  k.cylinder(flowers, earthenware, 0.29, 0.21, 0.35, 0, 0.175, 0);
  k.cylinder(flowers, "#d48960", 0.31, 0.31, 0.08, 0, 0.33, 0);
  k.cylinder(flowers, soil, 0.27, 0.27, 0.02, 0, 0.371, 0);
  for (const [x, height, z, petal] of [
    [-0.15, 0.83, -0.09, "#db867d"],
    [0.13, 0.98, 0.025, "#dc946e"],
    [-0.035, 1.18, 0.12, "#e4a3a0"],
  ] as const) {
    k.cylinder(
      flowers,
      "#64824c",
      0.016,
      0.021,
      height - 0.37,
      x,
      (height + 0.37) / 2,
      z,
    );
    k.oval(
      flowers,
      "#769651",
      0.14,
      0.04,
      0.06,
      x + 0.1,
      height - 0.18,
      z,
    ).rotation.z = 0.3;
    const bloom = k.group(flowers, x, height, z);
    bloom.rotation.z = -0.38;
    for (let n = 0; n < 5; n++) {
      const a = (n * Math.PI * 2) / 5;
      k.oval(
        bloom,
        petal,
        0.1,
        0.055,
        0.076,
        0.088 * Math.cos(a),
        0,
        0.088 * Math.sin(a),
      ).rotation.y = -a;
    }
    k.oval(bloom, "#e2b848", 0.06, 0.046, 0.06, 0, 0.024, 0);
  }
  for (const z of [-0.79, -0.27, 0.25])
    k.cylinder(bench, earthenware, 0.205, 0.145, 0.31, -0.04, 0.41, z);
}

export function greenhouse(
  k: ModelKit,
  house: Group,
  landscape: MeshBasicMaterial,
) {
  house.name = "office-greenhouse";
  const bulbs = conservatory(k, house, landscape);
  const endBay = gardenEnd - doorwayHalf;
  const endCenter = doorwayHalf + endBay / 2;
  pottingBench(k, house);
  const planter = k.group(house, -0.41, 0.156, -0.17);
  planter.name = "office-growth-planter";
  k.cylinder(planter, earthenware, 0.545, 0.35, 0.58, 0, 0.33, 0);
  k.cylinder(planter, "#ab6147", 0.47, 0.45, 0.095, 0, 0.052, 0);
  k.cylinder(planter, "#d58a64", 0.58, 0.575, 0.095, 0, 0.593, 0);
  k.oval(planter, soil, 0.515, 0.042, 0.515, 0, 0.645, 0);
  for (const [x, z, size] of [[-0.29, -0.15, 0.09], [0.18, 0.17, 0.06], [0.28, -0.18, 0.07]])
    k.oval(planter, "#826747", size, size * 0.35, size, x, 0.667, z);
  for (const side of [-1, 1]) {
    const herb = k.group(house, -1.08, 0.164, side * 1.38);
    herb.scale.setScalar(0.85);
    foliage(k, herb, false, side < 0);
  }
  k.cylinder(planter, "#905438", 0.58, 0.62, 0.054, 0, 0.024, 0);
  k.cylinder(planter, "#f0c488", 0.51, 0.49, 0.058, 0, 0.448, 0);
  const badge = k.group(planter, 0, 0.34, 0);
  badge.rotation.y = 1.09;
  k.cylinder(badge, "#f8d7a5", 0.139, 0.14, 0.035, 0, 0, 0.459).rotation.x = 1.24;
  for (const side of [-1, 1])
    k.oval(badge, sage, 0.061, 0.035, 0.022, 0.043 * side, 0.015, 0.489).rotation.z = side * 0.55;
  const bud = k.group(planter, 0, 0.681, 0);
  bud.name = "nursery-seedling";
  bud.rotation.y = 0.78;
  k.cylinder(bud, sage, 0.023, 0.036, 0.25, 0, 0.112, 0);
  for (const side of [-1, 1])
    k.oval(bud, side < 0 ? "#83aa4a" : "#a1bf50", 0.201, 0.091, 0.104,
      side * 0.142, 0.305, 0).rotation.z = side * 0.5;
  // Buds around the pot open in a wave as the newcomer wakes up.
  const blooms = Array.from({ length: 9 }, (_, i) => {
    const a = i * Math.PI * 2 / 9;
    const flower = k.group(planter, 0.543 * Math.cos(a), 0.56, 0.543 * Math.sin(a));
    flower.name = "nursery-blossom";
    flower.rotation.y = Math.PI / 2 - a;
    k.shape(flower, "nursery-petals", petals, ["#fff2d2", "#ffaca2", "#f7c687"][i % 3],
      0, 0.045, 0.078).rotation.x = 0.96;
    k.oval(flower, "#e9aa46", 0.063, 0.058, 0.052, 0, 0.084, 0.12);
    for (const sign of [-1, 1])
      k.oval(flower, "#709955", 0.135, 0.044, 0.048, sign * 0.105, -0.044, 0.068)
        .rotation.z = -sign * 0.42;
    flower.scale.setScalar(0.48);
    return flower;
  });
  const lamp = k.group(house, gardenCenter, 3.09, -0.17);
  k.cylinder(lamp, brass, 0.023, 0.023, 0.47, 0, 0.37, 0);
  k.cylinder(lamp, brass, 0.11, 0.11, 0.09, 0, 0.15, 0);
  k.cylinder(lamp, sage, 0.117, 0.36, 0.174, 0, 0.048, 0);
  k.cylinder(lamp, brass, 0.367, 0.367, 0.031, 0, -0.043, 0);
  const diffuser = k.oval(lamp, "#f5e7ae", 0.291, 0.097, 0.291, 0, -0.06, 0);
  diffuser.material = k.surface("greenhouse-lamp", () => new MeshStandardMaterial({
    color: "#faeac1", emissive: "#ffd88d", emissiveIntensity: 0,
  }));
  let nightLevel = 0;
  const growLight = new PointLight("#ffe2a0", 0, 5.2, 2);
  lamp.add(growLight);
  growLight.position.set(0.14, -0.17, 0);
  const plan = fixture(
    house,
    [
      [gardenCenter, -gardenEnd + 0.19, 4.38, 0.64],
      [gardenCenter, gardenEnd - 0.19, 4.38, 0.64],
      [gardenBack, 0, 0.18, gardenEnd * 2],
      [-1.08, 1.38, 0.68, 0.68],
      [-1.08, -1.38, 0.68, 0.68],
      [1.65, -endCenter + 0.03, 0.18, endBay + 0.06],
      [1.65, endCenter - 0.03, 0.18, endBay + 0.06],
      [benchX, 0, benchWidth, benchLength],
      [-0.41, -0.17, 1.16, 1.16],
    ],
    {
      entrance: [1.8, 0.16, 0],
      approach: [1.01, 0.16, 0],
      sprout: [-0.41, 0.81, -0.17],
      closeup: [-0.34, 1.54, 0],
    },
  );
  return {
    ...plan,
    grow(age: number) {
      const amount = age < 0 ? 0 : 1 - MathUtils.smoothstep(age, 3.1, 5.2);
      const sprouting = age < 0 ? 1 : 1 - MathUtils.smoothstep(age, 0, 0.29)
        + MathUtils.smoothstep(age, 4.04, 5.15);
      bud.visible = sprouting > 0;
      if (bud.visible) bud.scale.setScalar(sprouting);
      for (const [i, flower] of blooms.entries()) {
        const local = age - 0.085 * i;
        const unfurl = MathUtils.smoothstep(local, 0.31, 1.33) * (1 - MathUtils.smoothstep(age, 3.49, 5.2));
        flower.scale.setScalar(0.48 + 0.41 * unfurl);
        flower.rotation.x = -0.23 * unfurl + 0.12 * Math.sin(local * 7) * unfurl;
      }
      growLight.intensity = nightLevel + amount * 3.1;
      diffuser.material.emissiveIntensity = (nightLevel ? 0.58 : 0) + amount * 0.85;
    },
    setDaypart(period: Daypart) {
      const lit = period === "evening" || period === "night";
      nightLevel = lit ? 7.6 : 0;
      bulbs.emissiveIntensity = lit ? 2.3 : 0.12;
      growLight.intensity = nightLevel;
      diffuser.material.emissiveIntensity = lit ? 0.58 : 0;
    },
  };
}
