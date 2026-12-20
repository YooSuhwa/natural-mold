import type * as T from "three";

export type HolidaySkin = "default" | "christmas" | "halloween";

export interface MoldyKit {
  group(parent: T.Object3D, x?: number, y?: number, z?: number): T.Group;
  shape(
    parent: T.Object3D,
    key: string,
    create: () => T.BufferGeometry,
    color: string,
    x: number,
    y: number,
    z: number,
  ): T.Mesh;
  box(
    parent: T.Object3D,
    color: string,
    w: number,
    h: number,
    d: number,
    x: number,
    y: number,
    z: number,
    radius?: number,
  ): T.Mesh;
  oval(
    parent: T.Object3D,
    color: string,
    w: number,
    h: number,
    d: number,
    x: number,
    y: number,
    z: number,
  ): T.Mesh;
  cylinder(
    parent: T.Object3D,
    color: string,
    top: number,
    bottom: number,
    height: number,
    x: number,
    y: number,
    z: number,
  ): T.Mesh;
  surface(key: string, create: () => T.MeshStandardMaterial): T.MeshStandardMaterial;
}
