import * as T from "three";
import { timberGrain } from "./interior";
import { RoundedBoxGeometry } from "three/addons/geometries/RoundedBoxGeometry.js";

/** Geometry and paint belong to one mounted room. Dimensions are in world units. */
export class ModelKit {
  private grain?: T.CanvasTexture;
  private geometry = new Map<string, T.BufferGeometry>();
  private paint = new Map<string, T.MeshStandardMaterial>();

  group(parent: T.Object3D, x = 0, y = 0, z = 0) {
    const group = new T.Group();
    parent.add(group);
    group.position.set(x, y, z);
    return group;
  }

  private mesh(
    parent: T.Object3D,
    key: string,
    create: () => T.BufferGeometry,
    color: string,
    x: number,
    y: number,
    z: number,
  ) {
    let geometry = this.geometry.get(key);
    if (!geometry) this.geometry.set(key, (geometry = create()));
    let paint = this.paint.get(color);
    if (!paint) {
      const timber = [
        "#b97842",
        "#e2aa6d",
        "#815631",
        "#ad845b",
        "#90613e",
      ].includes(color);
      if (timber) this.grain ??= timberGrain();
      this.paint.set(
        color,
        (paint = new T.MeshStandardMaterial({
          color,
          roughness: timber ? 0.58 : 0.78,
          map: timber ? this.grain : null,
        })),
      );
    }
    const mesh = new T.Mesh(geometry, paint);
    mesh.position.set(x, y, z);
    mesh.castShadow = mesh.receiveShadow = true;
    parent.add(mesh);
    return mesh;
  }

  box(
    parent: T.Object3D,
    color: string,
    w: number,
    h: number,
    d: number,
    x: number,
    y: number,
    z: number,
    radius = 0.045,
  ) {
    return this.mesh(
      parent,
      [w, h, d, radius].join("/"),
      () =>
        radius
          ? new RoundedBoxGeometry(w, h, d, 2, radius)
          : new T.BoxGeometry(w, h, d),
      color,
      x,
      y,
      z,
    );
  }

  oval(
    parent: T.Object3D,
    color: string,
    w: number,
    h: number,
    d: number,
    x: number,
    y: number,
    z: number,
  ) {
    const mesh = this.mesh(
      parent,
      "oval",
      () => new T.SphereGeometry(1, 20, 14),
      color,
      x,
      y,
      z,
    );
    mesh.scale.set(w, h, d);
    return mesh;
  }

  cylinder(
    parent: T.Object3D,
    color: string,
    top: number,
    bottom: number,
    height: number,
    x: number,
    y: number,
    z: number,
  ) {
    return this.mesh(
      parent,
      `c/${top}/${bottom}/${height}`,
      () => new T.CylinderGeometry(top, bottom, height, 20),
      color,
      x,
      y,
      z,
    );
  }

  dispose() {
    for (const shape of this.geometry.values()) shape.dispose();
    for (const paint of this.paint.values()) paint.dispose();
    this.geometry.clear();
    this.grain?.dispose();
    this.paint.clear();
  }
}
