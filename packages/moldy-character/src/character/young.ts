import * as T from "three";
import type { createJellyHand } from "./jelly-hand";
import { cheekWidth, eyeHeight, faceDrop, mouthHeight, radiusAt } from "./surface";

function widthAt(y: number) {
  return 1 + (cheekWidth - 1) * T.MathUtils.smoothstep(y, 0.1, 0.48);
}

function roundCheeks(source: T.BufferGeometry) {
  const geometry = source.clone();
  const positions = geometry.getAttribute("position");
  const normals = geometry.getAttribute("normal");
  const normal = new T.Vector3();
  for (let i = 0; i < positions.count; i++) {
    const y = positions.getY(i);
    const x = positions.getX(i);
    const scale = widthAt(y);
    const slope = (widthAt(y + 0.001) - widthAt(y - 0.001)) / 0.002;
    positions.setX(i, x * scale);
    normal.fromBufferAttribute(normals, i);
    normal.x /= scale;
    normal.y -= normal.x * x * slope;
    normal.normalize();
    normals.setXYZ(i, normal.x, normal.y, normal.z);
  }
  geometry.computeBoundingBox();
  geometry.computeBoundingSphere();
  return geometry;
}

export function createYouth(
  mesh: T.Mesh,
  hands: readonly ReturnType<typeof createJellyHand>[],
  body: T.Group,
) {
  const adult = mesh.geometry;
  const face = body.getObjectByName("wardrobe-face")!;
  const head = body.getObjectByName("wardrobe-head")!;
  const neck = body.getObjectByName("wardrobe-neck")!;
  let child: T.BufferGeometry | undefined;
  let on = false;
  function set(next: boolean) {
    if (on === next) return false;
    on = next;
    mesh.geometry = on ? (child ??= roundCheeks(adult)) : adult;
    for (const arm of hands) arm.setYoung(on);
    head.scale.x = on ? cheekWidth : 1;
    neck.scale.x = on ? widthAt(0.33) : 1;
    face.scale.x = face.scale.y = on ? cheekWidth : 1;
    face.position.y = on ? eyeHeight * (1 - face.scale.y) - faceDrop : 0;
    face.position.z = on ? radiusAt(eyeHeight - faceDrop) - radiusAt(eyeHeight) : 0;
    return true;
  }
  return {
    get on() {
      return on;
    },
    set,
    mouthPoint(out: T.Vector3) {
      const y = on ? mouthHeight - faceDrop : mouthHeight;
      return out.set(0, y, radiusAt(y));
    },
    dispose() {
      set(false);
      child?.dispose();
      child = undefined;
    },
  };
}
