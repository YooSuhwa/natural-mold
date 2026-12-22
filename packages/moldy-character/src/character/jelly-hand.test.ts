import { Group, MathUtils, Vector3 } from "three";
import { expect, it } from "vitest";
import {
  ARM_LENGTH, ARM_ROWS, ARM_SIDES, JOINT_END, JOINT_FLARE, JOINT_START, armSpan, createJellyHand, createJellySkin,
} from "./jelly-hand";
import { radiusAt } from "./surface";
import { bodyDimensions } from "./shape";

const shapes = ["normal", "tall", "mini", "chubby"] as const;

it.each(shapes.flatMap((shape) => [[shape, "fixed"], [shape, "fitted"]] as const))(
  "bends from the chest with even thickness on a %s body with %s arms",
  (shape, arms) => {
    const fitted = arms === "fitted";
    const material = createJellySkin();
    const arm = createJellyHand(material, 1, "employee", fitted);
    const body = new Group(), posture = new Group();
    const { widthScale, heightScale } = bodyDimensions(shape);
    body.scale.set(widthScale, heightScale, widthScale);
    body.add(posture);
    posture.add(arm.mount);
    const points = arm.mesh.geometry.getAttribute("position");
    const vertex = (i: number) => arm.mesh.localToWorld(new Vector3().fromBufferAttribute(points, i));
    try {
      for (let frame = 0; frame <= 40; frame++) {
        const t = frame / 40;
        body.rotation.y = t * Math.PI;
        posture.rotation.set(0.32 * t, -0.16 * t, 0.2 * t);
        const target = new Vector3(0.72 - 0.47 * t, 0.17 + 0.75 * t, 0.235 + 1.9 * t);
        const reachable = arm.limit(target, widthScale, new Vector3());
        arm.update(target, widthScale);
        const tip = vertex(points.count - 1);
        expect(tip.distanceTo(arm.mount.localToWorld(reachable))).toBeLessThan(1e-6);
        expect(tip.distanceTo(arm.tipWorld(new Vector3()))).toBeLessThan(1e-6);
        const root = vertex(0);
        const local = arm.mount.worldToLocal(root.clone());
        expect(local.distanceTo(new Vector3(0.34, 0.44, 0.276))).toBeLessThan(1e-6);
        expect(local.y).toBeLessThan(0.45);
        expect(local.x).toBeGreaterThan(0.29);
        expect(Math.hypot(local.x, local.z)).toBeLessThan(radiusAt(local.y));
        const span = fitted ? armSpan(root.distanceTo(tip) / widthScale) : ARM_LENGTH;
        let previous = root, length = 0;
        for (let row = 1; row < ARM_ROWS; row++) {
          const index = 1 + (row - 1) * ARM_SIDES;
          const a = vertex(index), b = vertex(index + ARM_SIDES / 2);
          const u = row / ARM_ROWS;
          const diameter = 0.192 + 0.036 * u * u * (3 - 2 * u);
          const widest = diameter * (1 + JOINT_FLARE * (1 - MathUtils.smoothstep(u * span, JOINT_START, JOINT_END)));
          const width = a.distanceTo(b) / widthScale;
          if (span * Math.min(u, 1 - u) < diameter / 2) expect(width).toBeLessThan(widest);
          else if (widest === diameter) expect(width).toBeCloseTo(diameter, 5);
          else {
            expect(width).toBeGreaterThan(diameter - 1e-5);
            expect(width).toBeLessThan(widest + 1e-5);
          }
          if (!fitted && row >= 5 && row <= ARM_ROWS - 5) expect(width).toBeCloseTo(diameter, 5);
          const center = a.lerp(b, 0.5);
          if (row === ARM_ROWS / 3)
            expect(arm.cuff.getWorldPosition(new Vector3()).distanceTo(center)).toBeLessThan(1e-6);
          if (row === ARM_ROWS / 2 && frame === 0)
            expect(center.distanceTo(root.clone().lerp(tip, 0.5)) / widthScale).toBeGreaterThan(fitted ? 0.1 : 0.15);
          length += previous.distanceTo(center);
          previous = center;
        }
        length += previous.distanceTo(tip);
        expect(Math.abs(length / widthScale - span)).toBeLessThan(0.002);
        if (frame === 0 && fitted) expect(span).toBeLessThan(ARM_LENGTH - 0.1);
        if (frame === 40) {
          expect(span).toBe(ARM_LENGTH);
          expect(tip.distanceTo(arm.mount.localToWorld(target))).toBeGreaterThan(widthScale);
        }
      }
    } finally {
      arm.mesh.geometry.dispose();
      material.dispose();
    }
  },
);

it("keeps a fitted hand held near the body short and lets it out as the hand moves away", () => {
  const rest = armSpan(0.37);
  expect(rest).toBeGreaterThan(0.37);
  expect(rest).toBeLessThan(0.45);
  expect(armSpan(0)).toBeGreaterThan(0.228);
  for (let chord = 0; chord < ARM_LENGTH; chord += 0.01) {
    expect(armSpan(chord)).toBeGreaterThan(chord);
    expect(armSpan(chord + 0.01)).toBeGreaterThanOrEqual(armSpan(chord));
    expect(armSpan(chord + 0.01) - armSpan(chord)).toBeLessThan(0.012);
  }
  expect(armSpan(ARM_LENGTH)).toBe(ARM_LENGTH);
});

it.each(["fixed", "fitted"] as const)("takes the length of %s arms from the hand alone, at the keyboard or away from it", (arms) => {
  const material = createJellySkin();
  const hand = createJellyHand(material, 1, "typing", arms === "fitted");
  const points = hand.mesh.geometry.getAttribute("position");
  const length = () => {
    let total = 0;
    const previous = new Vector3().fromBufferAttribute(points, 0), next = new Vector3();
    for (let row = 1; row < ARM_ROWS; row++) {
      const index = 1 + (row - 1) * ARM_SIDES;
      next.fromBufferAttribute(points, index).lerp(new Vector3().fromBufferAttribute(points, index + ARM_SIDES / 2), 0.5);
      total += previous.distanceTo(next);
      previous.copy(next);
    }
    return total + previous.distanceTo(next.fromBufferAttribute(points, points.count - 1));
  };
  try {
    for (const keys of [new Vector3(0.2, 0.3, 0.6), new Vector3(0.46, 0.16, 0.49), new Vector3(0.3, 0.5, 1.2)]) {
      const chord = hand.limit(keys, 1, new Vector3()).distanceTo(new Vector3(0.34, 0.44, 0.276));
      const expected = arms === "fitted" ? armSpan(chord) : ARM_LENGTH;
      for (const typing of [true, false, true]) {
        hand.update(keys, 1, typing);
        expect(Math.abs(length() - expected)).toBeLessThan(0.002);
      }
    }
  } finally {
    hand.mesh.geometry.dispose();
    material.dispose();
  }
});

it.each([[-1, "fixed"], [1, "fixed"], [-1, "fitted"], [1, "fitted"]] as const)(
  "keeps the elbow continuous as the palm crosses the skin on side %i with %s arms",
  (side, arms) => {
    const material = createJellySkin();
    const hand = createJellyHand(material, side, "crossing", arms === "fitted");
    const points = hand.mesh.geometry.getAttribute("position");
    const middle = 1 + (ARM_ROWS / 2 - 1) * ARM_SIDES;
    let prior: Vector3 | undefined;
    try {
      for (let frame = -25; frame <= 25; frame++) {
        const target = new Vector3(side * (radiusAt(0.46) + frame / 300), 0.46, 0);
        hand.update(target, 1);
        expect(hand.tipWorld(new Vector3()).distanceTo(target)).toBeLessThan(1e-6);
        const elbow = hand.mesh.localToWorld(new Vector3().fromBufferAttribute(points, middle)
          .lerp(new Vector3().fromBufferAttribute(points, middle + ARM_SIDES / 2), 0.5));
        if (arms === "fixed") expect(side * elbow.x).toBeGreaterThan(radiusAt(elbow.y));
        else {
          expect(side * elbow.x).toBeGreaterThan(0.34);
          expect(Math.hypot(elbow.x, elbow.z) - radiusAt(elbow.y)).toBeGreaterThan(-0.01);
        }
        if (prior) expect(prior.distanceTo(elbow)).toBeLessThan(0.012);
        prior = elbow;
      }
    } finally {
      hand.mesh.geometry.dispose();
      material.dispose();
    }
  },
);

it.each(["fixed", "fitted"] as const)(
  "widens only the buried root of %s arms around its own centre and shades it like the body there",
  (arms) => {
    const material = createJellySkin();
    const hand = createJellyHand(material, 1, "joint", arms === "fitted");
    const points = hand.mesh.geometry.getAttribute("position");
    const world = (i: number) => hand.mesh.localToWorld(new Vector3().fromBufferAttribute(points, i));
    try {
      hand.update(new Vector3(0.6, 0.3, 0.42), 1);
      const normals = hand.mesh.geometry.getAttribute("normal");
      const span = arms === "fitted" ? armSpan(world(points.count - 1).distanceTo(world(0))) : ARM_LENGTH;
      let buried = 0, widened = 0;
      for (let row = 1; row < ARM_ROWS; row++) {
        const u = row / ARM_ROWS, along = u * span;
        const start = 1 + (row - 1) * ARM_SIDES;
        const centre = new Vector3();
        for (let side = 0; side < ARM_SIDES; side++) centre.add(world(start + side));
        centre.divideScalar(ARM_SIDES);
        const diameter = 0.192 + 0.036 * u * u * (3 - 2 * u);
        for (let side = 0; side < ARM_SIDES; side++) {
          const point = world(start + side);
          expect(point.clone().lerp(world(start + (side + ARM_SIDES / 2) % ARM_SIDES), 0.5).distanceTo(centre)).toBeLessThan(1e-6);
          const clearance = Math.hypot(point.x, point.z) - radiusAt(point.y);
          const outward = new Vector3(point.x, 0, point.z).normalize();
          const facing = new Vector3().fromBufferAttribute(normals, start + side).transformDirection(hand.mesh.matrixWorld);
          if (along < JOINT_START && clearance < 0) {
            buried++;
            expect(facing.dot(outward)).toBeGreaterThan(0.9);
          }
          if ((along > JOINT_END || clearance > 0.14) && u < 0.6)
            expect(facing.dot(point.clone().sub(centre).normalize())).toBeGreaterThan(0.8);
        }
        const width = world(start).distanceTo(world(start + ARM_SIDES / 2));
        if (width > diameter + 1e-4) {
          widened++;
          expect(along).toBeLessThan(JOINT_END);
        }
      }
      expect(buried).toBeGreaterThan(ARM_SIDES / 2);
      expect(widened).toBeGreaterThan(0);
    } finally {
      hand.mesh.geometry.dispose();
      material.dispose();
    }
  },
);
