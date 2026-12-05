import type { Object3D } from "three";
import type { ModelKit } from "./model";

export type ReadingKind = "read" | "magazine";
export const closedCoverAngle = Math.PI / 2;

/** One binding and a pair of hinged covers stay with the publication from its dock to a reader. */
export function readingVolume(
  k: ModelKit,
  root: Object3D,
  kind: ReadingKind,
  width: number,
  depth: number,
  cover: string,
  index: number,
) {
  const magazine = kind === "magazine";
  const thickness = magazine ? 0.009 : 0.054;
  const baseName = magazine ? "leisure-magazine" : "leisure-book";
  root.name = index === 0 ? baseName : baseName + "-" + (index + 1);
  root.userData.readingKind = kind;
  // A rounded spine joins the covers even when the book opens completely.
  k.box(root, cover, 2 * thickness + 0.032, 0.035, depth, 0, -0.011, 0, 0.016);
  k.box(
    root,
    "#ebdfc2",
    2 * thickness + 0.016,
    thickness,
    depth - 0.028,
    0,
    thickness / 2,
    0,
    0.012,
  );
  const hinges = [-1, 1].map((side) => {
    const hinge = k.group(root, side * thickness, 0, 0);
    hinge.name = side < 0 ? "left-cover" : "right-cover";
    const x = (side * width) / 2;
    k.box(hinge, cover, width, 0.019, depth, x, -0.013, 0, 0.006);
    k.box(
      hinge,
      "#f5e9cc",
      width - 0.022,
      thickness,
      depth - 0.028,
      x,
      thickness / 2,
      0,
      0.008,
    );
    for (const z of [-0.14, -0.075, -0.01, 0.11])
      k.box(
        hinge,
        "#b5a388",
        width * (z > 0 ? 0.4 : 0.63),
        0.003,
        0.011,
        x,
        thickness + 0.002,
        z,
      );
    k.box(
      hinge,
      "#d9b977",
      width * 0.46,
      0.005,
      depth * 0.1,
      x,
      -0.025,
      -depth * 0.23,
    );
    const grip = k.group(hinge, side * width * 0.79, -0.019, depth * 0.28);
    grip.name = side < 0 ? "left-grip" : "right-grip";
    hinge.rotation.z = side * closedCoverAngle;
    return hinge;
  });
  const turn = k.group(root, 0, thickness * 1.25, 0);
  turn.name = "turning-page";
  turn.rotation.z = closedCoverAngle;
  const leaf = k.box(
    turn,
    "#fff4da",
    width - 0.036,
    0.005,
    depth - 0.04,
    width / 2,
    0,
    0,
  );
  leaf.castShadow = false;
  k.box(
    turn,
    magazine ? "#91a584" : "#bfad93",
    width * 0.6,
    0.003,
    magazine ? 0.125 : 0.013,
    width / 2,
    0.005,
    -0.06,
  ).castShadow = false;
  return { root, left: hinges[0], right: hinges[1], turn };
}
