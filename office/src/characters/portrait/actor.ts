import * as T from "three";
import Moldy from "./reference.js";
import type { Expression } from "@moldy/room-client/appearance";
import { defaultLook } from "../moldy/model";

// Offscreen renderers follow the room's visibility and animation clock.
class OfficePortrait extends Moldy {
  _kick() {}
  _size() {
    const gl = this.gl!;
    gl.viewport(0, 0, gl.drawingBufferWidth, gl.drawingBufferHeight);
    return gl.drawingBufferWidth;
  }
}

export function createPortrait(parent: T.Group, id: string) {
  const look = defaultLook(id);
  const source = document.createElement("canvas");
  source.width = source.height = 192;
  const model = new OfficePortrait(source, {
    offscreen: true,
    follow: false,
    look: {
      tint: look.tint,
      top: "sprout",
      neck: look.bow ? "bowtie" : "none",
    },
  });
  if (!model.gl) {
    model.destroy();
    throw new Error("Portrait WebGL2 initialization failed");
  }
  model.externalCamera = true;
  model.officeCamera[0] = 1;
  const frame = document.createElement("canvas");
  frame.width = frame.height = source.width;
  const ctx = frame.getContext("2d")!;
  const texture = new T.CanvasTexture(frame);
  texture.colorSpace = T.SRGBColorSpace;
  texture.generateMipmaps = false;
  texture.minFilter = T.LinearFilter;
  const geometry = new T.PlaneGeometry(1.9, 1.9);
  const material = new T.MeshBasicMaterial({
    map: texture,
    transparent: true,
    alphaTest: 0.04,
    toneMapped: false,
  });
  const plane = new T.Mesh(geometry, material);
  plane.position.y = 0.72;
  const root = new T.Group();
  root.userData.employeeId = id;
  const posture = new T.Group();
  root.add(posture);
  posture.add(plane);
  parent.add(root);
  // A restored WebGL context has lost the program and textures created by the portrait.
  const gl = model.gl;
  let lost = false;
  function onContextLost() {
    lost = true;
  }
  source.addEventListener("webglcontextlost", onContextLost);
  const direction = new T.Vector3();
  const inverseFacing = new T.Quaternion();
  const hits: T.Intersection[] = [];
  plane.raycast = function (raycaster, result) {
    hits.length = 0;
    T.Mesh.prototype.raycast.call(plane, raycaster, hits);
    for (const hit of hits) {
      if (!hit.uv) continue;
      const x = Math.min(frame.width - 1, Math.floor(hit.uv.x * frame.width));
      const y = Math.min(
        frame.height - 1,
        Math.floor((1 - hit.uv.y) * frame.height),
      );
      if (ctx.getImageData(x, y, 1, 1).data[3] >= material.alphaTest * 255)
        result.push(hit);
    }
  };
  return {
    root,
    setExpression(value: Expression) {
      model.setExpr(value);
    },
    setLeisurePose(pitch: number, roll: number, bob: number, yaw: number) {
      posture.position.y = bob;
      posture.rotation.set(pitch, yaw, roll, "YXZ");
    },
    contextIntact: () => !lost && !gl.isContextLost(),
    update(elapsed: number, camera: T.Camera) {
      inverseFacing.copy(root.quaternion).invert();
      direction.copy(camera.position).sub(root.position);
      direction.y -= plane.position.y * root.scale.y;
      direction.applyQuaternion(inverseFacing);
      const horizontal = Math.max(0.001, Math.hypot(direction.x, direction.z));
      model.orbitXZ[0] = direction.x / horizontal;
      model.orbitXZ[1] = direction.z / horizontal;
      model.officeCamera[1] =
        (16 * direction.y) / horizontal - 1.42 + model.officeCamera[2];
      model._frame(model.t0 + elapsed * 1000);
      ctx.clearRect(0, 0, frame.width, frame.height);
      ctx.drawImage(source, 0, 0);
      texture.needsUpdate = true;
      plane.quaternion.multiplyQuaternions(inverseFacing, camera.quaternion);
    },
    dispose() {
      source.removeEventListener("webglcontextlost", onContextLost);
      model.destroy();
      texture.dispose();
      material.dispose();
      geometry.dispose();
      root.removeFromParent();
    },
  };
}
