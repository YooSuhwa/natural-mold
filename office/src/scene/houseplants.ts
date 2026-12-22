import * as T from "three";
import { mergeGeometries } from "three/addons/utils/BufferGeometryUtils.js";
import type { ModelKit } from "./model";

type Species = "rubber" | "pothos" | "snake";

const palettes = {
  rubber: ["#386433", "#689342", "#b3c96e"],
  pothos: ["#487a36", "#82ad45", "#cdd97c"],
  snake: ["#37775a", "#82a665", "#d0c983"],
} as const;

function leafBlade(species: Species) {
  const positions: number[] = [],
    colors: number[] = [],
    indices: number[] = [];
  const [dark, light, rib] = palettes[species].map(
    (value) => new T.Color(value),
  );
  const across = [-1, -0.55, -0.025, 0.025, 0.55, 1];
  const color = new T.Color();
  for (let row = 0; row <= 14; row++) {
    const t = row / 14;
    const fullness = Math.sin(Math.PI * t);
    for (const [col, u] of across.entries()) {
      const edge = Math.abs(u);
      let width = 0.223 * Math.sin(Math.PI * t ** 0.88) ** 0.59;
      let height = 0.135 * fullness - 0.062 * t * t;
      if (species === "pothos")
        width = 0.212 * Math.sin(Math.PI * t ** 0.61) ** 0.61;
      if (species === "snake") {
        width = 0.078 * Math.sin(Math.PI * t ** 0.73) ** 0.58;
        height = 0.07 * Math.sin(t * Math.PI * 1.7);
      }
      positions.push(
        0.68 * t,
        height - edge ** 0.8 * fullness * 0.066,
        u * (width + 0.0002),
      );
      color
        .copy(dark)
        .lerp(
          light,
          0.12 +
            0.47 * t +
            0.18 * (1 - edge) +
            0.11 * Math.sin(row * 2.1 + u * 2),
        );
      if (edge < 0.03) color.lerp(rib, species === "snake" ? 0.17 : 0.57);
      if (species === "snake" && edge > 0.9) color.lerp(rib, 0.72);
      if (species === "pothos" && col === 4)
        color.lerp(rib, 0.24 + 0.2 * Math.sin(row));
      colors.push(color.r, color.g, color.b);
      const i = row * across.length + col;
      if (row < 14 && col + 1 < across.length)
        indices.push(
          i,
          i + 1,
          i + across.length,
          i + 1,
          i + across.length + 1,
          i + across.length,
        );
    }
  }
  const geometry = new T.BufferGeometry();
  geometry.setAttribute("position", new T.Float32BufferAttribute(positions, 3));
  geometry.setAttribute("color", new T.Float32BufferAttribute(colors, 3));
  geometry.setIndex(indices);
  geometry.computeVertexNormals();
  return geometry;
}

function slipCastPot(species: Species) {
  const profile =
    species === "pothos"
      ? [
          [0, 0.015],
          [0.21, 0.015],
          [0.24, 0.05],
          [0.31, 0.14],
          [0.34, 0.27],
          [0.31, 0.38],
          [0.29, 0.42],
          [0.27, 0.42],
          [0.25, 0.35],
        ]
      : [
          [0, 0.015],
          [0.225, 0.015],
          [0.24, 0.044],
          [0.31, 0.33],
          [0.33, 0.36],
          [0.34, 0.405],
          [0.33, 0.43],
          [0.297, 0.43],
          [0.29, 0.39],
        ];
  return new T.LatheGeometry(
    profile.map(([r, y]) => new T.Vector2(r, y)),
    36,
  );
}

function blade(k: ModelKit, parent: T.Group, species: Species) {
  const mesh = k.shape(
    parent,
    "leaf/" + species,
    () => leafBlade(species),
    "#fffef8",
    0,
    0,
    0,
  );
  mesh.material.vertexColors = true;
  mesh.material.side = T.DoubleSide;
  mesh.material.roughness = 0.63;
  return mesh;
}

export function foliage(
  k: ModelKit,
  g: T.Group,
  hanging = false,
  upright = false,
) {
  const species: Species = hanging ? "pothos" : upright ? "snake" : "rubber";
  const clay =
    species === "pothos"
      ? "#c3af85"
      : species === "snake"
        ? "#aa6847"
        : "#c47950";
  const pot = k.shape(
    g,
    "pot/" + species,
    () => slipCastPot(species),
    clay,
    0,
    0,
    0,
  );
  pot.material.roughness = hanging ? 0.36 : 0.77;
  k.cylinder(g, "#5a4030", 0.292, 0.29, 0.022, 0, 0.386, 0);
  const stems = new T.Group();
  const count = upright ? 11 : 9;
  for (let i = 0; i < count; i++) {
    const stem = k.group(stems, 0, 0.39, 0);
    stem.rotation.y = i * 2.39996 + (upright ? 0.8 : 0.21);
    const inner = i / count;
    const h = upright ? 0.07 : 0.1 + inner * 0.42;
    const reach = upright
      ? 0.055 + (1 - inner) * 0.12
      : 0.12 + (1 - inner) * 0.11;
    const stalk = k.cylinder(
      stem,
      "#648046",
      0.014,
      0.021,
      Math.hypot(h, reach),
      reach / 2,
      h / 2,
      0,
    );
    stalk.rotation.z = -Math.atan2(reach, h);
    const leaf = blade(k, stem, species);
    leaf.position.set(reach, h, 0);
    leaf.rotation.z = (upright ? 0.85 : 0.02) + inner * (upright ? 0.59 : 1.02);
    leaf.rotation.x = Math.sin(i * 1.8) * 0.36;
    leaf.scale.set(0.84 + inner * 0.45, 1, 0.88 + 0.16 * Math.sin(i));
  }
  if (hanging) {
    for (let i = 0; i < 8; i++) {
      const y = 0.34 - i * 0.12,
        x = -0.15 + Math.sin(i * 0.8) * 0.08;
      k.cylinder(stems, "#627345", 0.013, 0.014, 0.15, x, y, 0.34);
      const leaf = blade(k, stems, species);
      leaf.position.set(x, y, 0.34);
      leaf.scale.set(0.49, 0.57, 0.7);
      leaf.rotation.set(0, -0.55, i % 2 ? -0.85 : -2.45);
    }
  }
  stems.updateMatrixWorld(true);
  const batches = new Map<T.MeshStandardMaterial, T.Mesh[]>();
  stems.traverse((node) => {
    if (!(node instanceof T.Mesh)) return;
    const parts = batches.get(node.material) ?? [];
    parts.push(node);
    batches.set(node.material, parts);
  });
  for (const [material, parts] of batches) {
    const key = ["foliage", species, upright, material.uuid].join("/");
    const combined = k.shape(g, key, () => {
      const copies = parts.map((part) => part.geometry.clone().applyMatrix4(part.matrixWorld));
      try {
        return mergeGeometries(copies);
      } finally {
        for (const copy of copies) copy.dispose();
      }
    }, "#fffef8", 0, 0, 0);
    combined.material = material;
  }
}
