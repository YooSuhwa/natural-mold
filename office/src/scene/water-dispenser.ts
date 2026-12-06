import {
  Group,
  LatheGeometry,
  Mesh,
  MeshPhysicalMaterial,
  MeshStandardMaterial,
  Vector2,
} from "three";
import type { ModelKit } from "./model";

/** Inverted carboy with a narrow shoulder, pressed ribs and a domed base. */
function carboy(g: Group, glass: MeshStandardMaterial) {
  const profile = [
    [0, 1.455],
    [0.146, 1.455],
    [0.15, 1.535],
    [0.166, 1.565],
    [0.22, 1.6],
    [0.316, 1.645],
    [0.35, 1.69],
    [0.366, 1.74],
  ];
  for (const height of [1.79, 1.98, 2.17]) {
    profile.push(
      [0.367, height - 0.038],
      [0.38, height - 0.025],
      [0.391, height - 0.01],
      [0.393, height + 0.012],
      [0.387, height + 0.026],
      [0.372, height + 0.041],
    );
  }
  profile.push(
    [0.367, 2.265],
    [0.357, 2.306],
    [0.326, 2.335],
    [0.27, 2.349],
    [0.14, 2.354],
    [0, 2.35],
  );
  const bottle = new Mesh(
    new LatheGeometry(
      profile.map(([r, y]) => new Vector2(r, y)),
      48,
    ),
    new MeshPhysicalMaterial({
      color: "#73b6ed",
      transparent: true,
      opacity: 0.38,
      depthWrite: false,
      roughness: glass.roughness,
      clearcoat: 0.85,
      clearcoatRoughness: 0.16,
    }),
  );
  bottle.renderOrder = 2;
  const liquidProfile = [
    [0, 1.485],
    [0.139, 1.485],
    [0.14, 1.545],
    [0.205, 1.605],
    [0.303, 1.655],
    [0.344, 1.7],
    [0.356, 1.755],
    [0.356, 2.088],
    [0.345, 2.083],
    [0.31, 2.079],
    [0, 2.079],
  ];
  const liquid = new Mesh(
    new LatheGeometry(
      liquidProfile.map(([r, y]) => new Vector2(r, y)),
      48,
    ),
    new MeshStandardMaterial({
      color: "#4f9eda",
      emissive: "#548fbc",
      emissiveIntensity: 0.14,
      transparent: true,
      opacity: 0.72,
      roughness: 0.24,
      depthWrite: false,
    }),
  );
  liquid.renderOrder = 1;
  g.add(bottle, liquid);
  return () => {
    for (const mesh of [bottle, liquid]) {
      mesh.geometry.dispose();
      mesh.material.dispose();
      mesh.removeFromParent();
    }
  };
}

export function dispenser(k: ModelKit, g: Group, glass: MeshStandardMaterial) {
  const cream = "#f3e9d6",
    enamel = "#f9edda",
    trim = "#9da99f";
  k.box(g, "#726c5e", 0.82, 0.1, 0.74, 0, 0.09, 0, 0.05);
  k.box(g, cream, 0.856, 1.32, 0.665, 0, 0.78, -0.08, 0.105);
  const shell = k.box(g, enamel, 0.9, 0.46, 0.84, 0, 0.35, 0, 0.075);
  shell.material.roughness = 0.43;
  k.box(g, trim, 0.69, 0.025, 0.023, 0, 0.24, 0.42);
  // Side cheeks and a shallow back panel form an open cup bay.
  for (const x of [-0.395, 0.395]) {
    k.box(g, enamel, 0.11, 0.63, 0.58, x, 0.86, 0.12, 0.05);
  }
  k.box(g, "#78928f", 0.7, 0.58, 0.04, 0, 0.86, 0.265);
  // Stamp the compressor cover and vents into each service side.
  for (const side of [-1, 1]) {
    k.box(g, "#d9cfbb", 0.012, 0.39, 0.49, side * 0.45, 0.354, 0, 0.006);
    k.box(g, "#ede2ce", 0.014, 0.371, 0.466, side * 0.454, 0.354, 0, 0.006);
    for (let row = 0; row < 4; row++) {
      k.box(
        g,
        "#978f80",
        0.011,
        0.018,
        0.278,
        side * 0.461,
        0.294 + 0.041 * row,
        0,
        0.005,
      );
    }
  }
  k.box(g, enamel, 0.91, 0.32, 0.87, 0, 1.295, 0, 0.085);
  k.box(g, "#e1d8c5", 0.86, 0.035, 0.79, 0, 1.435, 0, 0.016);
  k.cylinder(g, "#708789", 0.243, 0.25, 0.05, 0, 1.467, 0);
  const releaseJug = carboy(g, glass);

  k.box(g, "#819591", 0.68, 0.076, 0.39, 0, 0.554, 0.48, 0.035);
  const grate = k.box(g, "#b6c0b6", 0.61, 0.019, 0.32, 0, 0.585, 0.5, 0.009);
  grate.material.metalness = 0.4;
  grate.material.roughness = 0.32;
  for (const x of [-0.232, -0.155, -0.077, 0, 0.077, 0.155, 0.232])
    k.oval(g, "#526863", 0.013, 0.002, 0.102, x, 0.595, 0.505);
  k.box(g, "#a0aca2", 0.16, 0.1, 0.2, 0, 1.155, 0.45, 0.04);
  k.cylinder(g, "#728b8b", 0.064, 0.057, 0.085, 0, 1.098, 0.51);
  const nozzle = k.cylinder(g, "#a3b4ae", 0.06, 0.054, 0.018, 0, 1.05, 0.51);
  nozzle.material.roughness = 0.3;
  nozzle.material.metalness = 0.36;
  k.cylinder(g, "#465b58", 0.032, 0.032, 0.003, 0, 1.042, 0.51);
  k.box(g, enamel, 0.24, 0.24, 0.25, 0.33, 1.04, 0.49, 0.044);
  k.oval(g, "#8a9d96", 0.097, 0.091, 0.036, 0.24, 1.04, 0.61);
  const button = k.oval(g, "#579fb3", 0.074, 0.067, 0.031, 0.24, 1.04, 0.636);
  k.box(g, "#859387", 0.184, 0.076, 0.021, -0.148, 1.31, 0.435, 0.009);
  k.box(g, "#4f615b", 0.165, 0.057, 0.013, -0.148, 1.31, 0.447, 0.006);
  k.oval(g, "#c38d5c", 0.017, 0.016, 0.007, -0.193, 1.31, 0.454);
  const flowLight = k.oval(
    g,
    "#75b9a5",
    0.017,
    0.016,
    0.007,
    -0.145,
    1.31,
    0.454,
  );
  k.box(g, "#91a49a", 0.032, 0.01, 0.007, -0.098, 1.31, 0.452, 0.003);
  for (const y of [0.44, 0.52, 0.6]) {
    k.box(g, "#b2afa2", 0.43, 0.026, 0.016, 0, y, -0.413, 0.006);
  }
  return Object.assign(
    (pressed: boolean) => {
      button.position.z = pressed ? 0.61 : 0.636;
      flowLight.material.emissive.setHex(pressed ? 0x418474 : 0x000000);
    },
    { dispose: releaseJug },
  );
}
