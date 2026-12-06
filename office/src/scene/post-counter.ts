import { ExtrudeGeometry, Shape, type Group } from "three";
import { courierDelivery } from "./courier-delivery";
import { dressPost, pigeon } from "./courier";
import type { roomFinishes } from "./finishes";
import { receptionMail } from "./reception-mail";
import { fixture } from "./fixtures";
import { honey, oak, plant } from "./furniture";
import type { ModelKit } from "./model";
import type { OfficeSkin } from "./office-skin";

const span = 3.53;
const depth = 2.05;

function quarterCounter(w: number, d: number, h: number) {
  const shape = new Shape();
  shape.moveTo(0, 0);
  shape.lineTo(w, 0);
  shape.absellipse(0, 0, w, d, 0, Math.PI / 2, false);
  shape.lineTo(0, 0);
  const geometry = new ExtrudeGeometry(shape, {
    depth: h,
    steps: 1,
    curveSegments: 18,
    bevelSegments: 2,
    bevelSize: 0.025,
    bevelThickness: 0.025,
  });
  const position = geometry.getAttribute("position");
  const uv = geometry.getAttribute("uv");
  for (const { start, count, materialIndex } of geometry.groups)
    for (let i = start; i < start + count; i++) {
      const x = position.getX(i), d = position.getY(i);
      // Keep the wood grain on the veneer and the rounded face.
      uv.setXY(i, materialIndex === 0 ? x / w : (x - d + depth) / (span + depth),
        materialIndex === 0 ? d / depth : position.getZ(i) / h);
    }
  return geometry;
}

function counterSurface(k: ModelKit, g: Group, color: string, w: number, d: number, h: number, y: number) {
  const mesh = k.shape(g, `reception:${w}/${d}/${h}`, () => quarterCounter(w, d, h), color, 0.025, y, -0.025);
  mesh.rotation.x = -Math.PI / 2;
  return mesh;
}

export function receptionDesk(
  k: ModelKit,
  g: Group,
  finishes: ReturnType<typeof roomFinishes>,
) {
  const walnut = "#815631";
  const brass = "#b89453";
  counterSurface(k, g, walnut, span - 0.04, depth - 0.04, 0.115, 0.04);
  counterSurface(k, g, oak, span - 0.15, depth - 0.1, 0.97, 0.145);
  counterSurface(k, g, walnut, span - 0.055, depth - 0.015, 0.068, 1.099);
  counterSurface(k, g, honey, span, depth, 0.12, 1.159);

  // Mount the plaque on the tangent of the curve, facing the office aisle.
  const sign = k.group(g, 2.19, 0.69, -1.70);
  sign.rotation.y = 2.7;
  k.box(sign, walnut, 1.21, 0.35, 0.074, 0, 0, 0, 0.034);
  finishes.placard.position.set(0, 0, 0.042);
  finishes.placard.scale.setScalar(0.66);
  sign.add(finishes.placard);

  const mailboxes = receptionMail(k, g);
  const perch = k.group(g, 1.93, 1.306, -0.5);
  perch.rotation.y = 1.94;
  k.box(perch, walnut, 0.59, 0.077, 0.37, 0, 0.042, 0, 0.034);
  for (const x of [-0.21, 0.21])
    k.oval(perch, brass, 0.022, 0.009, 0.022, x, 0.082, 0.107);
  k.box(perch, oak, 0.13, 0.27, 0.14, 0, 0.196, 0);
  k.cylinder(perch, oak, 0.078, 0.078, 0.84, 0, 0.345, 0).rotation.z =
    Math.PI / 2;
  const bird = pigeon(k, k.group(perch, 0, 0.348, 0));

  const bell = k.group(g, 2.77, 1.306, -0.42);
  k.cylinder(bell, "#483d34", 0.231, 0.25, 0.058, 0, 0.029, 0);
  k.cylinder(bell, brass, 0.211, 0.229, 0.029, 0, 0.071, 0);
  k.cylinder(bell, "#6d573b", 0.186, 0.201, 0.016, 0, 0.093, 0);
  k.oval(bell, brass, 0.186, 0.151, 0.186, 0, 0.109, 0);
  k.cylinder(bell, "#8c6b39", 0.026, 0.028, 0.06, 0, 0.266, 0);
  k.oval(bell, brass, 0.054, 0.031, 0.054, 0, 0.304, 0);
  const succulent = k.group(g, 0.51, 1.306, -0.36);
  succulent.scale.setScalar(0.59);
  plant(k, succulent, true);
  const cup = k.group(g, 1.05, 1.306, -0.41);
  k.cylinder(cup, "#dbba80", 0.153, 0.126, 0.255, 0, 0.128, 0);
  k.cylinder(cup, "#70533b", 0.129, 0.128, 0.018, 0, 0.255, 0);
  for (const [offset, color] of [
    [-0.056, "#547b6b"],
    [0.045, "#b8844c"],
  ] as const) {
    const pen = k.group(cup, offset, 0.255, 0);
    pen.rotation.z = -offset * 3;
    k.cylinder(pen, color, 0.026, 0.026, 0.285, 0, 0.121, 0);
    k.cylinder(pen, "#c3a97b", 0.015, 0.027, 0.034, 0, 0.28, 0);
  }
  const mail = k.group(g, 2.29, 1.328, -0.98);
  mail.name = "dispatch-envelope";
  mail.rotation.set(-Math.PI / 2, 0, -0.09);
  dressPost(k, mail, "default");
  const courier = courierDelivery(bird, mail, (letter, skin) => dressPost(k, letter, skin));
  const counter = fixture(g, [[1.77, -0.59, 3.54, 1.18], [1.27, -1.61, 2.54, 0.87]], {
    closeup: [1.77, 1.57, -0.86],
    visitor: [3.45, 0.02, -2.2],
    envelope: [2.29, 1.35, -0.98],
  });
  return {
    ...counter,
    ...courier,
    mailboxes,
    setSkin(skin: OfficeSkin) {
      courier.setSkin(skin);
      mailboxes.setSkin(skin);
    },
    ringBell(since: number) {
      bell.rotation.z = since < 0.52 ? Math.sin(since * 67) * (1 - since / 0.52) * 0.15 : 0;
      bell.position.y = 1.306 + (since < 0.52 ? Math.sin(since * 54) ** 2 * (1 - since / 0.52) * 0.039 : 0);
    },
  };
}
