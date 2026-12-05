import * as T from "three";
import { roomFinishes } from "./finishes";
import { woodFloor } from "./floor";
import {
  pingPong,
  arcade,
  equipmentWall,
  boardNotes,
  airlock,
} from "./equipment";
import { ModelKit } from "./model";
import {
  workstation,
  plant,
  table,
  chair,
  dispenser,
  shelves,
  pigeon,
  honey,
  oak,
} from "./furniture";

export const desks = [-2.7, 1.2].flatMap((z) =>
  [-7.5, -3.7, 0.1].map((x) => ({ x, z })),
);

export function createRoom(k: ModelKit, dispatcherLabel: string) {
  const root = new T.Group();
  k.box(root, oak, 28, 0.4, 18, 0, -0.2, 0);
  const finishes = roomFinishes(dispatcherLabel);
  const floor = woodFloor();
  root.add(floor.mesh);
  const walls = [
    { x: 0, z: -9, yaw: 0, w: 28 },
    { x: 14, z: 0, yaw: -Math.PI / 2, w: 18 },
    { x: 0, z: 9, yaw: Math.PI, w: 28 },
    { x: -14, z: 0, yaw: Math.PI / 2, w: 18 },
  ].map(({ x, z, yaw, w }, i) => {
    const group = k.group(root, x, 0, z);
    group.rotation.y = yaw;
    const segment = (width: number, center: number) => {
      k.box(group, "#f0cf9e", width, 3.5, 0.18, center, 1.75, 0);
      k.box(group, honey, width, 0.15, 0.28, center, 3.51, 0);
      k.box(group, oak, width, 0.23, 0.27, center, 0.15, 0.02);
    };
    if (i === 3) {
      // Street and greenhouse entrances interrupt the west wall at their thresholds.
      segment(6, -6);
      segment(3, 0.5);
      segment(5, 6.5);
      airlock(k, k.group(group, -2, 0, 0));
      airlock(k, k.group(group, 3, 0, 0));
    } else segment(w, 0);
    if (i === 0)
      for (const offset of [-8, 4]) {
        k.box(group, oak, 3.75, 2, 0.18, offset, 2.23, 0.15);
        k.box(group, "#b5dadd", 3.48, 1.77, 0.18, offset, 2.23, 0.2);
        k.box(group, honey, 0.1, 1.83, 0.19, offset, 2.23, 0.24);
        k.box(group, honey, 3.6, 0.1, 0.19, offset, 2.26, 0.24);
      }
    return group;
  });
  k.box(root, "#408784", 11.5, 0.055, 7.9, -3.7, 0.05, -1.1, 0.15);
  for (const { x, z } of desks) workstation(k, k.group(root, x, 0.08, z));
  const reception = k.group(root, -10.5, 0, 6.5);
  k.box(reception, oak, 3.5, 1.1, 1.5, 0, 0.55, 0);
  k.box(reception, honey, 3.7, 0.19, 1.67, 0, 1.18, 0);
  finishes.placard.position.set(0, 0.71, 0.757);
  reception.add(finishes.placard);
  // A letter at the edge of the counter is visible from the handover position.
  k.box(reception, "#f7e9c9", 0.52, 0.035, 0.33, 0.93, 1.3, 0.52);
  pigeon(k, k.group(reception, 0, 1.28, 0));
  plant(k, k.group(reception, -1.27, 1.28, 0));
  const approvals = k.group(root, -2.7, 0, 6.5);
  table(k, approvals, 4.1, 1.65);
  const approvalSeat = k.group(approvals, 0, 0, 1.16);
  approvalSeat.rotation.y = Math.PI;
  chair(k, approvalSeat, "#ad845b");
  k.box(approvals, "#f6edda", 0.8, 0.05, 0.58, 0.9, 1.23, 0);
  k.cylinder(approvals, "#a65044", 0.13, 0.16, 0.28, 0, 1.34, 0);
  shelves(k, k.group(root, -2, 0, -8.2));
  const meeting = k.group(root, 6.3, 0, -4);
  table(k, meeting, 4.6, 1.9);
  for (const x of [-1.25, 1.25])
    for (const z of [-1.45, 1.45]) {
      const seat = k.group(meeting, x, 0, z);
      seat.rotation.y = z > 0 ? Math.PI : 0;
      chair(k, seat, "#a0a56c");
    }
  const board = k.group(root, 6.7, 0, -7);
  for (const x of [-1.45, 1.45]) k.box(board, oak, 0.13, 2.3, 0.17, x, 1.15, 0);
  k.box(board, oak, 3.6, 1.6, 0.18, 0, 2.15, 0);
  k.box(board, "#e6eee1", 3.45, 1.45, 0.1, 0, 2.15, 0.12);
  boardNotes(k, board);
  equipmentWall(k, k.group(root, -11.1, 0, -8.15));
  pingPong(k, k.group(root, 6, 0, 0.35));
  arcade(k, k.group(root, 11.4, 0, 0.8));
  const water = k.group(root, 13.28, 0, -4.4);
  water.rotation.y = -Math.PI / 2;
  dispenser(k, water);
  const cabinet = k.group(root, 11, 0, -8);
  k.box(cabinet, honey, 3.5, 1.14, 1, 0, 0.57, 0);
  k.box(cabinet, "#494f4d", 0.83, 0.78, 0.63, 0, 1.53, 0);
  k.cylinder(cabinet, "#eee4cb", 0.15, 0.14, 0.25, 0.56, 1.28, 0.15);
  const aquarium = k.group(root, 13.13, 0, -1.65);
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
  const lounge = k.group(root, 7, 0, 5);
  k.box(lounge, "#abab6a", 7, 0.055, 4, 0, 0.05, 0);
  k.box(lounge, "#c28755", 3.3, 0.45, 1.18, -0.8, 0.45, 0);
  k.box(lounge, "#d99a61", 3.3, 0.88, 0.32, -0.8, 0.86, -0.48);
  for (const x of [-2.38, 0.78])
    k.box(lounge, "#e2a467", 0.25, 0.57, 1.18, x, 0.68, 0);
  chair(k, k.group(lounge, 2.35, 0, 0.15), "#806247");
  k.box(lounge, "#806247", 1, 0.4, 0.72, 2.35, 0.28, 1.05);
  plant(k, k.group(root, -12.5, 0, 4.7));
  const glasshouse = k.group(root, -15.8, 0, 2);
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
  for (const z of [-1, 1]) plant(k, k.group(glasshouse, 0, 0.17, z));
  return {
    root,
    walls,
    dispose() {
      floor.dispose();
      finishes.dispose();
    },
  };
}
