import {
  receptionDesk,
  approvalDesk,
  meetingTable,
  whiteboard,
  coffeeBar,
  fishTank,
  breakRoom,
  greenhouse,
} from "./stations";
import * as T from "three";
import { deskFixture, dispenserFixture, fixture } from "./fixtures";
import { roomFinishes } from "./finishes";
import { interiorSurfaces, wallClock } from "./interior";
import { woodFloor } from "./floor";
import {
  pingPong,
  arcade,
  equipmentWall,
  airlock,
  officeWindow,
} from "./equipment";
import { ModelKit } from "./model";
import {
  workstation,
  plant,
  dispenser,
  shelves,
  honey,
  oak,
} from "./furniture";

export const desks = [-3.15, 1.65].flatMap((z) =>
  [-7.5, -3.7, 0.1].map((x) => ({ x, z })),
);

export function createRoom(k: ModelKit, dispatcherLabel: string) {
  const root = new T.Group();
  k.box(root, oak, 28, 0.4, 18, 0, -0.2, 0);
  const finishes = roomFinishes(dispatcherLabel);
  const floor = woodFloor();
  const surfaces = interiorSurfaces();
  root.add(floor.mesh);
  // The landing and glasshouse are the only walkable areas outside the west wall.
  k.box(root, honey, 3.65, 0.12, 2.4, -15.8, 0, 0);
  const obstacles: ReturnType<typeof fixture>[] = [];
  const windows: Array<ReturnType<typeof officeWindow>> = [];
  const walls = [
    { x: 0, z: -9, yaw: 0, w: 28 },
    { x: 14, z: 0, yaw: -Math.PI / 2, w: 18 },
    { x: 0, z: 9, yaw: Math.PI, w: 28 },
    { x: -14, z: 0, yaw: Math.PI / 2, w: 18 },
  ].map(({ x, z, yaw, w }, i) => {
    const group = k.group(root, x, 0, z);
    group.rotation.y = yaw;
    const segment = (width: number, center: number, height = 3.5) => {
      obstacles.push(fixture(group, [[center, 0, width, 0.28]], {}));
      k.box(group, "#f3dcca", width, height, 0.18, center, height / 2, 0);
      k.box(group, "#b38a6b", width, 0.82, 0.055, center, 0.54, 0.112);
      k.box(group, oak, width, 0.085, 0.12, center, 0.98, 0.14);
      for (let u = 0.34; u < width; u += 1.16)
        k.box(
          group,
          "#c7a384",
          0.043,
          0.72,
          0.055,
          center - width / 2 + u,
          0.52,
          0.157,
        );
      k.box(group, honey, width, 0.15, 0.28, center, height + 0.01, 0);
      k.box(group, oak, width, 0.23, 0.27, center, 0.15, 0.02);
    };
    if (i === 3) {
      // Street and greenhouse entrances interrupt the west wall at their thresholds.
      segment(2.5, -7.75, 1.06);
      segment(3.5, -2.75);
      segment(8, 5);
      for (const center of [-5.5, 0]) {
        const door = k.group(group, center, 0, 0);
        airlock(k, door);
        obstacles.push(
          fixture(
            door,
            [
              [-0.94, 0, 0.12, 0.21],
              [0.94, 0, 0.12, 0.21],
            ],
            {},
          ),
        );
      }
    } else segment(w, 0);
    if (i === 0)
      for (const x of [-8, 4.2])
        windows.push(officeWindow(k, group, x, finishes.dayPane));
    if (i === 3) windows.push(officeWindow(k, group, 4.95, finishes.dayPane));
    return group;
  });
  wallClock(k, walls[0]);
  surfaces.windowLight(root, -7.0, -6.7, 5.3, 2.6, 0.08);
  surfaces.windowLight(root, 4.85, -6.7, 5.2, 2.65, 0.08);
  surfaces.windowLight(root, -10.95, -4.62, 4, 2.7, 1.52);
  // Pinned notices and a low display shelf give the back and entry walls a readable scale.
  const notice = k.group(walls[3], -2.75, 2.22, 0.18);
  k.box(notice, oak, 1.6, 0.93, 0.1, 0, 0, 0);
  k.box(notice, "#c49363", 1.46, 0.79, 0.04, 0, 0, 0.07);
  for (const [x, y, r, color] of [
    [-0.39, 0.04, -0.06, "#f3dcad"],
    [0.04, -0.1, 0.07, "#c5cec0"],
    [0.39, 0.12, -0.13, "#f7e8cd"],
  ] as const) {
    const note = k.group(notice, x, y, 0.106);
    note.rotation.z = r;
    k.box(note, color, 0.35, 0.42, 0.012, 0, 0, 0);
    k.oval(note, "#ad6348", 0.029, 0.029, 0.016, 0, 0.16, 0.017);
  }
  surfaces.rug(root, "#549685", -3.7, -1.32, 11.8, 8.75);
  surfaces.rug(root, "#a4a565", 6.3, -4, 6.6, 5.7, 0.046);
  surfaces.rug(root, "#a4a662", 7, 5.35, 7, 4.6);
  surfaces.rug(root, "#ae614b", -2.7, 4.98, 5.2, 1.22, 0.045);
  surfaces.rug(root, "#b76f55", -12.65, 0, 2.15, 1.57, 0.048);
  const workstations = desks.map(({ x, z }) => {
    const group = k.group(root, x, 0.08, z);
    surfaces.contact(root, x, z - 0.2, 3.56, 2.35);
    surfaces.contact(root, x, z - 1.47, 1.78, 1.67);
    workstation(k, group);
    const station = desks.findIndex((d) => d.x === x && d.z === z);
    const leaves = k.group(group, 0.78, 1.22, -0.33);
    leaves.scale.setScalar(0.44);
    plant(k, leaves);
    k.box(
      group,
      ["#ad7157", "#67857d", "#859459"][station % 3],
      0.38,
      0.061,
      0.32,
      0.34,
      1.25,
      0.17,
    ).rotation.y = 0.12;
    k.box(group, "#f8e5bf", 0.35, 0.035, 0.29, 0.34, 1.29, 0.17).rotation.y =
      0.12;
    k.box(group, "#a16d49", 2.17, 0.28, 0.09, 0, 0.94, 0.47);
    k.box(group, "#b97842", 0.67, 0.37, 0.78, 0.77, 0.83, 0.04);
    k.box(group, "#cc9b65", 0.54, 0.14, 0.05, 0.77, 0.88, 0.45);
    k.box(group, "#846641", 0.18, 0.035, 0.05, 0.77, 0.89, 0.49);
    return deskFixture(group);
  });
  const reception = receptionDesk(k, k.group(root, -10.5, 0, 6.8), finishes);
  const approvals = approvalDesk(k, k.group(root, -2.7, 0, 6.8));
  const shelvesGroup = k.group(root, -2, 0, -8.2);
  shelves(k, shelvesGroup);
  for (const [x, size] of [
    [-1.12, 0.76],
    [0.87, 0.59],
  ]) {
    const pot = k.group(shelvesGroup, x, 2.42, 0);
    pot.scale.setScalar(size);
    plant(k, pot);
  }
  obstacles.push(fixture(shelvesGroup, [[0, 0, 3.22, 0.74]], {}));
  const meeting = meetingTable(k, k.group(root, 6.3, 0, -4));
  const board = whiteboard(k, k.group(root, 6.7, 0, -7));
  const equipmentWallGroup = k.group(root, -11.1, 0, -8.15);
  equipmentWall(k, equipmentWallGroup);
  obstacles.push(fixture(equipmentWallGroup, [[0, 0, 4.1, 1.12]], {}));
  const pingPongGroup = k.group(root, 6, 0, 0.35);
  pingPong(k, pingPongGroup);
  obstacles.push(fixture(pingPongGroup, [[0, 0, 3.34, 1.85]], {}));
  const arcadeGroup = k.group(root, 11.4, 0, 0.8);
  arcade(k, arcadeGroup);
  obstacles.push(fixture(arcadeGroup, [[0, 0, 1.08, 1.13]], {}));
  const water = k.group(root, 13.28, 0, -4.4);
  water.rotation.y = -Math.PI / 2;
  const pressWater = dispenser(k, water, finishes.glass);
  const cabinet = coffeeBar(k, k.group(root, 11, 0, -8));
  const aquarium = fishTank(k, k.group(root, 13.13, 0, -1.65), finishes);
  const lounge = breakRoom(k, k.group(root, 7, 0, 5));
  const plantGroup = k.group(root, -12.5, 0, 4.7);
  plant(k, plantGroup);
  obstacles.push(fixture(plantGroup, [[0, 0, 0.6, 0.6]], {}));
  for (const [x, z, w, d] of [
    [-10.5, 6.8, 4.65, 2.53],
    [-2.7, 6.8, 5, 2.65],
    [6.3, -4, 6.25, 3.6],
    [6, 0.35, 4.2, 2.6],
    [11.4, 0.8, 1.8, 1.8],
    [6.2, 5, 4.6, 2.2],
    [9.35, 5.5, 2, 2.5],
    [-2, -8.2, 4.45, 1.7],
    [13.25, -4.4, 1.8, 1.45],
  ])
    surfaces.contact(root, x, z, w, d);
  const glasshouse = greenhouse(k, k.group(root, -15.8, 0, 5.5), finishes);
  return {
    root,
    walls,
    setNight(night: boolean) {
      for (const light of windows) light.night(night);
      surfaces.night(night);
    },
    obstacles,
    workstations,
    reception,
    approvals,
    whiteboard: board,
    meeting,
    coffee: cabinet,
    aquarium,
    lounge,
    glasshouse,
    water: dispenserFixture(water),
    pressWater,
    dispose() {
      surfaces.dispose();
      floor.dispose();
      windows.forEach((w) => w.dispose());
      finishes.dispose();
    },
  };
}
