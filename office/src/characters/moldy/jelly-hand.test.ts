import { Group, Vector3 } from "three";
import { expect, it } from "vitest";
import { ARM_ROWS, ARM_SIDES, createJellyHand, createJellySkin } from "./jelly-hand";
import { radiusAt } from "./surface";
import { bodyDimensions } from "./shape";

it.each(["normal", "tall", "mini", "chubby"] as const)(
  "bends from the chest with constant arc length and thickness on a %s body",
  (shape) => {
    const material = createJellySkin();
    const arm = createJellyHand(material, 1, "employee");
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
        let previous = root, length = 0;
        for (let row = 1; row < ARM_ROWS; row++) {
          const index = 1 + (row - 1) * ARM_SIDES;
          const a = vertex(index), b = vertex(index + ARM_SIDES / 2);
          if (row >= 5 && row <= ARM_ROWS - 5) {
            const u = row / ARM_ROWS;
            const diameter = 0.192 + 0.036 * u * u * (3 - 2 * u);
            expect(a.distanceTo(b) / widthScale).toBeCloseTo(diameter, 5);
          }
          const center = a.lerp(b, 0.5);
          if (row === ARM_ROWS / 3)
            expect(arm.cuff.getWorldPosition(new Vector3()).distanceTo(center)).toBeLessThan(1e-6);
          if (row === ARM_ROWS / 2 && frame === 0)
            expect(center.distanceTo(root.clone().lerp(tip, 0.5)) / widthScale).toBeGreaterThan(0.15);
          length += previous.distanceTo(center);
          previous = center;
        }
        length += previous.distanceTo(tip);
        // The polygon through the centers slightly underestimates the true arc.
        expect(Math.abs(length / widthScale - 0.70)).toBeLessThan(0.002);
        if (frame === 40) expect(tip.distanceTo(arm.mount.localToWorld(target))).toBeGreaterThan(widthScale);
      }
    } finally {
      arm.mesh.geometry.dispose();
      material.dispose();
    }
  },
);

it.each([-1, 1])("keeps the elbow outside and continuous as the palm crosses the skin on side %i", (side) => {
  const material = createJellySkin();
  const hand = createJellyHand(material, side, "crossing");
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
      expect(side * elbow.x).toBeGreaterThan(radiusAt(elbow.y));
      if (prior) expect(prior.distanceTo(elbow)).toBeLessThan(0.012);
      prior = elbow;
    }
  } finally {
    hand.mesh.geometry.dispose();
    material.dispose();
  }
});
