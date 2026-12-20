import * as T from "three";
import { RoundedBoxGeometry } from "three/addons/geometries/RoundedBoxGeometry.js";
import { OFFICE_FINISHES } from "./props/finishes";
import { PropGeometryCache } from "./props/recipe-adapter";

export type HolidaySkin = "default" | "christmas" | "halloween";

export class MoldyKit {
  private geometry = new Map<string, T.BufferGeometry>();
  private paint = new Map<string, T.MeshStandardMaterial>();
  readonly propGeometry = new PropGeometryCache();

  protected createPaint(color: string): T.MeshStandardMaterial {
    return new T.MeshStandardMaterial({ color, ...OFFICE_FINISHES.paint, map: null });
  }

  group(parent: T.Object3D, x = 0, y = 0, z = 0) {
    const group = new T.Group();
    parent.add(group);
    group.position.set(x, y, z);
    return group;
  }

  shape(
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
    if (!paint) this.paint.set(color, (paint = this.createPaint(color)));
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
    return this.shape(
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
    const mesh = this.shape(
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
    return this.shape(
      parent,
      `c/${top}/${bottom}/${height}`,
      () => new T.CylinderGeometry(top, bottom, height, 20),
      color,
      x,
      y,
      z,
    );
  }

  surface(key: string, create: () => T.MeshStandardMaterial) {
    const id = "surface:" + key;
    let material = this.paint.get(id);
    if (!material) this.paint.set(id, (material = create()));
    return material;
  }

  dispose() {
    for (const shape of this.geometry.values()) shape.dispose();
    const textures = new Set<T.Texture>();
    for (const paint of this.paint.values()) {
      for (const value of Object.values(paint))
        if (value instanceof T.Texture) textures.add(value);
      paint.dispose();
    }
    for (const texture of textures) texture.dispose();
    this.geometry.clear();
    this.propGeometry.dispose();

    this.paint.clear();
  }
}
