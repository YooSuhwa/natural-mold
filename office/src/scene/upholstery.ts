import * as T from "three";
import { readingVolume } from "./reading-volume";
import { ModelKit } from "./model";
import { honey, oak } from "./furniture";

type Cover = "linen" | "leather";

function coverMap(kind: Cover) {
  const canvas = document.createElement("canvas");
  canvas.width = canvas.height = 128;
  const c = canvas.getContext("2d")!;
  c.fillStyle = "#f3eee5";
  c.fillRect(0, 0, 128, 128);
  let seed = 83;
  function random() {
    seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0;
    return seed / 4294967296;
  }
  if (kind === "linen") {
    for (let i = 0; i < 128; i += 3) {
      c.fillStyle = "rgba(95,73,49,.21)";
      c.fillRect(i, 0, 1, 128);
      c.fillRect(0, i, 128, 1);
      for (let j = 0; j < 128; j += 6) {
        c.fillStyle = "rgba(255,255,249,.34)";
        c.fillRect(j + (i % 6), i + 1, 2, 1);
      }
    }
  } else {
    for (let i = 0; i < 2400; i++) {
      c.fillStyle = i % 2 ? "rgba(96,64,44,.15)" : "rgba(255,255,245,.28)";
      c.fillRect(random() * 128, random() * 128, 1 + random() * 2, 1);
    }
  }
  const map = new T.CanvasTexture(canvas);
  map.wrapS = map.wrapT = T.RepeatWrapping;
  map.repeat.set(3, 3);
  map.anisotropy = 4;
  map.colorSpace = T.SRGBColorSpace;
  return map;
}

function cushion(
  k: ModelKit,
  parent: T.Group,
  kind: Cover,
  color: string,
  seam: string,
  x: number,
  y: number,
  z: number,
  width: number,
  height: number,
  depth: number,
) {
  const group = k.group(parent, x, y, z);
  const panel = k.box(group, color, 1, 1, 1, 0, 0, 0, 0.26);
  panel.scale.set(width, height, depth);
  panel.material = k.surface(kind + color, () => {
    const tile = k.surface(
      kind,
      () => new T.MeshStandardMaterial({ map: coverMap(kind) }),
    ).map;
    return new T.MeshStandardMaterial({
      color,
      map: tile,
      bumpMap: tile,
      bumpScale: kind === "linen" ? 0.009 : 0.004,
      roughness: kind === "linen" ? 0.9 : 0.46,
    });
  });
  const a = width / 2,
    b = depth / 2;
  const rx = width * 0.26,
    rz = depth * 0.26;
  k.shape(
    group,
    `welt/${width}/${depth}`,
    () => {
      const edge = new T.Shape();
      edge.moveTo(-a + rx, -b);
      edge.lineTo(a - rx, -b);
      edge.quadraticCurveTo(a, -b, a, -b + rz);
      edge.lineTo(a, b - rz);
      edge.quadraticCurveTo(a, b, a - rx, b);
      edge.lineTo(-a + rx, b);
      edge.quadraticCurveTo(-a, b, -a, b - rz);
      edge.lineTo(-a, -b + rz);
      edge.quadraticCurveTo(-a, -b, -a + rx, -b);
      const contour = edge
        .getSpacedPoints(72)
        .slice(0, -1)
        .map((p) => new T.Vector3(p.x, 0, p.y));
      return new T.TubeGeometry(
        new T.CatmullRomCurve3(contour, true),
        80,
        0.009,
        5,
        true,
      );
    },
    seam,
    0,
    height * 0.17,
    0,
  );
  return group;
}

export function loungeSeating(k: ModelKit, lounge: T.Group) {
  const sofa = k.group(lounge, -0.8, 0, 0.30);
  for (const x of [-1.42, 1.42])
    for (const z of [-0.44, 0.45]) {
      k.cylinder(sofa, "#815631", 0.095, 0.071, 0.25, x, 0.15, z).rotation.z =
        -x * 0.065;
    }
  k.box(sofa, "#ad7041", 3.74, 0.15, 1.47, 0, 0.28, -0.15, 0.06);
  cushion(k, sofa, "linen", "#aa552b", "#935030", 0, 0.42, -0.15, 3.86, 0.37, 1.55);
  for (const x of [-0.86, 0.86]) {
    cushion(
      k,
      sofa,
      "linen",
      "#cc7541",
      "#ad5f36",
      x,
      0.645,
      0,
      1.71,
      0.25,
      1.25,
    );
    const back = cushion(
      k,
      sofa,
      "linen",
      "#c06d3e",
      "#a45530",
      x,
      1.018,
      -0.89,
      1.73,
      0.36,
      0.8,
    );
    back.rotation.x = Math.PI / 2 - 0.135;
  }
  for (const x of [-1.86, 1.86]) {
    cushion(
      k,
      sofa,
      "linen",
      "#bb6638",
      "#a75934",
      x,
      0.77,
      -0.12,
      0.3,
      0.74,
      1.5,
    );
  }
  for (const [x, color, seam, tilt] of [
    [-0.97, "#e7ce99", "#ccb584", 0.16],
    [1.06, "#8eaa70", "#748d5e", -0.25],
  ] as const) {
    const pillow = cushion(
      k,
      sofa,
      "linen",
      color,
      seam,
      x,
      0.96,
      -0.49,
      0.59,
      0.24,
      0.54,
    );
    pillow.name = x < 0 ? "sofa-pillow-left" : "sofa-pillow-right";
    pillow.rotation.set(Math.PI / 2 - 0.3, 0.02, tilt);
  }

  const recliner = k.group(lounge, 2.35, 0, 0.15);
  k.cylinder(recliner, "#403b36", 0.37, 0.44, 0.12, 0, 0.1, 0.1);
  k.box(recliner, "#533e32", 1.32, 0.27, 0.86, 0, 0.29, 0.04, 0.115);
  cushion(
    k,
    recliner,
    "leather",
    "#724b35",
    "#503329",
    0,
    0.52,
    0.04,
    1.52,
    0.34,
    0.9,
  );
  const carriage = k.group(recliner, 0, 0.55, -0.55);
  carriage.scale.x = 1.55;
  carriage.name = "massage-back-hinge";
  const back = cushion(
    k,
    carriage,
    "leather",
    "#65432f",
    "#4d3528",
    0,
    0.495,
    -0.035,
    0.94,
    0.32,
    1.22,
  );
  back.rotation.x = Math.PI / 2 - 0.19;
  const headrest = cushion(
    k,
    carriage,
    "leather",
    "#846044",
    "#644832",
    0,
    0.94,
    0.085,
    0.71,
    0.19,
    0.27,
  );
  headrest.rotation.x = Math.PI / 2 - 0.2;
  cushion(
    k,
    recliner,
    "leather",
    "#865d41",
    "#684a36",
    0,
    0.665,
    0.045,
    1.1,
    0.18,
    0.71,
  );
  for (const x of [-0.746, 0.746]) {
    const armrest = cushion(
      k,
      recliner,
      "leather",
      "#865b3e",
      "#64442f",
      x,
      0.755,
      0.02,
      0.26,
      0.45,
      0.89,
    );
    armrest.name = x < 0 ? "massage-left-armrest" : "massage-right-armrest";
    const grip = k.group(armrest, Math.sign(x) * 0.016, 0.313, 0.26);
    grip.name = x < 0 ? "massage-left-grip" : "massage-right-grip";
    k.box(
      recliner,
      "#474641",
      0.065,
      0.13,
      0.73,
      x * 0.62,
      0.34,
      0.53,
    ).rotation.x = -0.15;
  }
  const footrest = k.group(recliner, 0, 0.42, 0.46);
  footrest.name = "massage-foot-hinge";
  const calf = cushion(
    k,
    footrest,
    "leather",
    "#745039",
    "#543a2e",
    0,
    -0.01,
    0.32,
    0.78,
    0.25,
    0.65,
  );
  calf.rotation.x = 0.31;
  for (const x of [-0.19, 0.19]) {
    const leg = cushion(
      k,
      footrest,
      "leather",
      "#876047",
      "#69503e",
      x,
      0.09,
      0.305,
      0.34,
      0.16,
      0.5,
    );
    leg.rotation.x = 0.31;
  }
  const remote = k.box(
    recliner,
    "#403d37",
    0.12,
    0.039,
    0.24,
    0.416,
    0.982,
    0.14,
    0.014,
  );
  k.box(remote, "#729390", 0.085, 0.012, 0.07, 0, 0.023, -0.052, 0);
  return sofa;
}

export function loungeTable(k: ModelKit, lounge: T.Group, sofaCenterX: number) {
  const g = k.group(lounge, sofaCenterX, 0, 1.75);
  k.box(g, honey, 1.21, 0.17, 0.66, 0, 0.59, 0, 0.084);
  for (const x of [-0.46, 0.46])
    for (const z of [-0.2, 0.2]) {
      const leg = k.cylinder(g, oak, 0.087, 0.055, 0.55, x, 0.285, z);
      leg.rotation.set(z * 0.29, 0, -x * 0.15);
    }
  for (const [index, y] of [0.785, 0.712].entries()) {
    const issue = k.group(g, -0.08, y, index * 0.02);
    issue.rotation.set(0, index ? 0.06 : -0.16, Math.PI / 2, "YXZ");
    readingVolume(
      k,
      issue,
      "magazine",
      0.51,
      0.37,
      index ? "#a36e57" : "#476f72",
      index,
    );
  }
  k.cylinder(g, "#e7ca97", 0.133, 0.122, 0.21, 0.38, 0.782, 0.02);
  k.cylinder(g, "#724b35", 0.103, 0.103, 0.007, 0.38, 0.887, 0.02);
  k.shape(
    g,
    "teacup-handle",
    () => new T.TorusGeometry(0.07, 0.021, 8, 18),
    "#e7ca97",
    0.512,
    0.79,
    0.02,
  );
  return g;
}
