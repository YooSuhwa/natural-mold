import type { Group } from "three";
import type { roomFinishes } from "./finishes";
import { ModelKit } from "./model";
import { fixture } from "./fixtures";
import { honey, oak, pigeon, plant, table, chair } from "./furniture";
import { boardNotes } from "./equipment";

type Finishes = ReturnType<typeof roomFinishes>;
export function receptionDesk(
  k: ModelKit,
  reception: Group,
  finishes: Finishes,
) {
  k.box(reception, oak, 3.5, 1.1, 1.5, 0, 0.55, 0);
  k.box(reception, honey, 3.7, 0.19, 1.67, 0, 1.18, 0);
  finishes.placard.position.set(0, 0.71, 0.757);
  reception.add(finishes.placard);
  // A letter at the edge of the counter is visible from the handover position.
  k.box(reception, "#f7e9c9", 0.52, 0.035, 0.33, 0.93, 1.3, 0.52);
  const perch = k.group(reception, 0, 1.28, 0);
  perch.rotation.y = 1.05;
  pigeon(k, perch);
  k.cylinder(reception, "#805536", 0.16, 0.24, 0.06, -0.83, 1.31, 0.45);
  k.oval(reception, "#d2a253", 0.18, 0.13, 0.18, -0.83, 1.38, 0.45);
  k.cylinder(reception, "#8d6d43", 0.03, 0.04, 0.08, -0.83, 1.52, 0.45);
  for (const y of [0.33, 0.75]) {
    k.box(reception, "#815631", 0.05, 0.3, 0.96, 1.76, y, 0);
    k.box(reception, "#f0e2c0", 0.08, 0.095, 0.71, 1.79, y - 0.09, 0.03);
    k.box(reception, honey, 0.1, 0.09, 0.99, 1.8, y - 0.17, 0);
  }
  plant(k, k.group(reception, -1.27, 1.28, 0));
  return fixture(reception, [[0, 0, 3.7, 1.67]], {
    closeup: [0.98, 1.28, 0.26],
    visitor: [2.75, 0.02, 0.33],
    envelope: [0.93, 1.33, 0.52],
  });
}

export function approvalDesk(k: ModelKit, approvals: Group) {
  table(k, approvals, 4.1, 1.65);
  const approvalSeat = k.group(approvals, 0, 0, 1.16);
  approvalSeat.rotation.y = Math.PI;
  chair(k, approvalSeat, "#ad845b");
  k.box(approvals, "#f6edda", 0.8, 0.05, 0.58, 0.9, 1.23, 0);
  k.cylinder(approvals, "#a65044", 0.13, 0.16, 0.28, 0, 1.34, 0);
  return fixture(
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
}

export function meetingTable(k: ModelKit, meeting: Group) {
  table(k, meeting, 4.6, 1.9);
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
    [0.93, -0.24, 0.08],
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
  k.box(board, "#e6eee1", 3.45, 1.45, 0.1, 0, 2.15, 0.12);
  boardNotes(k, board);
  return fixture(board, [[0, 0, 3.6, 0.18]], {
    presenter: [-2.48, 0.02, 0.55],
    closeup: [-0.2, 1.3, 1.45],
    marker: [0.5, 1.5, 0.19],
  });
}

export function coffeeBar(k: ModelKit, cabinet: Group) {
  k.box(cabinet, honey, 3.5, 1.14, 1, 0, 0.57, 0);
  k.box(cabinet, "#494f4d", 0.83, 0.78, 0.63, 0, 1.53, 0);
  k.box(cabinet, "#9b9b8a", 0.62, 0.14, 0.14, 0, 1.75, 0.34);
  k.cylinder(cabinet, "#6e6c5e", 0.045, 0.05, 0.16, 0, 1.59, 0.37);
  k.box(cabinet, "#686d66", 0.66, 0.055, 0.42, 0, 1.17, 0.29);
  k.cylinder(cabinet, "#eee4cb", 0.15, 0.14, 0.25, 0.56, 1.28, 0.15);
  return fixture(cabinet, [[0, 0, 3.5, 1]], {
    approach: [0.56, 0, 1.42],
    cup: [0.56, 1.28, 0.15],
  });
}

export function fishTank(k: ModelKit, aquarium: Group, finishes: Finishes) {
  k.box(aquarium, oak, 1.24, 1, 2.2, 0, 0.5, 0);
  const tank = k.box(aquarium, "#8dc7c7", 1.2, 1, 2.14, 0, 1.51, 0);
  tank.material = finishes.glass;
  tank.castShadow = false;
  k.box(aquarium, "#cbac77", 1.15, 0.08, 2.07, 0, 1.09, 0);
  for (const z of [-0.45, 0.3]) {
    k.oval(aquarium, "#df8a50", 0.1, 0.12, 0.2, 0, 1.52 + z * 0.2, z);
    k.oval(aquarium, "#cb754b", 0.045, 0.12, 0.09, 0, 1.52 + z * 0.2, z - 0.19);
  }
  for (const z of [-1, 1]) k.box(aquarium, oak, 1.23, 0.08, 0.1, 0, 2.03, z);
  return fixture(aquarium, [[0, 0, 1.24, 2.2]], {
    approach: [-1.57, 0, 0],
    fish: [0, 1.52, 0],
  });
}

export function breakRoom(k: ModelKit, lounge: Group) {
  k.box(lounge, "#c28755", 3.3, 0.45, 1.18, -0.8, 0.45, 0);
  k.box(lounge, "#d99a61", 3.3, 0.88, 0.32, -0.8, 0.86, -0.48);
  for (const x of [-2.38, 0.78])
    k.box(lounge, "#e2a467", 0.25, 0.57, 1.18, x, 0.68, 0);
  for (const x of [-1.52, -0.12])
    k.box(lounge, "#d79054", 1.32, 0.22, 0.94, x, 0.64, 0.1, 0.1);
  for (const [x, color, angle] of [
    [-1.98, "#edd5a2", 0.19],
    [0.28, "#95a579", -0.24],
  ] as const) {
    const pillow = k.box(lounge, color, 0.65, 0.5, 0.2, x, 0.94, -0.19, 0.09);
    pillow.rotation.set(-0.22, 0.1, angle);
  }
  chair(k, k.group(lounge, 2.35, 0, 0.15), "#806247");
  k.box(lounge, "#806247", 1, 0.4, 0.72, 2.35, 0.28, 1.05);
  const sideTable = k.group(lounge, -0.22, 0, 1.75);
  table(k, sideTable, 1.68, 0.85, 0.56);
  k.box(
    sideTable,
    "#628982",
    0.48,
    0.075,
    0.36,
    -0.35,
    0.7,
    0,
    0.03,
  ).rotation.y = -0.09;
  k.cylinder(sideTable, "#f8e1ad", 0.105, 0.09, 0.14, 0.44, 0.73, 0);
  return fixture(
    lounge,
    [
      [-0.8, 0, 3.48, 1.18],
      [2.35, 0.51, 1.02, 1.8],
      [-0.22, 1.75, 1.68, 0.85],
    ],
    {
      sofa: [-0.8, 0.68, 0],
      sofaApproach: [-2.21, 0, 1.53],
      massage: [2.35, 0.68, 0.15],
      massageApproach: [1.15, 0, 1.27],
    },
  );
}

export function greenhouse(k: ModelKit, glasshouse: Group, finishes: Finishes) {
  k.box(glasshouse, oak, 3.65, 0.16, 4.5, 0, 0.06, 0);
  for (const x of [-1.65, 1.65])
    for (const z of [-2, 2])
      k.box(glasshouse, "#76948b", 0.1, 2.4, 0.1, x, 1.3, z);
  for (const x of [-1, 1]) {
    const roof = k.box(glasshouse, "#bad8c8", 2, 0.09, 4.4, x * 0.83, 2.91, 0);
    roof.rotation.z = -x * 0.45;
    roof.material = finishes.glass;
    roof.castShadow = false;
    for (const z of [-2, 0, 2]) {
      const beam = k.box(
        glasshouse,
        "#789789",
        2,
        0.09,
        0.08,
        x * 0.83,
        2.92,
        z,
      );
      beam.rotation.z = roof.rotation.z;
    }
  }
  for (const x of [-1.65, 1.65]) {
    k.box(glasshouse, "#678778", 0.09, 0.12, 4.12, x, 0.24, 0);
    k.box(glasshouse, "#678778", 0.08, 0.07, 4.12, x, 1.48, 0);
    for (const z of [-1, 0, 1])
      k.box(glasshouse, "#749182", 0.06, 2.48, 0.055, x, 1.33, z);
    if (x < 0) {
      const pane = k.box(glasshouse, "#bad8c8", 0.035, 2.34, 3.95, x, 1.37, 0);
      pane.material = finishes.glass;
      pane.castShadow = false;
    }
  }
  for (const z of [-2, 2]) {
    k.box(glasshouse, "#77938a", 3.42, 0.1, 0.1, 0, 2.52, z);
    k.box(glasshouse, "#77938a", 3.42, 0.1, 0.1, 0, 0.25, z);
    const pane = k.box(glasshouse, "#bad8c8", 3.25, 2.23, 0.025, 0, 1.38, z);
    pane.material = finishes.glass;
    pane.castShadow = false;
    for (const x of [-0.78, 0.78])
      k.box(glasshouse, "#78988c", 0.054, 2.25, 0.06, x, 1.38, z);
  }
  k.box(glasshouse, "#718e7f", 0.12, 0.12, 4.6, 0, 3.34, 0);
  for (const z of [-1, 1]) {
    const pot = k.group(glasshouse, 0, 0.17, z);
    plant(k, pot);
  }
  return fixture(
    glasshouse,
    [
      [0, -2, 3.4, 0.1],
      [0, 2, 3.4, 0.1],
      [-1.65, 0, 0.1, 4],
      [-1.65, -2, 0.1, 0.1],
      [1.65, -2, 0.1, 0.1],
      [-1.65, 2, 0.1, 0.1],
      [1.65, 2, 0.1, 0.1],
      [0, -1, 0.6, 0.6],
      [0, 1, 0.6, 0.6],
    ],
    { entrance: [1.8, 0.14, 0], approach: [0.85, 0.14, 0] },
  );
}
