import * as T from "three";
import type { MoldyCharacter } from "./scene";

export const AVATAR_FRAMING = {
  topMargin: 0.06,
  mouthAboveCenter: 0,
  minHalfHeight: 0.8,
} as const;

export const AVATAR_VIEW = {
  camera: [0.5, 1.98, 4.2],
  target: [0, 1.32, 0],
} as const;

const corner = new T.Vector3();
const box = new T.Box3();
const mouthPoint = new T.Vector3();
const target = new T.Vector3();

export function aimAvatarCamera(character: MoldyCharacter, camera: T.OrthographicCamera) {
  target.set(...AVATAR_VIEW.target);
  camera.position.set(...AVATAR_VIEW.camera);
  camera.lookAt(target);
  character.root.updateMatrixWorld(true);
  const up = new T.Vector3(0, 1, 0).applyQuaternion(camera.quaternion);
  let top = -Infinity;
  character.root.traverseVisible((object) => {
    const mesh = object as T.Mesh;
    if (!mesh.isMesh || !mesh.geometry) return;
    if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
    box.copy(mesh.geometry.boundingBox!).applyMatrix4(mesh.matrixWorld);
    for (let index = 0; index < 8; index++) {
      corner.set(
        index & 1 ? box.max.x : box.min.x,
        index & 2 ? box.max.y : box.min.y,
        index & 4 ? box.max.z : box.min.z,
      );
      top = Math.max(top, corner.dot(up));
    }
  });
  const mouth = character.mouthPoint(mouthPoint).dot(up);
  const scale = character.root.scale.y / 1.32;
  const { topMargin, mouthAboveCenter, minHalfHeight } = AVATAR_FRAMING;
  const halfHeight = Math.max(minHalfHeight * scale, (top - mouth) / (1 - topMargin - mouthAboveCenter));
  const center = top - (1 - topMargin) * halfHeight;
  camera.position.addScaledVector(up, center - target.dot(up));
  camera.left = -halfHeight;
  camera.right = halfHeight;
  camera.top = halfHeight;
  camera.bottom = -halfHeight;
  camera.updateProjectionMatrix();
}
