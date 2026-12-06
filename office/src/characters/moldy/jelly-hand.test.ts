import { Group, Vector3 } from "three";
import { expect, it } from "vitest";
import { createJellyHand, createJellySkin } from "./jelly-hand";
import { bodyDimensions } from "./shape";

it.each(["normal", "tall", "mini", "chubby"] as const)(
  "keeps the rendered mitten's length and girth fixed on a %s body throughout a reach",
  (shape) => {
    const material = createJellySkin();
    const arm = createJellyHand(material, 1, "employee");
    const body = new Group(), posture = new Group();
    const { widthScale, heightScale } = bodyDimensions(shape);
    body.scale.set(widthScale, heightScale, widthScale);
    body.add(posture);
    posture.add(arm.mount);
    const points = arm.mesh.geometry.getAttribute("position");
    const original = points.array.slice();
    const worldVertex = (i: number) =>
      arm.mesh.localToWorld(new Vector3().fromBufferAttribute(points, i));
    let restWidth = 0;
    for (let frame = 0; frame <= 30; frame++) {
      const t = frame / 30;
      body.rotation.y = t * Math.PI;
      posture.rotation.set(0.32 * t, -0.16 * t, 0.2 * t);
      const target = new Vector3(0.60, 0.24 + 0.9 * t, 0.19 + 2 * t);
      const reachable = arm.limit(target, widthScale, new Vector3());
      arm.update(target, widthScale);
      const wrist = worldVertex(points.count - 1);
      expect(wrist.distanceTo(arm.mount.localToWorld(reachable))).toBeLessThan(1e-6);
      expect(wrist.distanceTo(worldVertex(0)) / widthScale).toBeCloseTo(0.39, 5);
      // Two opposite equator vertices measure the silhouette across the palm.
      const middle = 8 * 25;
      const girth = worldVertex(middle).distanceTo(worldVertex(middle + 12));
      if (frame === 0) restWidth = girth;
      expect(girth).toBeCloseTo(restWidth, 6);
      if (frame === 30) expect(wrist.distanceTo(arm.mount.localToWorld(target))).toBeGreaterThan(widthScale);
    }
    expect(points.array).toEqual(original);
    arm.mesh.geometry.dispose();
    material.dispose();
  },
);
