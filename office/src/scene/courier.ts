import * as T from "three";
import type { ModelKit } from "./model";

const breast = new T.Color("#d4c7b7");
const neck = new T.Color("#679d99");
const crown = new T.Color("#81899d");

/** Turn the whole silhouette at once, then move the rings forward into the head. */
function plumage() {
  const profile = new T.CatmullRomCurve3(
    [
      [0.001, 0.16, -0.13],
      [0.26, 0.21, -0.15],
      [0.44, 0.42, -0.12],
      [0.456, 0.63, -0.07],
      [0.396, 0.88, 0.05],
      [0.343, 1.07, 0.145],
      [0.36, 1.26, 0.195],
      [0.3, 1.48, 0.2],
      [0.15, 1.58, 0.2],
      [0.001, 1.605, 0.2],
    ].map(([r, y, z]) => new T.Vector3(r, y, z)),
  );
  const rings = profile.getPoints(44);
  const body = new T.LatheGeometry(
    rings.map((p) => new T.Vector2(p.x, p.y)),
    40,
  );
  const pos = body.getAttribute("position");
  const colors = [];
  const color = new T.Color();
  for (let i = 0; i < pos.count; i++) {
    const { y, z } = rings[i % rings.length];
    const depth = T.MathUtils.lerp(
      1.38,
      1.01,
      T.MathUtils.smoothstep(y, 0.61, 1.17),
    );
    pos.setZ(i, pos.getZ(i) * depth + z);
    const band = y + 0.1 * pos.getZ(i);
    color.copy(breast).lerp(neck, T.MathUtils.smoothstep(band, 0.68, 0.97));
    color.lerp(crown, T.MathUtils.smoothstep(band, 0.96, 1.23));
    colors.push(color.r, color.g, color.b);
  }
  body.setAttribute("color", new T.Float32BufferAttribute(colors, 3));
  body.computeVertexNormals();
  return body;
}

function foldedWing() {
  const wing = new T.SphereGeometry(1, 52, 32);
  const vertices = wing.getAttribute("position");
  const shoulder = new T.Color("#c7c6cf");
  const tip = new T.Color("#83899c");
  const bars = new T.Color("#4a5367");
  const pigment = new T.Color();
  const colors = [];
  for (let i = 0; i < vertices.count; i++) {
    const z = vertices.getZ(i);
    const y = vertices.getY(i);
    const cross = z + y * 0.32 + Math.cos(y * 11) * 0.036;
    const d = Math.min(Math.abs(cross + 0.49), Math.abs(cross + 0.005));
    pigment
      .copy(tip)
      .lerp(shoulder, T.MathUtils.smoothstep(z, -0.7, 0.32))
      .lerp(bars, 1 - T.MathUtils.smoothstep(d, 0.074, 0.115));
    colors.push(pigment.r, pigment.g, pigment.b);
  }
  wing.setAttribute("color", new T.Float32BufferAttribute(colors, 3));
  return wing;
}

const envelopeInk = "#aa8255";

export function sealedEnvelope(k: ModelKit, g: T.Group, width = 0.54) {
  const height = width * 0.63;
  k.box(g, "#f5dfae", width, height, 0.034, 0, 0, 0, 0.015);
  for (const sign of [-1, 1]) {
    const dx = width * 0.46,
      dy = height * 0.54;
    const seam = k.box(
      g,
      envelopeInk,
      Math.hypot(dx, dy),
      0.01,
      0.009,
      (sign * dx) / 2,
      height * 0.15,
      0.021,
      0,
    );
    seam.rotation.z = sign * Math.atan2(dy, dx);
  }
  k.oval(
    g,
    "#b06b46",
    width * 0.078,
    width * 0.07,
    0.017,
    0,
    -height * 0.12,
    0.029,
  );
}

export function pigeon(k: ModelKit, g: T.Group) {
  const body = k.shape(g, "courier-plumage", plumage, "#fffffb", 0, 0, 0);
  body.material.vertexColors = true;
  for (const side of [-1, 1]) {
    const eye = k.group(g, side * 0.315, 1.292, 0.344);
    eye.rotation.y = side * 1.12;
    k.oval(eye, "#605e67", 0.076, 0.08, 0.034, 0, 0, 0);
    k.oval(eye, "#25292e", 0.067, 0.071, 0.032, 0, 0.002, 0.016);
    k.oval(eye, "#fff3da", 0.016, 0.016, 0.009, -0.02, 0.029, 0.042);
    const wing = k.group(g, side * 0.36, 0.68, -0.18);
    wing.rotation.x = -0.24;
    wing.rotation.z = -side * 0.15;
    for (let i = 0; i < 3; i++) {
      k.oval(
        wing,
        ["#586076", "#697187", "#80899a"][i],
        0.081,
        0.104,
        0.41,
        side * (0.034 + i * 0.027),
        -0.103 + i * 0.069,
        -0.24 + i * 0.018,
      );
    }
    const coverts = k.shape(
      wing,
      "courier-wing",
      foldedWing,
      "#fffffb",
      0,
      0.015,
      -0.035,
    );
    coverts.scale.set(0.164, 0.23, 0.455);
    k.cylinder(g, "#bc795e", 0.041, 0.052, 0.16, side * 0.16, 0.15, -0.03);
    for (const angle of [-0.36, 0.05, 0.43]) {
      const toe = k.oval(
        g,
        "#c98568",
        0.029,
        0.038,
        0.092,
        side * 0.16 + Math.sin(angle) * 0.088,
        0.081,
        0.008,
      );
      toe.rotation.set(-0.52, angle, 0);
    }
  }
  for (let i = -1; i <= 1; i++) {
    const feather = k.oval(
      g,
      i === 0 ? "#6b7187" : "#5b6376",
      0.116,
      0.076,
      0.42,
      i * 0.12,
      0.31,
      -0.59,
    );
    feather.rotation.set(-0.27, -i * 0.2, 0);
  }
  k.oval(g, "#c0b9ad", 0.11, 0.071, 0.086, 0, 1.213, 0.527);
  const bill = k.cylinder(g, "#504b50", 0.009, 0.096, 0.263, 0, 1.146, 0.629);
  bill.rotation.x = 1.9;
  const mail = k.group(g);
  mail.rotation.set(-0.1, -1.08, -0.19);
  // Align a corner of the letter with the tapered end of the bill.
  mail.position
    .copy(bill.position)
    .add(new T.Vector3(0, 0.1315, 0).applyQuaternion(bill.quaternion))
    .sub(new T.Vector3(-0.21, 0.153, 0).applyQuaternion(mail.quaternion));
  sealedEnvelope(k, mail, 0.5);

  const strapPath = new T.CatmullRomCurve3([
    new T.Vector3(0.29, 0.9, 0.2),
    new T.Vector3(0.2, 0.8, 0.5),
    new T.Vector3(-0.07, 0.64, 0.54),
    new T.Vector3(-0.29, 0.52, 0.39),
    new T.Vector3(-0.43, 0.44, 0.1),
  ]);
  k.shape(
    g,
    "courier-strap",
    () => new T.TubeGeometry(strapPath, 22, 0.042, 6, false),
    "#a67337",
    0,
    0,
    0,
  );
  const bag = k.group(g, -0.418, 0.42, 0.066);
  bag.rotation.set(0.02, -1.12, -0.1);
  k.box(bag, "#a26731", 0.46, 0.315, 0.155, 0, 0, 0, 0.068);
  k.box(bag, "#c5924d", 0.445, 0.18, 0.065, 0, 0.078, 0.07, 0.029);
  k.box(bag, "#b89453", 0.089, 0.085, 0.036, 0, -0.006, 0.114);
}
