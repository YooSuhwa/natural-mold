import * as T from "three";
import type { MoldyKit } from "../kit";

export function fingerHeart(kit: MoldyKit, body: T.Group, material: T.Material) {
  const group = kit.group(body);
  group.name = "finger-heart";
  const geometry = new T.SphereGeometry(1, 16, 12);
  const fingers = [-1, 1].map((side) => {
    const mesh = new T.Mesh(geometry, material);
    mesh.position.set(side * 0.014, 0.038, side * 0.024);
    mesh.scale.set(0.032, 0.082, 0.032);
    group.add(mesh);
    return mesh;
  });
  const shape = new T.Shape();
  shape.moveTo(0, 0);
  shape.bezierCurveTo(-0.18, 0.11, -0.064, 0.167, 0, 0.106);
  shape.bezierCurveTo(0.064, 0.167, 0.18, 0.11, 0, 0);
  const heart = kit.shape(group, "finger-heart", () => new T.ExtrudeGeometry(shape, {
    depth: 0.014, bevelSize: 0.006, bevelThickness: 0.006, bevelSegments: 2,
  }), "#f35171", 0, 0.16, 0.018);
  return {
    dispose() { geometry.dispose(); },
    hide() { group.visible = false; },
    show(point: T.Vector3, side: number, pinch: number) {
      group.visible = true;
      group.position.copy(point);
      group.scale.set(side * pinch, pinch, pinch);
      fingers[0].rotation.z = -0.32 - pinch * 0.34;
      fingers[1].rotation.z = 0.22 + pinch * 0.18;
      heart.scale.setScalar(pinch);
    },
  };
}
