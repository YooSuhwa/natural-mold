import * as T from "three";
import type { ModelKit } from "./model";

function taperedHat(winter: boolean) {
  const profile = (winter
    ? [[0.35, 0], [0.34, 0.10], [0.26, 0.24], [0.16, 0.39], [0.09, 0.46], [0.032, 0.47]]
    : [[0.33, 0], [0.3, 0.14], [0.21, 0.31], [0.12, 0.49], [0.04, 0.57], [0.007, 0.57]])
    .map(([r, y]) => new T.Vector2(r, y));
  const shape = new T.LatheGeometry(profile, 36);
  const vertices = shape.getAttribute("position");
  for (let i = 0; i < vertices.count; i++) {
    const curl = (vertices.getY(i) / (winter ? 0.47 : 0.57)) ** 2;
    vertices.setX(i, vertices.getX(i) - curl * (winter ? 0.37 : 0.31));
    vertices.setY(i, vertices.getY(i) - curl ** 3 * (winter ? 0.11 : 0.04));
  }
  shape.computeVertexNormals();
  return shape;
}

function ribbon(k: ModelKit, costume: T.Group, color: string, knot: string) {
  const bow = k.group(costume, 0, 0.621, 0.484);
  for (const side of [-1, 1]) {
    k.oval(bow, color, 0.14, 0.086, 0.057, side * 0.127, -0.008, 0).rotation.z = side * 0.28;
    k.oval(bow, knot, 0.073, 0.012, 0.008, side * 0.138, -0.013, 0.051).rotation.z = side * 0.12;
  }
  k.oval(bow, knot, 0.074, 0.075, 0.071, 0, 0, 0.031);
  return bow;
}

export function santaCourier(k: ModelKit, costume: T.Group) {
  const hat = k.group(costume, 0.035, 1.209, 0.019);
  hat.rotation.z = -0.12;
  k.oval(hat, "#f8ecd7", 0.394, 0.105, 0.355, 0, 0.024, 0);
  k.shape(hat, "courier-santa-felt", () => taperedHat(true), "#b93643", 0, 0.056, 0);
  k.oval(hat, "#fff2d7", 0.099, 0.098, 0.095, -0.391, 0.423, 0);
  const bow = ribbon(k, costume, "#3d7755", "#6b9463");
  k.cylinder(bow, "#b89453", 0.03, 0.054, 0.081, 0, -0.081, 0.086);
  k.oval(bow, "#edbc57", 0.061, 0.026, 0.054, 0, -0.12, 0.085);
  k.oval(bow, "#674836", 0.022, 0.011, 0.025, 0, -0.135, 0.085);
}

export function halloweenCourier(k: ModelKit, costume: T.Group) {
  const hat = k.group(costume, 0.02, 1.218, 0.02);
  hat.rotation.z = -0.115;
  k.oval(hat, "#4c3659", 0.45, 0.064, 0.39, 0, 0.007, 0.016);
  k.shape(hat, "courier-witch-felt", () => taperedHat(false), "#543a60", 0, 0.031, 0);
  k.cylinder(hat, "#bf7845", 0.318, 0.346, 0.084, 0, 0.072, 0);
  k.box(hat, "#d6a356", 0.143, 0.103, 0.021, 0, 0.078, 0.321, 0.015);
  k.box(hat, "#7e4e44", 0.087, 0.058, 0.021, 0, 0.079, 0.335, 0.012);
  const bow = ribbon(k, costume, "#58335c", "#8a4f7a");
  for (const x of [-0.03, 0, 0.03])
    k.oval(bow, "#e69846", 0.035, 0.047, 0.026, x, -0.006, 0.105);
  k.oval(bow, "#708254", 0.013, 0.02, 0.014, 0, 0.046, 0.103);
}
