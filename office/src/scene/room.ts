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
    const segment = (width: number, center: number) => {
      obstacles.push(fixture(group, [[center, 0, width, 0.28]], {}));
      k.box(group, "#f0cf9e", width, 3.5, 0.18, center, 1.75, 0);
      k.box(group, honey, width, 0.15, 0.28, center, 3.51, 0);
      k.box(group, oak, width, 0.23, 0.27, center, 0.15, 0.02);
    };
    if (i === 3) {
      // Street and greenhouse entrances interrupt the west wall at their thresholds.
      segment(2.5, -7.75);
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
      for (const x of [-8, 1]) windows.push(officeWindow(k, group, x));
    if (i === 3) windows.push(officeWindow(k, group, 4.95));
    return group;
  });
  k.box(root, "#408784", 11.5, 0.055, 7.9, -3.7, 0.05, -1.1, 0.15);
  const workstations = desks.map(({ x, z }) => {
    const group = k.group(root, x, 0.08, z);
    workstation(k, group);
    return deskFixture(group);
  });
  const reception = receptionDesk(k, k.group(root, -10.5, 0, 6.8), finishes);
  const approvals = approvalDesk(k, k.group(root, -2.7, 0, 6.8));
  const shelvesGroup = k.group(root, -2, 0, -8.2);
  shelves(k, shelvesGroup);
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
  const glasshouse = greenhouse(k, k.group(root, -15.8, 0, 5.5), finishes);
  return {
    root,
    walls,
    setNight(night: boolean) {
      for (const light of windows) light(night);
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
      floor.dispose();
      finishes.dispose();
    },
  };
}
