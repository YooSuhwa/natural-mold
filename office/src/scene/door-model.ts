import {
  DoubleSide,
  ExtrudeGeometry,
  Group,
  MeshStandardMaterial,
  Path,
  Shape,
  ShapeGeometry,
  Vector3,
  CatmullRomCurve3,
  TubeGeometry,
} from "three";
import type { ModelKit } from "./model";

const leafWidth = 0.88;
const leafHeight = 2.39;
const openTravel = 0.97;
const brass = "#b89453";

function glazingOutline(path: Path, sill: number) {
  const side = leafWidth / 2 - 0.065;
  const top = leafHeight - 0.085;
  const shoulder = 0.105;
  path.moveTo(-side, sill);
  path.lineTo(side, sill);
  path.lineTo(side, top - shoulder);
  path.quadraticCurveTo(side, top, side - shoulder, top);
  path.lineTo(-side + shoulder, top);
  path.quadraticCurveTo(-side, top, -side, top - shoulder);
  path.closePath();
}

/** One continuous moulded sash encloses the pane, including its curved upper corners. */
function sash(sill: number) {
  const outline = new Shape();
  const side = leafWidth / 2 - 0.008;
  outline.moveTo(-side, 0);
  outline.lineTo(-side, leafHeight);
  outline.lineTo(side, leafHeight);
  outline.lineTo(side, 0);
  outline.closePath();
  const opening = new Path();
  glazingOutline(opening, sill);
  outline.holes.push(opening);
  return new ExtrudeGeometry(outline, {
    depth: 0.067,
    bevelEnabled: true,
    bevelSegments: 2,
    bevelSize: 0.007,
    bevelThickness: 0.007,
    curveSegments: 6,
  });
}

function pull() {
  const curve = new CatmullRomCurve3(
    [
      [0, -0.14, 0],
      [0, -0.14, 0.046],
      [0, -0.111, 0.077],
      [0, 0.111, 0.077],
      [0, 0.14, 0.046],
      [0, 0.14, 0],
    ].map(([x, y, z]) => new Vector3(x, y, z)),
  );
  return new TubeGeometry(curve, 16, 0.023, 8, false);
}

export function officeDoor(
  k: ModelKit,
  anchor: Group,
  kind: "entrance" | "greenhouse",
) {
  const timber = kind === "entrance";
  const finish = timber ? "#90613e" : "#538577";
  const sill = timber ? 0.35 : 0.19;
  const glass = k.surface(
    "sliding-door-glass",
    () =>
      new MeshStandardMaterial({
        color: "#b9ddd6",
        transparent: true,
        opacity: 0.24,
        roughness: 0.19,
        depthWrite: false,
        side: DoubleSide,
      }),
  );

  // Rails face the room so both leaves retract in front of the fixed wall.
  k.box(anchor, "#735d45", 3.77, 0.066, 0.089, 0, 2.55, 0.238, 0.02);
  k.box(anchor, brass, 3.75, 0.02, 0.018, 0, 2.575, 0.289, 0.007);
  k.box(anchor, brass, 1.78, 0.009, 0.047, 0, 0.079, 0.155, 0.003);

  const leaves = [-1, 1].map((side) => {
    const leaf = k.group(anchor, (side * leafWidth) / 2, 0.089, 0.215);
    leaf.name = kind + "-door-leaf";
    k.shape(leaf, kind + "-door-sash", () => sash(sill), finish, 0, 0, 0);
    const pane = k.shape(
      leaf,
      kind + "-door-pane",
      () => {
        const shape = new Shape();
        glazingOutline(shape, sill - 0.003);
        return new ShapeGeometry(shape, 6);
      },
      "#b9ddd6",
      0,
      0,
      0.032,
    );
    pane.material = glass;
    pane.castShadow = false;
    pane.receiveShadow = false;
    const seamX = -side * 0.313;
    for (const face of [-1, 1]) {
      const faceZ = face > 0 ? 0.076 : -0.009;
      const grip = k.shape(
        leaf,
        "sliding-door-pull",
        pull,
        brass,
        seamX,
        1.05,
        faceZ,
      );
      if (face < 0) grip.rotation.y = Math.PI;
    }
    if (timber) {
      k.box(leaf, brass, 0.7, 0.135, 0.014, 0, 0.12, 0.079, 0.006);
    } else {
      k.box(
        leaf,
        finish,
        leafWidth - 0.09,
        0.027,
        0.045,
        0,
        1.84,
        0.046,
        0.007,
      );
    }
    return leaf;
  });

  return {
    setOpen(fraction: number) {
      const offset =
        leafWidth / 2 + openTravel * Math.min(1, Math.max(0, fraction));
      leaves[0].position.x = -offset;
      leaves[1].position.x = offset;
    },
  };
}
