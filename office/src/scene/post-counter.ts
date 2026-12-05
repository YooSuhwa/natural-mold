import type { Group } from "three";
import { courierDelivery } from "./courier-delivery";
import { pigeon, sealedEnvelope } from "./courier";
import type { roomFinishes } from "./finishes";
import { fixture } from "./fixtures";
import { honey, oak, plant } from "./furniture";
import type { ModelKit } from "./model";

export function receptionDesk(
  k: ModelKit,
  g: Group,
  finishes: ReturnType<typeof roomFinishes>,
) {
  const walnut = "#815631";
  const brass = "#b89453";
  k.box(g, walnut, 3.54, 0.12, 1.53, 0, 0.08, 0, 0.057);
  // A short solid carcass leaves two actual sorting slots open at the right end.
  k.box(g, oak, 2.47, 0.99, 1.46, -0.51, 0.609, 0, 0.12);
  for (const z of [-0.67, 0.67]) {
    k.box(g, oak, 1.13, 0.99, 0.153, 1.175, 0.61, z, 0.065);
  }
  k.box(g, walnut, 0.067, 0.96, 1.37, 0.76, 0.61, 0);
  for (const [y, seal] of [
    [0.2, "#ae6346"],
    [0.642, brass],
  ] as const) {
    k.box(g, walnut, 1.02, 0.075, 1.35, 1.23, y, 0, 0.032);
    const pile = k.group(g, 1.41, y + 0.04, 0.02);
    for (const [i, shade] of [
      "#d7b68b",
      "#f0d9b1",
      "#dec59d",
      "#f8e3ba",
    ].entries()) {
      const sheet = k.box(
        pile,
        shade,
        0.57,
        0.027,
        0.94,
        0.014 * (i % 2),
        0.014 + i * 0.027,
        0,
        0.012,
      );
      sheet.rotation.y = 0.018 * (i - 1);
    }
    // The parcel flap hangs toward the open end of the cubby.
    const parcel = k.group(pile, 0.026, 0.17, 0);
    k.box(parcel, "#ddbd91", 0.54, 0.125, 0.87, 0, 0, 0, 0.027);
    for (const sign of [-1, 1]) {
      const fold = k.box(
        parcel,
        "#a37c52",
        0.009,
        0.012,
        0.395,
        0.271,
        0.014,
        sign * 0.195,
        0.004,
      );
      fold.rotation.x = -sign * 0.18;
    }
    k.oval(parcel, seal, 0.017, 0.045, 0.055, 0.275, -0.014, 0);
  }
  k.box(g, walnut, 3.61, 0.083, 1.59, 0, 1.103, 0, 0.039);
  k.box(g, honey, 3.7, 0.173, 1.67, 0, 1.191, 0, 0.085);
  k.box(g, "#715338", 1.77, 0.446, 0.044, -0.32, 0.695, 0.75, 0.021);
  finishes.placard.position.set(-0.32, 0.695, 0.773);
  g.add(finishes.placard);
  for (const x of [-1.116, 0.476]) {
    for (const y of [0.561, 0.829])
      k.oval(g, brass, 0.018, 0.018, 0.009, x, y, 0.777);
  }
  for (const x of [-1.42, -1.28, 0.83, 0.97, 1.11]) {
    k.box(g, "#ad7041", 0.026, 0.72, 0.025, x, 0.61, 0.741, 0.009);
  }
  const perch = k.group(g, 0.11, 1.28, -0.07);
  perch.rotation.y = 0.87;
  k.box(perch, walnut, 0.59, 0.077, 0.37, 0, 0.042, 0, 0.034);
  for (const x of [-0.21, 0.21])
    k.oval(perch, brass, 0.022, 0.009, 0.022, x, 0.082, 0.107);
  k.box(perch, oak, 0.13, 0.27, 0.14, 0, 0.196, 0);
  k.cylinder(perch, oak, 0.078, 0.078, 0.84, 0, 0.345, 0).rotation.z =
    Math.PI / 2;
  const bird = pigeon(k, k.group(perch, 0, 0.348, 0));

  const bell = k.group(g, -0.81, 1.279, 0.405);
  k.cylinder(bell, "#483d34", 0.231, 0.25, 0.058, 0, 0.029, 0);
  k.cylinder(bell, brass, 0.211, 0.229, 0.029, 0, 0.071, 0);
  k.cylinder(bell, "#6d573b", 0.186, 0.201, 0.016, 0, 0.093, 0);
  k.oval(bell, brass, 0.186, 0.151, 0.186, 0, 0.109, 0);
  k.cylinder(bell, "#8c6b39", 0.026, 0.028, 0.06, 0, 0.266, 0);
  k.oval(bell, brass, 0.054, 0.031, 0.054, 0, 0.304, 0);
  const succulent = k.group(g, -1.415, 1.279, -0.205);
  succulent.scale.setScalar(0.59);
  plant(k, succulent, true);
  const cup = k.group(g, -0.86, 1.279, -0.31);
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
  const mail = k.group(g, 0.93, 1.301, 0.52);
  mail.name = "dispatch-envelope";
  mail.rotation.set(-Math.PI / 2, 0, -0.09);
  sealedEnvelope(k, mail);
  const counter = fixture(g, [[0, 0, 3.7, 1.67]], {
    closeup: [1.06, 1.2, 0.18],
    visitor: [2.75, 0.02, 0.33],
    envelope: [0.93, 1.33, 0.52],
  });
  return { ...counter, ...courierDelivery(bird, mail) };
}
