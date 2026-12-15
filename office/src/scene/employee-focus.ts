import { Mesh, Object3D, Raycaster, Vector3 } from "three";
import type { createEmployee } from "../characters/moldy/model";

// Only evaluate on an explicit focus request. The ordinary orbit camera is
// never driven by the visibility score.
export function employeeFocus(
  actor: ReturnType<typeof createEmployee>, room: Object3D, aspect: number, resting = false,
) {
  room.updateWorldMatrix(true, true);
  const eye = (x: number) => actor.bodyPoint(new Vector3(x, 0.60, 0.44));
  const left = eye(-0.2), right = eye(0.2);
  const target = left.clone().lerp(right, 0.5);
  target.y -= 0.055;
  const samples = [left, right, actor.mouthPoint(new Vector3()),
    actor.handPoint("left", new Vector3()), actor.handPoint("right", new Vector3())];
  const obstacles: Mesh[] = [];
  function visit(node: Object3D) {
    if (node === actor.root || !node.visible || node.userData.officeDecoration) return;
    if (node instanceof Mesh && !node.material.transparent) obstacles.push(node);
    node.children.forEach(visit);
  }
  visit(room);
  const ray = new Raycaster();
  const hits: ReturnType<Raycaster["intersectObjects"]> = [];
  const origin = new Vector3();
  const scale = Math.max(1, 1 / aspect);
  let best = -Infinity;
  const direction = new Vector3();
  const angles = resting
    ? [[3.5, 1.86, 4.2], [3.95, 2.08, 3.58], [4.35, 2.3, 3.05], [4.5, 2.5, 2.7],
       [3.15, 3.8, 3.6], [-3.9, 3.6, 2.3], [4.8, 2.2, 1.82]]
    : [[2.55, 1.75, 4.85], [3.15, 2.45, 4.35], [1.9, 2.95, 4.7],
    [-2.5, 2.15, 4.7], [-3.25, 2.6, 4.18], [0.9, 3.45, 4.65], [0, 3.7, 4.4]];
  for (const [x, y, z] of angles) {
    const offset = new Vector3(x, y, z).applyQuaternion(actor.root.quaternion);
    origin.copy(target).addScaledVector(offset, scale);
    let score = 0;
    for (const [i, point] of samples.entries()) {
      hits.length = 0;
      ray.ray.origin.copy(origin);
      ray.ray.direction.subVectors(point, origin);
      ray.far = ray.ray.direction.length() - 0.035;
      ray.ray.direction.normalize();
      if (!obstacles.some((mesh) => {
        mesh.raycast(ray, hits);
        return hits.length > 0;
      })) score += [8, 8, 4, 1, 1][i];
    }
    if (score > best) {
      best = score;
      direction.copy(offset);
    }
    if (score === 22) break;
  }
  return { target, direction };
}
