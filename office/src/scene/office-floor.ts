import { leisurePlaces } from "./leisure-places";
import { Vector3 } from "three";
import type { createRoom } from "./room";
import { bounds, type FloorBox, type FloorPoint } from "./navigation";

export interface Place {
  id: string;
  approach: FloorPoint;
  use: Vector3;
  chair?: FloorBox;
  lookAt?: Vector3;
}

export function officeFloor(room: ReturnType<typeof createRoom>) {
  const boxes = [
    ...room.obstacles,
    room.reception,
    room.approvals,
    room.whiteboard,
    room.water,
    room.coffee,
    room.aquarium,
    room.glasshouse,
  ].flatMap((item) => item.footprint().map(bounds));
  const loungeBoxes = room.lounge.footprint().map(bounds);
  boxes.push(...loungeBoxes);
  const limits = { left: -17.625, right: 14, back: -9, front: 9 };
  // Prevent walking off the landing or greenhouse into the gap beside the building.
  for (const [back, front] of [
    [-9, -1.2],
    [1.2, 3.25],
    [7.75, 9],
  ])
    boxes.push({ left: limits.left, right: -14, back, front });
  const desks = room.workstations.map((desk, i) => {
    const [table, chair] = desk.footprint().map(bounds);
    boxes.push(table, chair);
    return {
      id: "desk-" + i,
      chair,
      use: desk.point("seat"),
      approach: desk.point("approach"),
    };
  });
  const [table, ...chairs] = room.meeting.footprint().map(bounds);
  boxes.push(table, ...chairs);
  const meeting: Place[] = chairs.map((chair, i) => {
    const use = new Vector3(
      (chair.left + chair.right) / 2,
      0.68,
      (chair.back + chair.front) / 2,
    );
    const approach = use.clone();
    approach.x += i < 2 ? -1.47 : 1.47;
    return { id: "meeting-" + i, chair, use, approach };
  });
  function standing(id: string, use: Vector3): Place {
    return { id, use, approach: use };
  }
  // Leave room for a large employee between the bookcase-side waiting place
  // and the server rack directly behind it.
  const meetingWait = [[-5.35, -2.65], [-3.35, -3.85]].map(([x, z], i) =>
    standing(
      "meeting-wait-" + i,
      room.meeting.group.localToWorld(new Vector3(x, 0, z)),
    ),
  );
  const approval = Array.from({ length: 6 }, (_, i) => {
    const p = room.approvals.point("approach");
    p.x -= 1.7 * i;
    return standing("approval-" + i, p);
  });
  // The route planner can reserve a passage through either automatic door.
  // Each simulated step is then stopped at the closed leaves by OfficeTraffic.
  const doorways = {
    entrance: room.doors.entrance.group.localToWorld(new Vector3(0, 0, 0.25)),
    greenhouse: room.doors.greenhouse.group.localToWorld(
      new Vector3(0, 0, 0.25),
    ),
  };
  const outside = room.doors.entrance.group.localToWorld(
    new Vector3(0, 0.08, -2.03),
  );
  return {
    boxes,
    doorways,
    visits: {
      entrance: {
        id: "entrance",
        use: outside,
        approach: room.doors.entrance.group.localToWorld(
          new Vector3(0, 0, 1.62),
        ),
      },
      greenhouse: {
        id: "greenhouse",
        use: room.glasshouse.point("approach"),
        approach: room.doors.greenhouse.group.localToWorld(
          new Vector3(0, 0, 1.62),
        ),
      },
    },
    limits,
    leisure: leisurePlaces(room, loungeBoxes),
    desks,
    meeting,
    presenter: standing(
      "board-presenter",
      room.whiteboard.point("writingPlace"),
    ),
    meetingWait,
    approval,
    waterWait: standing("water-wait", room.water.point("wait")),
    water: standing("water", room.water.point("approach")),
  };
}
