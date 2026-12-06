import { Vector3, type Group } from "three";
import type { createRoom } from "./room";
import type { FloorBox } from "./navigation";
import type { Place } from "./office-floor";

type Room = ReturnType<typeof createRoom>;

function at(group: Group, x: number, z: number, y = 0) {
  return group.localToWorld(new Vector3(x, y, z));
}

export function leisurePlaces(room: Room, loungeBoxes: FloorBox[]) {
  const places: Record<string, Place> = {};
  function spot(
    key: string,
    use: Vector3,
    lookAt: Vector3,
    approach = use,
    chair?: FloorBox,
  ) {
    const place = { id: "leisure-" + key, use, lookAt, approach, chair };
    places[key] = place;
    return place;
  }
  spot("coffee", room.coffee.point("approach"), room.coffee.point("handle"));
  // The two pantry passengers stand in the same line as waiting coffee drinkers.
  for (let index = 0; index < 3; index++) {
    const use = at(room.coffee.group, -0.9, 2.55 + index * 1.8);
    const queue = spot("coffeeQueue" + index, use, room.coffee.point("cup"));
    if (index < 2) places["pantry" + index] = queue;
  }
  spot("shelf", room.bookcase.point("approach"), room.bookcase.point("book"));
  spot(
    "window",
    room.westWindow.point("approach"),
    room.westWindow.point("pane"),
  );
  spot(
    "plant",
    room.loungePlant.point("approach"),
    room.loungePlant.point("soil"),
  );
  spot(
    "aquarium",
    room.aquarium.point("approach"),
    room.aquarium.point("fish"),
  );
  spot("jukebox", room.jukebox.point("approach"), room.jukebox.point("button"));
  spot(
    "massage",
    room.lounge.point("massage"),
    room.lounge.point("massageApproach"),
    room.lounge.point("massageApproach"),
    loungeBoxes[1],
  );
  const sofa = room.lounge.group.worldToLocal(room.lounge.point("sofa"));
  for (const [index, side] of [-1, 1].entries()) {
    // Each entry skirts the coffee table. The recliner narrows the right-hand approach.
    const seat = at(
      room.lounge.group,
      sofa.x + (side < 0 ? -0.85 : 1.18),
      sofa.z - 0.025,
      sofa.y,
    );
    const approach = at(room.lounge.group, side < 0 ? -3.04 : 1.05, 1.385);
    spot(
      "sofa" + index,
      seat,
      room.lounge.point("table"),
      approach,
      loungeBoxes[0],
    );
    spot(
      "arcade" + index,
      at(room.arcade.group, side * 0.82, 1.64),
      at(room.arcade.group, side * 0.24, 0.4, 1.37),
    );
    spot(
      "pingpong" + index,
      at(room.pingPong.group, side * 2.52, 0),
      at(room.pingPong.group, side * 1.62, 0, 1.03),
    );
  }
  for (const [index, desk] of room.workstations.entries())
    spot("visit" + index, at(desk.group, 1.72, -1.58), desk.point("seat"));
  return places;
}
