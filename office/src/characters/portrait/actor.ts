import * as T from "three";
import Moldy from "./reference.js";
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
  root.add(plane);
  parent.add(root);
  const direction = new T.Vector3();
  return {
    root,
    update(elapsed: number, camera: T.Camera) {
      direction.copy(camera.position).sub(root.position).normalize();
      model.orbitXZ[0] = direction.x;
      model.orbitXZ[1] = direction.z;
      model.officeCamera[1] = 16 * direction.y - 1.42 + model.officeCamera[2];
      model._frame(model.t0 + elapsed * 1000);
      ctx.clearRect(0, 0, frame.width, frame.height);
      ctx.drawImage(source, 0, 0);
      texture.needsUpdate = true;
      plane.quaternion.copy(camera.quaternion);
    },
    dispose() {
      model.destroy();
      texture.dispose();
      material.dispose();
      geometry.dispose();
      root.removeFromParent();
    },
  };
}
