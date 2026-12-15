import { Group, Vector3, type Object3D } from "three";
import type { Expression } from "@moldy/room-client/appearance";
import type { Place } from "./office-floor";

export interface LeisureActor {
  root: Group;
  lookAtPoint?(target: Vector3 | null): void;
  compress?(amount: number): void;
  swaySprout?(angle: number): void;
  reach?(left: Vector3 | null, right: Vector3 | null, contact?: "contact"): void;
  mouthPoint?(out: Vector3): Vector3;
  handPoint?(side: "left" | "right", out: Vector3): Vector3;
  reachableHandPoint?(side: "left" | "right", out: Vector3): Vector3;
  bodyPoint?(out: Vector3): Vector3;
  setHandOccupied?(occupied: boolean): void;
  setExpression?(expression: Expression): void;
  setLeisurePose?(pitch: number, roll: number, bob: number, yaw: number, lean?: number): void;
}

export function fitHeldProp(
  actor: LeisureActor,
  grips: readonly { side: "left" | "right"; node: Object3D }[],
  prop: Object3D,
) {
  if (!actor.reachableHandPoint || !prop.parent) return;
  const target = new Vector3(), reachable = new Vector3(), world = new Vector3();
  const rounds = grips.length === 1 ? 2 : 4;
  for (let i = 0; i < rounds; i++) {
    for (const { side, node } of grips) {
      node.getWorldPosition(target);
      actor.reachableHandPoint(side, reachable.copy(target));
      if (reachable.distanceToSquared(target) < 1e-10) continue;
      prop.getWorldPosition(world).add(reachable.sub(target));
      prop.position.copy(prop.parent.worldToLocal(world));
    }
  }
}

export interface LeisureMotion {
  id: number;
  key: string;
  phase: "queued" | "approaching" | "using";
  step: string;
  progress: number;
  seconds: number;
  actors: readonly number[];
  places: readonly Place[];
}

export interface Contact {
  actor: number;
  side: "left" | "right";
  error: number | null;
}

export function faceStation(actor: LeisureActor, target: Vector3) {
  const dx = target.x - actor.root.position.x,
    dz = target.z - actor.root.position.z;
  if (Math.hypot(dx, dz) > 0.001) actor.root.rotation.y = Math.atan2(dx, dz);
}

export function actorPoint(
  actor: LeisureActor,
  x: number,
  y: number,
  z: number,
) {
  const v = new Vector3(x, y, z);
  return actor.bodyPoint ? actor.bodyPoint(v) : actor.root.localToWorld(v);
}

export function handError(
  actor: LeisureActor,
  side: "left" | "right",
  target: Vector3,
) {
  return actor.handPoint
    ? actor.handPoint(side, new Vector3()).distanceTo(target)
    : null;
}

export function resetLeisureActor(actor: LeisureActor) {
  actor.lookAtPoint?.(null);
  actor.compress?.(0);
  actor.swaySprout?.(0);
  actor.setLeisurePose?.(0, 0, 0, 0);
  actor.setExpression?.("neutral");
  actor.reach?.(null, null);
  actor.setHandOccupied?.(false);
}
