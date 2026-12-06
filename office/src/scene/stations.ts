import { loungeSeating, loungeTable } from "./upholstery";
import {
  CanvasTexture,
  LatheGeometry,
  MathUtils,
  RingGeometry,
  Vector2,
  type Vector3,
  MeshStandardMaterial,
  PlaneGeometry,
  SphereGeometry,
  SRGBColorSpace,
  type Group,
} from "three";
import type { roomFinishes } from "./finishes";
import { ModelKit } from "./model";
import { fixture } from "./fixtures";
import { honey, oak, plant, table, chair } from "./furniture";
import { books, deskLamp, drawers, letterTray } from "./office-props";
import { boardNotes } from "./equipment";
import { meetingTabletop } from "./meeting-furniture";

type Finishes = ReturnType<typeof roomFinishes>;
export { receptionDesk } from "./post-counter";

export function approvalDesk(k: ModelKit, approvals: Group) {
  approvals.name = "approval-desk";
  table(k, approvals, 4.1, 1.65);
  for (const x of [-1.48, 1.48])
    drawers(k, k.group(approvals, x, 0.08, 0), 0.83, 1.29, 0.94, 3);
  const blotter = k.box(approvals, "#41675a", 1.82, 0.025, 0.97, 0.39, 1.22, 0);
  blotter.rotation.y = -0.035;
  deskLamp(k, k.group(approvals, -1.58, 1.21, -0.24));
  letterTray(k, k.group(approvals, 1.55, 1.21, -0.05));
  books(k, k.group(approvals, -1.21, 1.21, 0.23), 4);
  const approvalSeat = k.group(approvals, 0, 0, 1.16);
  approvalSeat.rotation.y = Math.PI;
  chair(k, approvalSeat, "#ad845b");
  k.box(approvals, "#f6edda", 0.8, 0.05, 0.58, 0.9, 1.23, 0);
  for (const z of [-0.14, -0.04, 0.06])
    k.box(approvals, "#a39f91", 0.48, 0.006, 0.015, 0.9, 1.256, z, 0);
  const seal = k.group(approvals, 0, 1.24, 0);
  k.cylinder(seal, "#a65044", 0.154, 0.182, 0.065, 0, 0.033, 0);
  k.cylinder(seal, "#815631", 0.086, 0.105, 0.175, 0, 0.136, 0);
  k.oval(seal, "#ab5844", 0.139, 0.094, 0.139, 0, 0.232, 0);
  const print = k.shape(approvals, "approved-wax-print", () => new RingGeometry(0.09, 0.12, 28),
    "#ad5144", 0.8, 1.258, 0.163);
  print.rotation.x = -Math.PI / 2;
  print.castShadow = false;
  print.visible = false;
  k.box(approvals, "#6d4b42", 0.36, 0.079, 0.32, 0.1, 1.244, 0.282, 0.041);
  k.box(approvals, "#9b4b49", 0.299, 0.012, 0.259, 0.1, 1.285, 0.282, 0.021);
  const desk = fixture(
    approvals,
    [
      [0, 0, 4.1, 1.65],
      [0, 1.16, 1.02, 0.9],
    ],
    {
      approach: [0, 0, -1.75],
      seat: [0, 0.68, 1.16],
      paper: [0.9, 1.27, 0],
      stamp: [0, 1.48, 0],
    },
  );
  return {
    ...desk,
    stamp(seconds: number, reduced: boolean) {
      const contact = 0.52;
      print.visible = seconds < 3.2 && (seconds >= contact || reduced);
      if (reduced || seconds >= 1.02) {
        seal.position.set(0, 1.24, 0);
        return print.visible;
      }
      const progress = seconds < contact
        ? MathUtils.smoothstep(seconds, 0, contact)
        : 1 - MathUtils.smoothstep(seconds, contact + 0.12, 1.02);
      seal.position.set(0.8 * progress, 1.24 + 0.016 * progress + 0.39 * Math.sin(progress * Math.PI), 0.163 * progress);
      return print.visible;
    },
  };
}

export function meetingTable(k: ModelKit, meeting: Group) {
  meetingTabletop(k, meeting);
  for (const x of [-1.4, 1.4])
    for (const z of [-0.42, 0.42])
      k.cylinder(meeting, oak, 0.09, 0.065, 1.06, x, 0.53, z).rotation.z =
        -x * 0.07;

  const chairs: [number, number, number, number][] = [];
  for (const x of [-1.25, 1.25])
    for (const z of [-1.85, 1.85]) {
      chairs.push([x, z, 1.02, 0.9]);
      const seat = k.group(meeting, x, 0, z);
      seat.rotation.y = z > 0 ? Math.PI : 0;
      chair(k, seat, "#a0a56c");
    }
  for (const [x, z, angle] of [
    [-0.64, 0.36, -0.17],
    [1.43, 0.21, 0.08],
  ]) {
    const notebook = k.group(meeting, x, 1.22, z);
    notebook.rotation.y = angle;
    k.box(notebook, "#9b7560", 0.65, 0.065, 0.45, 0, 0, 0);
    k.box(notebook, "#f5e9c9", 0.62, 0.025, 0.42, 0, 0.045, 0);
    k.box(notebook, "#648b83", 0.41, 0.012, 0.045, 0, 0.061, -0.09);
  }
  return fixture(meeting, [[0, 0, 4.6, 1.9], ...chairs], {
    questionSeat: [1.25, 0.68, 1.85],
    approach: [2.72, 0, 1.85],
  });
}

export function whiteboard(k: ModelKit, board: Group) {
  for (const x of [-1.85, 1.85]) k.box(board, oak, 0.13, 2.3, 0.17, x, 1.15, 0);
  k.box(board, oak, 3.6, 1.6, 0.18, 0, 2.15, 0);
  const face = k.box(board, "#e6eee1", 3.45, 1.45, 0.1, 0, 2.15, 0.12);
  face.name = "peer-meeting-board-face";
  const notes = boardNotes(k, board);
  return {
    notes,
    ...fixture(board, [[0, 0, 3.6, 0.18]], {
      presenter: [-2.48, 0.02, 0.55],
      writingPlace: [-2.98, 0.02, 0.45],
      closeup: [-0.2, 1.3, 1.45],
      marker: [0.5, 1.5, 0.19],
    }),
  };
}

export function coffeeBar(k: ModelKit, cabinet: Group) {
  const brass = "#b89453";
  const enamel = "#4b796e";
  const steel = "#a8b4a9";
  const porcelain = "#f4e1bf";
  k.box(cabinet, "#62513f", 3.32, 0.14, 0.89, 0, 0.07, 0);
  k.box(cabinet, oak, 3.5, 0.86, 1, 0, 0.53, 0);
  const worktop = 1.035;
  k.box(cabinet, honey, 3.5, 0.12, 1, 0, worktop - 0.06, 0);
  for (const x of [-1.16, 0, 1.16]) {
    k.box(cabinet, "#815631", 1.1, 0.79, 0.038, x, 0.57, 0.499);
    k.box(cabinet, "#ad7041", 1.01, 0.69, 0.05, x, 0.57, 0.519);
    k.box(cabinet, brass, 0.25, 0.045, 0.065, x, 0.8, 0.553);
  }

  // Recess the brew group above the actual pickup cup so the machine reads in profile.
  const brewer = k.group(cabinet, 0.56, worktop, 0.095);
  const trim = k.box(brewer, steel, 1.26, 0.085, 0.86, 0, 0.0425, 0, 0.04);
  trim.material.metalness = 0.43;
  trim.material.roughness = 0.28;
  const housing = k.box(brewer, enamel, 1.23, 0.87, 0.49, 0, 0.53, -0.17, 0.12);
  housing.material.roughness = 0.35;
  k.box(brewer, enamel, 1.28, 0.37, 0.76, 0, 0.91, -0.005, 0.14);
  k.box(brewer, "#bb8059", 1.12, 0.2, 0.044, 0, 0.93, 0.37, 0.02);
  k.box(brewer, steel, 1.1, 0.047, 0.6, 0, 1.1, -0.015);
  // Pressure dial, portafilter and steam wand project past the enamel body.
  k.oval(brewer, brass, 0.145, 0.145, 0.048, -0.2, 0.94, 0.39);
  k.oval(brewer, "#f4dfb5", 0.11, 0.11, 0.014, -0.2, 0.94, 0.433);
  k.box(
    brewer,
    "#394841",
    0.018,
    0.078,
    0.016,
    -0.183,
    0.958,
    0.447,
  ).rotation.z = -0.72;
  k.oval(brewer, "#a7c4ab", 0.049, 0.049, 0.023, 0.36, 0.94, 0.401).name = "coffee-lamp";
  k.oval(brewer, "#d1a759", 0.049, 0.026, 0.044, 0.38, 0.094, 0.36).name = "coffee-switch";
  k.cylinder(brewer, steel, 0.15, 0.125, 0.11, 0, 0.676, 0.235);
  const spoutHeight = 0.11;
  const spout = k.cylinder(
    brewer,
    brass,
    0.067,
    0.045,
    spoutHeight,
    0,
    0.573,
    0.235,
  );
  k.box(
    brewer,
    "#59443b",
    0.35,
    0.067,
    0.081,
    0.17,
    0.648,
    0.28,
    0.03,
  ).rotation.y = -0.28;
  k.cylinder(brewer, steel, 0.024, 0.024, 0.45, -0.47, 0.52, 0.22).rotation.x =
    -0.21;
  for (let i = 0; i < 5; i++)
    k.box(brewer, "#55615b", 0.86, 0.009, 0.017, 0, 0.09, 0.12 + i * 0.066, 0);

  const cup = k.group(
    cabinet,
    brewer.position.x,
    worktop + 0.195,
    brewer.position.z + spout.position.z,
  );
  cup.name = "coffee-cup";
  k.shape(
    cup,
    "espresso-porcelain-cup",
    () =>
      new LatheGeometry(
        [
          [0, -0.102],
          [0.094, -0.102],
          [0.1, -0.09],
          [0.145, 0.095],
          [0.144, 0.103],
          [0.133, 0.103],
          [0.128, 0.088],
          [0.086, -0.082],
          [0, -0.082],
        ].map(([r, y]) => new Vector2(r, y)),
        32,
      ),
    porcelain,
    0,
    0,
    0,
  );
  const crema = k.cylinder(cup, "#774a33", 0.121, 0.121, 0.009, 0, 0.103, 0);
  crema.name = "coffee-liquid";
  k.group(cup, 0, 0.103, -0.144).name = "coffee-rim";
  k.group(spout, 0, -spoutHeight / 2, 0).name = "coffee-spout";
  // Present the handle to the operator standing in front of the brew group.
  const handleHeight = -0.025;
  for (const y of [handleHeight - 0.044, handleHeight + 0.044])
    k.box(cup, porcelain, 0.035, 0.032, 0.103, 0, y, 0.142, 0.014);
  const handle = k.box(cup, porcelain, 0.035, 0.106, 0.035, 0, handleHeight, 0.188, 0.016);

  handle.name = "coffee-grip";
  const grinder = k.group(cabinet, -0.52, worktop, -0.12);
  k.box(grinder, enamel, 0.47, 0.54, 0.47, 0, 0.27, 0, 0.07);
  k.cylinder(grinder, brass, 0.13, 0.13, 0.09, 0, 0.58, 0);
  k.cylinder(grinder, "#6d4834", 0.24, 0.13, 0.29, 0, 0.75, 0);
  k.cylinder(grinder, "#384d48", 0.25, 0.25, 0.07, 0, 0.93, 0);
  const herb = k.group(cabinet, -1.32, worktop, -0.03);
  herb.scale.setScalar(0.71);
  plant(k, herb, true);
  return fixture(cabinet, [[0, 0, 3.5, 1]], {
    approach: [cup.position.x, 0, 1.34],
    cup: [cup.position.x, cup.position.y, cup.position.z],
    handle: [
      cup.position.x,
      cup.position.y,
      cup.position.z + handle.position.z,
    ],
    spout: [
      cup.position.x,
      brewer.position.y + spout.position.y - spoutHeight / 2,
      cup.position.z,
    ],
  });
}

export function fishTank(k: ModelKit, aquarium: Group, finishes: Finishes) {
  const brass = "#b89453";
  const frame = "#49605b";
  k.box(aquarium, "#815631", 1.12, 0.13, 2.04, 0, 0.065, 0);
  k.box(aquarium, oak, 1.2, 0.66, 2.16, 0, 0.455, 0);
  for (const z of [-0.54, 0.54]) {
    k.box(aquarium, "#ad7041", 0.03, 0.53, 0.98, -0.6, 0.46, z);
    k.box(aquarium, brass, 0.047, 0.033, 0.17, -0.618, 0.62, z);
  }
  k.box(aquarium, frame, 1.24, 0.105, 2.2, 0, 0.82, 0);

  const glass = k.box(
    aquarium,
    "#8dc7c7",
    1.22,
    1.28,
    2.17,
    0,
    1.505,
    0,
    0.024,
  );
  glass.material = finishes.glass;
  glass.castShadow = false;
  const water = k.box(
    aquarium,
    "#5eb7c3",
    1.165,
    1.13,
    2.115,
    0,
    1.465,
    0,
    0.014,
  );
  water.material.transparent = true;
  water.material.opacity = 0.2;
  water.material.roughness = 0.19;
  water.material.depthWrite = false;
  water.castShadow = false;
  for (const x of [-0.59, 0.59]) {
    k.box(aquarium, frame, 0.04, 0.049, 2.18, x, 2.15, 0, 0.012);
    for (const z of [-1.065, 1.065])
      k.box(aquarium, "#708e82", 0.029, 1.28, 0.03, x, 1.51, z, 0.009);
  }
  for (const z of [-1.066, 1.066])
    k.box(aquarium, frame, 1.23, 0.049, 0.04, 0, 2.15, z, 0.012);

  // Paint the wall-facing pane on the inside so the cutaway view can see through it.
  const backdrop = k.shape(
    aquarium,
    "aquarium-back-pane",
    () => new PlaneGeometry(2.08, 1.11),
    "#649e98",
    0.56,
    1.46,
    0,
  );
  backdrop.rotation.y = -Math.PI / 2;
  backdrop.material = k.surface("aquarium-backing", () => {
    const canvas = document.createElement("canvas");
    canvas.width = 320;
    canvas.height = 192;
    const c = canvas.getContext("2d")!;
    const gradient = c.createLinearGradient(0, 0, 24, canvas.height);
    gradient.addColorStop(0, "#abdace");
    gradient.addColorStop(0.32, "#66ada5");
    gradient.addColorStop(0.76, "#417e80");
    gradient.addColorStop(1, "#557f71");
    c.fillStyle = gradient;
    c.fillRect(0, 0, 320, 192);
    // Shallow arcs break into shorter highlights deeper in the tank.
    for (let row = 0; row < 7; row++) {
      c.strokeStyle = "rgba(212,246,219," + (0.31 - row * 0.038) + ")";
      c.lineWidth = 2.1 - row * 0.15;
      for (let col = -1; col < 6; col++) {
        const x = col * 69 + 19 * Math.sin(row * 1.7 + col * 0.5);
        const y = 10 + row * 22 + 4 * Math.cos(col + row);
        c.beginPath();
        c.moveTo(x, y);
        c.bezierCurveTo(x + 19, y + 10, x + 32, y - 7, x + 52, y - 4);
        c.stroke();
      }
    }
    const map = new CanvasTexture(canvas);
    map.colorSpace = SRGBColorSpace;
    return new MeshStandardMaterial({
      map,
      roughness: 0.48,
      emissive: "#1b3734",
    });
  });
  backdrop.castShadow = false;

  // Substrate banks, rounded river stones and a planted end leave a clear swimming lane.
  k.box(aquarium, "#b69c71", 1.15, 0.09, 2.1, 0, 0.92, 0);
  for (const [x, z, w, h] of [
    [-0.3, -0.76, 0.26, 0.26],
    [0.1, -0.77, 0.22, 0.17],
    [0.31, 0.66, 0.19, 0.15],
    [-0.27, 0.76, 0.28, 0.24],
  ]) {
    const rock = k.oval(aquarium, "#6d8277", w, h, w * 0.77, x, 0.99, z);
    rock.rotation.set(0.22, z, 0.29);
    k.oval(
      aquarium,
      "#a4ab8f",
      w * 0.61,
      h * 0.56,
      w * 0.59,
      x + 0.12,
      0.98,
      z - 0.14,
    );
    for (let i = 0; i < 3; i++) {
      const frond = k.group(aquarium, x, 0.98, z);
      frond.rotation.y = 1.6 * i + z;
      const leaf = k.shape(
        frond,
        "aquarium-ribbon",
        () => {
          const blade = new SphereGeometry(1, 10, 12);
          const vertices = blade.getAttribute("position");
          for (let n = 0; n < vertices.count; n++) {
            const t = (vertices.getY(n) + 1) / 2;
            vertices.setXYZ(
              n,
              0.077 * vertices.getX(n) + 0.105 * Math.sin(6 * t),
              0.68 * t,
              0.028 * vertices.getZ(n) + 0.09 * t * t,
            );
          }
          blade.computeVertexNormals();
          return blade;
        },
        i % 2 ? "#42886b" : "#649855",
        0,
        0,
        0,
      );
      leaf.scale.setScalar(0.77 + i * 0.17);
      leaf.rotation.z = 0.23 - i * 0.22;
    }
  }

  const swimmers = [
    [0.27, 1.54, 1],
    [-0.44, 1.75, -1],
  ].map(([z, y, direction]) => {
    const fish = k.group(aquarium, direction * 0.12, y, z);
    fish.name = direction > 0 ? "aquarium-fish-a" : "aquarium-fish-b";
    fish.rotation.y = direction > 0 ? 0.18 : Math.PI - 0.23;
    k.oval(
      fish,
      direction > 0 ? "#e9843d" : "#eab15b",
      0.088,
      0.12,
      0.213,
      0,
      0,
      0,
    );
    k.oval(fish, "#f8dab0", 0.09, 0.116, 0.04, 0, 0, 0.032);
    const tail = k.group(fish, 0, 0, -0.148);
    k.oval(tail, "#ae643d", 0.036, 0.085, 0.1, 0, 0.036, -0.068).rotation.x =
      -0.38;
    k.oval(tail, "#c67a49", 0.033, 0.073, 0.1, 0, -0.042, -0.067).rotation.x =
      0.37;
    k.oval(fish, "#e4a768", 0.031, 0.065, 0.08, 0, 0.103, -0.03);
    for (const x of [-0.068, 0.068])
      k.oval(fish, "#344d48", 0.018, 0.024, 0.021, x, 0.025, 0.132);
    return { fish, tail, y, direction };
  });
  // A narrow bar light exposes the surface from above, including in evening views.
  for (const z of [-0.8, 0.8]) {
    k.box(aquarium, frame, 0.056, 0.2, 0.068, 0.53, 2.22, z);
    k.box(aquarium, frame, 0.19, 0.046, 0.068, 0.46, 2.3, z);
  }
  k.box(aquarium, frame, 0.22, 0.09, 1.77, 0.38, 2.32, 0);
  const strip = k.box(aquarium, "#d2f4e3", 0.15, 0.021, 1.62, 0.38, 2.272, 0);
  strip.material.emissive.set("#89c4b8");
  strip.material.emissiveIntensity = 0.56;
  let lastSwim = -1;
  return {
    ...fixture(aquarium, [[0, 0, 1.24, 2.2]], {
      approach: [-1.57, 0, 0],
      fish: [0, 1.52, 0],
    }),
    watchTarget(out: Vector3) {
      return swimmers[0].fish.getWorldPosition(out);
    },
    swim(seconds: number) {
      if (seconds === lastSwim) return;
      lastSwim = seconds;
      for (const { fish, tail, y, direction } of swimmers) {
        const phase = seconds * (direction > 0 ? 0.58 : 0.46) + (direction > 0 ? 0.45 : 3.65);
        const s = Math.sin(phase), c = Math.cos(phase);
        fish.position.set(0.25 * c, y + 0.048 * Math.sin(phase * 2), 0.6 * s);
        fish.rotation.set(0.07 * Math.sin(phase * 2), Math.atan2(-0.25 * s, 0.6 * c), 0);
        tail.rotation.y = 0.36 * Math.sin(seconds * 9 + direction);
      }
    },
  };
}

export function breakRoom(k: ModelKit, lounge: Group) {
  const sofa = loungeSeating(k, lounge);
  const table = loungeTable(k, lounge, sofa.position.x);
  const loungeFixture = fixture(
    lounge,
    [
      [sofa.position.x, sofa.position.z, 3.48, 1.18],
      [2.35, 0.51, 1.02, 1.8],
      [table.position.x, table.position.z, 1.68, 0.85],
    ],
    {
      sofa: [sofa.position.x, 0.68, sofa.position.z],
      table: [table.position.x, 0.675, table.position.z],
      sofaApproach: [0.96, 0, 1.59],
      massage: [2.35, 0.68, 0.15],
      massageApproach: [2.35, 0, 2.36],
    },
  );
  return { ...loungeFixture, tabletop: table };
}

export { greenhouse } from "./nursery";
