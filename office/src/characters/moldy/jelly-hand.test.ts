import { Group, Vector3 } from "three";
import { expect, it } from "vitest";
import { createJellyHand, createJellySkin } from "./jelly-hand";

it("keeps the same world-space arm length at rest, at contact and beyond reach", () => {
  const material = createJellySkin();
  const arm = createJellyHand(material, 1, "test");
  const body = new Group();
  const posture = new Group();
  body.scale.set(1.1, 1.5, 1.1);
  body.add(posture);
  posture.add(arm.mesh);
  const positions = arm.mesh.geometry.getAttribute("position");
  function length() {
    const point = new Vector3();
    const prior = arm.mesh.localToWorld(new Vector3().fromBufferAttribute(positions, 0));
    let result = 0;
    for (let index = 1; index < positions.count; index += 20) {
      const samples = Math.min(positions.count - index, 20);
      const center = new Vector3();
      for (let j = 0; j < samples; j++)
        center.add(point.fromBufferAttribute(positions, index + j));
      arm.mesh.localToWorld(center.divideScalar(samples));
      result += prior.distanceTo(center);
      prior.copy(center);
    }
    return result;
  }

  arm.update(new Vector3(0.56, 0.24, 0.19), 0, false, body.scale.x);
  const rest = length();
  posture.rotation.x = 0.18;
  const cup = new Vector3(0.42, 0.46, 0.64);
  arm.update(cup, 0.55, false, body.scale.x);
  expect(length()).toBeCloseTo(rest, 2);
  expect(new Vector3().fromBufferAttribute(positions, positions.count - 1).distanceTo(cup))
    .toBeLessThan(0.0001);
  body.rotation.y = Math.PI / 3;
  arm.update(new Vector3(0.8, 0.8, 3), 0.55, true, body.scale.x);
  expect(length()).toBeCloseTo(rest, 2);
  const shoulder = arm.mesh.localToWorld(new Vector3().fromBufferAttribute(positions, 0));
  const wrist = arm.mesh.localToWorld(new Vector3().fromBufferAttribute(positions, positions.count - 1));
  // A fixed arc can still look like a long straight tube when pulled taut.
  expect(shoulder.distanceTo(wrist) / body.scale.x).toBeLessThan(0.72);
  arm.mesh.geometry.dispose();
  material.dispose();
});
