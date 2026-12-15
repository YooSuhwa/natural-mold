import { REST_PALM } from "../characters/moldy/jelly-hand";
import * as T from "three";
import type { WaterBreak } from "./water-break";
import type { createRoom } from "./room";
import { mouthHeight, radiusAt } from "../characters/moldy/surface";

interface Actor {
  root: T.Group;
  bodyPoint?(out: T.Vector3): T.Vector3;
  mouthPoint?(out: T.Vector3): T.Vector3;
  setHandOccupied?(occupied: boolean): void;
  turnForSip?(radians: number | null): void;
  reach?(button: T.Vector3 | null, cup: T.Vector3 | null, contact?: "contact"): void;
}

export function waterProps(
  room: ReturnType<typeof createRoom>,
  cast: readonly Actor[],
) {
  const cup = new T.Group();
  const paper = "#fff0d6",
    print = "#6c9d91";
  const profile = [
    [0, 0, paper],
    [0.09, 0, paper],
    [0.095, 0.006, paper],
    [0.115, 0.145, paper],
    [0.115, 0.147, print],
    [0.116, 0.156, print],
    [0.116, 0.158, paper],
    [0.117, 0.165, paper],
    [0.117, 0.167, print],
    [0.117, 0.171, print],
    [0.118, 0.173, paper],
    [0.123, 0.204, paper],
    [0.129, 0.207, paper],
    [0.131, 0.213, paper],
    [0.128, 0.219, paper],
    [0.122, 0.221, paper],
    [0.116, 0.217, paper],
    [0.113, 0.21, paper],
    [0.085, 0.02, paper],
    [0, 0.02, paper],
  ] as const;
  const cupGeometry = new T.LatheGeometry(
    profile.map(([radius, height]) => new T.Vector2(radius, height)),
    32,
  );
  const palette = profile.map(([, , ink]) => new T.Color(ink));
  const colors = new Float32Array(cupGeometry.attributes.position.count * 3);
  for (let index = 0; index < colors.length / 3; index++) {
    palette[index % palette.length].toArray(colors, index * 3);
  }
  cupGeometry.setAttribute("color", new T.BufferAttribute(colors, 3));
  const vessel = new T.Mesh(
    cupGeometry,
    new T.MeshStandardMaterial({ vertexColors: true, roughness: 0.8 }),
  );
  const liquid = new T.Mesh(
    new T.LatheGeometry(
      [new T.Vector2(1, 0.003), new T.Vector2(0.93, 0), new T.Vector2(0, 0)],
      32,
    ),
    new T.MeshPhysicalMaterial({
      color: 0x81c7db,
      transparent: true,
      opacity: 0.72,
      roughness: 0.16,
      clearcoat: 1,
    }),
  );
  cup.name = "dispenser-cup";
  cup.add(vessel, liquid);
  cup.visible = false;
  const stream = new T.Mesh(
    new T.CylinderGeometry(0.021, 0.028, 1, 12),
    new T.MeshPhysicalMaterial({
      color: 0x91d4e7,
      transparent: true,
      opacity: 0.77,
      roughness: 0.12,
      clearcoat: 1,
    }),
  );
  stream.name = "dispenser-stream";
  stream.visible = false;
  room.root.add(cup, stream);
  const nozzle = room.water.point("nozzle"),
    tray = room.water.point("tray"),
    button = room.water.point("button");
  const atTray = new T.Vector3(nozzle.x, tray.y, nozzle.z);
  const localMouth = new T.Vector3(0, mouthHeight, radiusAt(mouthHeight));
  const mouth = new T.Vector3(),
    rimOffset = new T.Vector3();
  const sipRotation = new T.Quaternion(),
    tiltRotation = new T.Quaternion();
  const tiltAxis = new T.Vector3(1, 0, 0);
  const turnAxis = new T.Vector3(0, 1, 0);
  const turnRotation = new T.Quaternion();
  let cupHolder: number | null = null;
  function changeHolder(next: number | null) {
    if (cupHolder === next) return;
    if (cupHolder !== null) {
      const employee = cast[cupHolder];
      employee.turnForSip?.(null);
      employee.reach?.(null, null);
      employee.setHandOccupied?.(false);
    }
    cupHolder = next;
    if (next !== null) cast[next].setHandOccupied?.(true);
  }
  function draw(action: WaterBreak) {
    const index = action.owner;
    cup.visible = index !== null && action.phase !== "approaching";
    const filling = action.phase === "filling";
    const press = T.MathUtils.smoothstep(action.elapsed, 0, 0.32);
    stream.visible = cup.visible && filling && press === 1;
    room.pressWater(stream.visible);
    changeHolder(cup.visible ? index : null);
    if (!cup.visible || index === null) return;
    const actor = cast[index];
    cup.position.copy(atTray);
    cup.quaternion.identity();
    if (action.phase === "drinking") {
      const lift = T.MathUtils.smoothstep(action.elapsed, 0, 0.55);
      const tilt = -0.55 * T.MathUtils.smoothstep(action.elapsed, 0.32, 1);
      const turn = actor.turnForSip
        ? 2.35 *
          T.MathUtils.smoothstep(action.elapsed, 0.34, 1.24) *
          (1 - T.MathUtils.smoothstep(action.elapsed, 2.55, 3.2))
        : 0;
      actor.turnForSip?.(turn);
      actor.root.getWorldQuaternion(sipRotation);
      sipRotation.multiply(turnRotation.setFromAxisAngle(turnAxis, turn));
      sipRotation.multiply(tiltRotation.setFromAxisAngle(tiltAxis, tilt));
      cup.quaternion.slerp(sipRotation, lift);
      if (actor.mouthPoint) actor.mouthPoint(mouth);
      else actor.root.localToWorld(mouth.copy(localMouth));
      rimOffset.set(0, 0.219, -0.128).applyQuaternion(cup.quaternion);
      cup.position.lerp(mouth.sub(rimOffset), lift);
      // Clear the tray before pivoting so the cup never cuts across the belly.
      cup.position.addScaledVector(rimOffset.set(0, 0, 1).applyQuaternion(sipRotation),
        0.115 * Math.sin(Math.PI * lift));
    }
    const fill =
      filling
        ? T.MathUtils.clamp((action.elapsed - 0.32) / (2.4 - 0.32), 0, 1)
        : Math.max(0, 1 - action.elapsed / 3.2);
    liquid.position.y = 0.02 + 0.16 * fill;
    const innerRadius =
      0.085 + ((0.113 - 0.085) * (liquid.position.y - 0.02)) / 0.19;
    liquid.scale.set(innerRadius, 1, innerRadius);
    const top = liquid.position.y + cup.position.y;
    stream.scale.y = nozzle.y - top;
    stream.position.set(nozzle.x, (nozzle.y + top) / 2, nozzle.z);
    const grip = cup.localToWorld(new T.Vector3(-0.09, 0.11, -0.035));
    // The cup rests on its tray while filling. Reach for it only just before the lift.
    const pickup = filling ? T.MathUtils.smoothstep(action.elapsed, 1.82, 2.36) : 1;
    const push = filling ? press : 1 - press;
    if (pickup < 1 && actor.bodyPoint)
      grip.lerp(actor.bodyPoint(new T.Vector3(REST_PALM.x, REST_PALM.y, REST_PALM.z)), 1 - pickup);
    const hand = push === 1 ? button : push > 0 && actor.bodyPoint
      ? button.clone().lerp(actor.bodyPoint(new T.Vector3(-REST_PALM.x, REST_PALM.y, REST_PALM.z)), 1 - push)
      : null;
    actor.reach?.(hand, pickup > 0 ? grip : null, "contact");
  }
  return {
    draw,
    dispose() {
      room.pressWater(false);
      changeHolder(null);
      for (const mesh of [vessel, liquid, stream]) {
        mesh.geometry.dispose();
        mesh.material.dispose();
      }
      cup.removeFromParent();
      stream.removeFromParent();
    },
    status() {
      return {
        cup: cup.visible,
        stream: stream.visible,
        cupCenter: cup.position.toArray(),
        streamCenter: stream.position.toArray(),
      };
    },
  };
}
