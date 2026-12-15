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
import type { Weather } from "./window-rain";
import { officeDoor } from "./door-model";
import type { DoorKind } from "./automatic-door";
import type { Daypart } from "./daypart";
import type { OfficeSkin } from "./office-skin";
import { seasonalRoom } from "./seasonal-room";
import { roomFinishes } from "./finishes";
import { interiorSurfaces, wallClock } from "./interior";
import { archive, books, drawers, jukebox } from "./office-props";
import { woodFloor } from "./floor";
import {
  pingPong,
  arcade,
  printerBench,
  serverRack,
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
  k.box(root, honey, 3.65, 0.12, 2.4, -15.8, 0, 0);
  const porch = k.group(root, -15.88, 0.06, 0);
  for (const side of [-1, 1]) {
    k.box(porch, "#c7956c", 3.45, 0.35, 0.1, 0, 0.17, side * 1.165);
    k.box(porch, "#895637", 3.48, 0.055, 0.14, 0, 0.36, side * 1.165);
    k.box(porch, "#ffdfa2", 3.34, 0.038, 0.014, 0, 0.28, side * 1.108);
  }
  k.box(porch, "#658a75", 1.98, 0.018, 1.76, 0.22, 0.01, 0);
  for (const side of [-1, 1])
    k.box(porch, "#cbd3a7", 1.94, 0.004, 0.036, 0.22, 0.02, side * 0.76);
  // The lobby faces the same landscape as the office windows.
  const landing = k.group(root, -17.58, 0.06, 0);
  landing.rotation.y = Math.PI / 2;
  const garden: T.Mesh = k.shape(landing, "entry-landscape", () => {
    const pane = new T.PlaneGeometry(2.36, 3.16);
    const uv = pane.getAttribute("uv");
    for (let i = 0; i < uv.count; i++) uv.setX(i, 0.54 + uv.getX(i) * 0.125);
    return pane;
  }, "#abdbbf", 0, 1.6, 0);
  garden.material = finishes.dayPane;
  garden.castShadow = garden.receiveShadow = false;
  k.box(landing, oak, 2.43, 0.12, 0.13, 0, 3.19, 0);
  k.box(landing, "#815631", 2.42, 0.19, 0.13, 0, 0.095, 0);
  for (const side of [-1, 1]) {
    k.box(landing, oak, 0.11, 3.2, 0.12, 1.16 * side, 1.6, 0);
    k.box(landing, "#e2aa6d", 0.024, 3.05, 0.03, 1.1 * side, 1.6, 0.045);
  }
  const obstacles: ReturnType<typeof fixture>[] = [];
  const windows: Array<ReturnType<typeof officeWindow>> = [];
  const makeDoor = (kind: DoorKind, z: number) => {
    const group = k.group(root, -14, 0, z);
    group.rotation.y = Math.PI / 2;
    airlock(k, group);
    if (kind === "entrance") {
      k.box(group, "#2f594e", 1.06, 0.34, 0.08, 0, 2.91, 0.13, 0.04);
      for (const side of [-1, 1]) {
        k.oval(group, "#f6cf80", 0.094, 0.044, 0.024, side * 0.09, 2.92, 0.185).rotation.z =
          side * 0.47;
        k.oval(group, "#b89453", 0.02, 0.02, 0.016, side * 0.43, 2.91, 0.17);
        k.box(group, "#b89453", 0.04, 0.15, 0.045, side * 0.36, 3.13, 0.11);
      }
      k.box(group, "#f6cf80", 0.022, 0.095, 0.026, 0, 2.86, 0.185);
    }
    obstacles.push(
      fixture(
        group,
        [
          [-0.94, 0, 0.12, 0.21],
          [0.94, 0, 0.12, 0.21],
          [-1.43, 0.25, 0.93, 0.28],
          [1.43, 0.25, 0.93, 0.28],
        ],
        {},
      ),
    );
    return { group, ...officeDoor(k, group, kind) };
  };
  const doors = {
    entrance: makeDoor("entrance", 0),
    greenhouse: makeDoor("greenhouse", 5.5),
  };
  const wallPaint = k.surface("wall-plaster", () => new T.MeshStandardMaterial({ color: "#f3dcca", roughness: 0.83 }));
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
      k.box(group, "#f3dcca", width, height, 0.18, center, height / 2, 0).material = wallPaint;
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
      if (i === 1) {
        const sill = k.group(root, x, 0, z);
        sill.rotation.y = yaw;
        k.box(sill, oak, width, 0.36, 0.37, center, 0.18, 0);
        k.box(sill, honey, width, 0.055, 0.4, center, 0.387, 0);
      } else {
        k.box(group, oak, width, 0.23, 0.27, center, 0.15, 0.02);
      }
    };
    if (i === 3) {
      segment(2.5, -7.75, 0.85);
      segment(3.5, -2.75);
      segment(8, 5);
    } else segment(w, 0);
    if (i === 0)
      for (const [section, x] of [-8, 4.2].entries())
        windows.push(officeWindow(k, group, x, finishes.dayPane, section));
    if (i === 3)
      windows.push(officeWindow(k, group, 4.95, finishes.dayPane, 2));
    return group;
  });
  const clock = wallClock(k, walls[0]);
  surfaces.framedPrint(k, walls[0], -5.34, 2.51, true);
  surfaces.framedPrint(k, walls[0], 9.48, 2.32, false);
  const windowShelf = k.group(root, -13.46, 0, -4.7);
  windowShelf.rotation.y = Math.PI / 2;
  drawers(k, windowShelf, 2.12, 0.78, 0.94, 2);
  const herbs = k.group(windowShelf, -0.52, 1.02, 0);
  herbs.scale.setScalar(0.75);
  plant(k, herbs, true);
  books(k, k.group(windowShelf, 0.04, 1.02, 0), 6);
  const westWindow = fixture(windowShelf, [[0, 0, 2.22, 0.87]], {
    approach: [0, 0, 1.31],
    pane: [0.25, 2.23, -0.43],
  });
  obstacles.push(westWindow);

  for (const [wall, start, end] of [
    [walls[0], -13.6, 13.6],
    [walls[3], 1.1, 8.8],
  ] as const) {
    const steps = Math.round((end - start) / 0.7);
    const point = (i: number) =>
      3.44 - Math.sin((Math.PI * (i % 8)) / 8) * 0.23;
    for (let i = 0; i < steps; i++) {
      const dx = (end - start) / steps,
        dy = point(i + 1) - point(i);
      const x = start + i * dx;
      k.box(
        wall,
        "#715b43",
        Math.hypot(dx, dy),
        0.032,
        0.035,
        x + dx / 2,
        point(i) + dy / 2,
        0.22,
        0,
      ).rotation.z = Math.atan2(dy, dx);
      if (i % 2 === 1) {
        k.cylinder(
          wall,
          "#634c36",
          0.037,
          0.04,
          0.09,
          x,
          point(i) - 0.045,
          0.22,
        );
        k.oval(wall, "#ffda89", 0.053, 0.074, 0.053, x, point(i) - 0.13, 0.22);
      }
    }
  }
  surfaces.windowLight(root, -7.0, -6.7, 5.3, 2.6, 0.08);
  surfaces.windowLight(root, 4.85, -6.7, 5.2, 2.65, 0.08);
  surfaces.windowLight(root, -10.95, -4.62, 4, 2.7, 1.52);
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
  const workRug = surfaces.rug(root, "#549685", -3.7, -1.32, 11.8, 8.75);
  const meetingRug = surfaces.rug(root, "#a4a565", 6.3, -4, 6.6, 5.7, 0.046);
  const loungeRug = surfaces.rug(root, "#a4a662", 7, 5.35, 7, 4.6);
  surfaces.rug(root, "#ae614b", -2.7, 4.98, 5.2, 1.22, 0.045);
  surfaces.rug(root, "#b76f55", -12.65, 0, 2.15, 1.57, 0.048);
  const workstations = desks.map(({ x, z }, station) => {
    const group = k.group(root, x, 0.08, z);
    surfaces.contact(root, x, z - 0.2, 3.56, 2.35);
    surfaces.contact(root, x, z - 1.47, 1.78, 1.67);
    workstation(k, group, station);
    return deskFixture(group);
  });
  const receptionGroup = k.group(root, -14, floor.mesh.position.y, 9);
  const reception = receptionDesk(k, receptionGroup, finishes);
  surfaces.contact(
    root,
    -12.3,
    8.0,
    3.84,
    2.34,
  );
  const approvals = approvalDesk(k, k.group(root, -2.7, 0, 6.8));
  const shelvesGroup = k.group(root, -2, 0, -8.2);
  shelves(k, shelvesGroup);
  for (const [x, size] of [
    [-1.12, 0.76],
    [0.87, 0.59],
  ]) {
    const pot = k.group(shelvesGroup, x, 2.42, 0);
    pot.scale.setScalar(size);
    plant(k, pot, true);
  }
  const bookcase = fixture(shelvesGroup, [[0, 0, 3.22, 0.74]], {
    approach: [-0.1, 0, 1.26],
    book: [-0.102, 1.25, 0.263],
  });
  obstacles.push(bookcase);
  const archiveGroup = k.group(root, -5.15, 0, -8.3);
  archive(k, archiveGroup);
  obstacles.push(fixture(archiveGroup, [[0, 0, 2.13, 1.05]], {}));
  surfaces.contact(root, -5.15, -8.3, 2.85, 1.8);
  const records = k.group(root, 12.22, 0, 5.45);
  records.rotation.y = -0.57;
  const musicButton = jukebox(k, records);
  const musicCabinet = fixture(records, [[0, 0.03, 1.29, 0.93]], {
    approach: [-0.65, 0, 1.8],
    button: musicButton,
  });
  obstacles.push(musicCabinet);
  surfaces.contact(root, 12.22, 5.45, 1.98, 1.6);
  const placePlant = (
    x: number,
    z: number,
    scale: number,
    upright: boolean,
  ) => {
    const planter = k.group(root, x, 0, z);
    planter.scale.setScalar(scale);
    plant(k, planter, false, upright);
    const pot = fixture(planter, [[0, 0, 0.75, 0.75]], {
      soil: [0.07, 0.398, -0.18],
      dock: [-0.42, 0, -0.29],
      approach: [-0.29, 0, -0.93],
    });
    obstacles.push(pot);
    surfaces.contact(root, x, z, scale * 1.1, scale);
    return pot;
  };
  for (const [x, z, scale] of [
    [-12.1, -6.75, 1.48],
    [-8.03, -8.12, 1.38],
    [13.28, -8.09, 1.04],
  ])
    placePlant(x, z, scale, x < 0);
  const cornerPlant = placePlant(12.28, 7.34, 1.52, true).group;
  cornerPlant.name = "office-lounge-corner-plant";
  const loungePlant = placePlant(1.95, 6.98, 1.62, false);
  const meeting = meetingTable(k, k.group(root, 6.3, 0, -4));
  const board = whiteboard(k, k.group(root, 6.7, 0, -8.14));
  const printer = k.group(root, -11.8, 0, -8.15);
  printerBench(k, printer);
  obstacles.push(fixture(printer, [[0, 0, 2.7, 1.12]], {}));
  const rack = k.group(root, 0.55, floor.mesh.position.y, -8.23);
  const hardware = serverRack(k, rack);
  const server = fixture(rack, [[0, 0.025, 1.4, 1.15]], { closeup: [0, 1.43, 0.33] });
  obstacles.push(server);
  surfaces.contact(root, rack.position.x, rack.position.z, 1.85, 1.42);
  const pingPongGroup = k.group(root, 7.75, 0, 1.62);
  pingPong(k, pingPongGroup);
  const sportsTable = fixture(pingPongGroup, [[0, 0, 3.34, 1.85]], {});
  obstacles.push(sportsTable);
  surfaces.contact(
    root,
    pingPongGroup.position.x,
    pingPongGroup.position.z,
    4.2,
    2.6,
  );
  const equipmentBack = 13.78;
  const arcadeGroup = k.group(root, equipmentBack - 0.46, 0, 2.1);
  arcadeGroup.rotation.y = -Math.PI / 2;
  arcade(k, arcadeGroup);
  const arcadeCabinet = fixture(arcadeGroup, [[0, 0.04, 1.02, 1.004]], {});
  obstacles.push(arcadeCabinet);
  surfaces.contact(
    root,
    arcadeGroup.position.x,
    arcadeGroup.position.z,
    1.8,
    1.8,
  );
  const water = k.group(root, equipmentBack - 0.435, 0, -4.85);
  water.rotation.y = -Math.PI / 2;
  const pressWater = dispenser(k, water, finishes.glass);
  const cabinet = coffeeBar(k, k.group(root, 11, 0, -8));
  const aquarium = fishTank(
    k,
    k.group(root, equipmentBack - 0.62, 0, -0.1),
    finishes,
  );
  const lounge = breakRoom(k, k.group(root, 7, 0, 5));
  const plantGroup = k.group(root, -13.2, 0, 3.51);
  plantGroup.scale.setScalar(1.35);
  plant(k, plantGroup);
  obstacles.push(fixture(plantGroup, [[0, 0, 0.75, 0.75]], {}));
  for (const [x, z, w, d] of [
    [-2.7, 6.8, 5, 2.65],
    [6.3, -4, 6.25, 3.6],
    [6.2, 5, 4.6, 2.2],
    [9.35, 5.5, 2, 2.5],
    [-2, -8.2, 4.45, 1.7],
    [water.position.x, water.position.z, 1.8, 1.45],
  ])
    surfaces.contact(root, x, z, w, d);
  const landingShadow = k.group(root);
  landingShadow.visible = false;
  surfaces.contact(landingShadow, 0, 0, 1, 1, 0);
  const glasshouse = greenhouse(k, k.group(root, -15.8, 0, 5.5), finishes.dayPane);
  const seasonal = seasonalRoom(k, {
    root, back: walls[0], west: walls[3], greenhouse: glasshouse.group, cornerPlant, desks: workstations.map((desk) => desk.group),
    tables: { meeting: meeting.group, lounge: lounge.tabletop, approvals: approvals.group, reception: reception.group },
  });
  let sky: Weather | OfficeSkin = "clear";
  const carpets = {
    default: [workRug.color.getHex(), meetingRug.color.getHex(), loungeRug.color.getHex()],
    christmas: ["#376d56", "#70794e", "#a14c4e"],
    halloween: ["#705573", "#947052", "#b5724e"],
  } as const;
  return {
    root,
    walls,
    doors,
    entryView: landing,
    clock: clock.center,
    tickClock: clock.tick,
    tickWindow: finishes.tickWindow,
    tickEquipment: hardware.tick,
    tickSeasonal: seasonal.tick,
    setSkin(skin: OfficeSkin) {
      wallPaint.color.set({ default: "#f3dcca", christmas: "#aed2be", halloween: "#ac82a3" }[skin]);
      seasonal.setSkin(skin);
      reception.setSkin(skin);
      const [work, meeting, lounge] = carpets[skin];
      workRug.color.set(work);
      meetingRug.color.set(meeting);
      loungeRug.color.set(lounge);
    },
    get windowScene() { return sky; },
    setSky(period: Daypart, weather: Weather, skin: OfficeSkin) {
      sky = skin === "default" ? weather : skin;
      finishes.setSky(period, weather, skin);
      surfaces.setDaylight(period, weather === "rain" && skin !== "christmas");
    },
    setDaypart(period: Daypart, localTime = false) {
      for (const frame of windows) frame.setDaypart(period);
      clock.setDaypart(period, localTime);
      glasshouse.setDaypart(period);
    },
    obstacles,
    workstations,
    bookcase,
    westWindow,
    loungePlant,
    jukebox: musicCabinet,
    server,
    pingPong: sportsTable,
    arcade: arcadeCabinet,
    reception,
    approvals,
    whiteboard: board,
    meeting,
    coffee: cabinet,
    aquarium,
    lounge,
    glasshouse,
    landingShadow,
    water: dispenserFixture(water),
    pressWater,
    dispose() {
      reception.mailboxes.dispose();
      pressWater.dispose();
      clock.dispose();
      surfaces.dispose();
      floor.dispose();
      windows.forEach((w) => w.dispose());
      finishes.dispose();
    },
  };
}
