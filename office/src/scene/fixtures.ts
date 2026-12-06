import { Group, Vector3 } from "three";

type Point = readonly [x: number, y: number, z: number];
type Footprint = readonly [x: number, z: number, width: number, depth: number];

/** Floor rectangles and attachment points use the same origin as the visible model. */
export function fixture<Names extends string>(
  group: Group,
  footprints: readonly Footprint[],
  points: Record<Names, Point>,
) {
  return {
    group,
    footprint() {
      return footprints.map(([x, z, width, depth]) =>
        [
          [-1, -1],
          [1, -1],
          [1, 1],
          [-1, 1],
        ].map(([sx, sz]) =>
          group.localToWorld(
            new Vector3(x + (sx * width) / 2, 0, z + (sz * depth) / 2),
          ),
        ),
      );
    },
    point(name: Names) {
      return group.localToWorld(new Vector3(...points[name]));
    },
  };
}

// Shared with the desk mesh. The two drawer fronts face the employee.
export const deskPedestal = {
  x: 0.87,
  y: 0.16,
  z: -0.04,
  width: 0.53,
  depth: 0.78,
  height: 0.805,
};

export function deskFixture(group: Group) {
  return fixture(
    group,
    [
      [0, 0, 2.5, 1.18],
      [0, -1.47, 1.02, 0.9],
    ],
    {
      approach: [1.46, 0, -1.47],
      seat: [0, 0.68, -1.47],
      paper: [0.05, 1.25, -0.28],
      delivery: [0.96, 1.225, 0.39],
      inbox: [
        deskPedestal.x,
        deskPedestal.y + deskPedestal.height * 0.75,
        deskPedestal.z - deskPedestal.depth / 2,
      ],
    },
  );
}

export const workKeyboard = { x: -0.08, z: -0.41 };

export function dispenserFixture(group: Group) {
  return fixture(group, [[0, 0, 0.9, 0.85]], {
    approach: [0, 0, 1.32],
    wait: [1.2, 0, 3.2],
    button: [0.24, 1.04, 0.641],
    nozzle: [0, 1.04, 0.51],
    tray: [0, 0.595, 0.53],
  });
}
