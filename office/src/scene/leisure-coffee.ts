import * as T from "three";
import type { createRoom } from "./room";
import type { ModelKit } from "./model";
import {
  actorPoint,
  fitHeldProp,
  handError,
  type Contact,
  type LeisureActor,
  type LeisureMotion,
} from "./leisure-art";

export function coffeeArt(
  room: ReturnType<typeof createRoom>,
  kit: ModelKit,
  root: T.Group,
) {
  const station = room.coffee;
  const docked = station.group.getObjectByName("coffee-cup")!;
  const home = docked.position.clone();
  const stream = kit.cylinder(root, "#73412a", 0.018, 0.014, 1, 0, 0, 0);
  stream.name = "coffee-stream";
  stream.visible = false;
  const cups = new Map<number, T.Object3D>();
  const desks = room.workstations.map(
    (station) => station.group.getObjectByName("desk-mug")!,
  );
  const awayFromDesk = new Map<number, boolean>();
  function updateDesks(runs: readonly LeisureMotion[]) {
    const owners = new Set(
      runs.filter((run) => run.key === "coffee").map((run) => run.actors[0]),
    );
    for (const [index, wasVisible] of awayFromDesk) {
      if (owners.has(index)) continue;
      desks[index].visible = wasVisible;
      awayFromDesk.delete(index);
    }
    for (const index of owners) {
      if (awayFromDesk.has(index)) continue;
      awayFromDesk.set(index, desks[index].visible);
      desks[index].visible = false;
    }
  }
  const handleTurn = new T.Quaternion().setFromAxisAngle(new T.Vector3(0, 1, 0), Math.PI / 2);
  const tiltAxis = new T.Vector3(1, 0, 0);

  function drink(run: LeisureMotion, actor: LeisureActor) {
    const brewing = run.step === "brewing";
    const p = run.progress;
    let cup = cups.get(run.id);
    if (!cup) {
      // The first customer uses the modeled cup. A second can brew while the first drinks.
      cup = cups.size ? docked.clone(true) : docked;
      root.add(cup);
      cups.set(run.id, cup);
    }
    cup.visible = true;
    cup.position.copy(station.point("cup"));
    cup.quaternion.copy(station.group.getWorldQuaternion(new T.Quaternion()));
    const liquid = cup.getObjectByName("coffee-liquid")!;
    liquid.visible = !brewing || p > 0.1;
    const lift = brewing ? T.MathUtils.smoothstep(p, 0.71, 1) : 1;
    const sip =
      !brewing && run.phase === "using" ? Math.sin(Math.PI * p) ** 2 : 0;
    actor.setHandOccupied?.(true);
    actor.setExpression?.(brewing ? "focus" : "happy");
    const forward = brewing ? (1 - lift) * (actor.root.scale.y < 1.15 ? 0.54 : 0.23) : 0;
    actor.setLeisurePose?.(sip * -0.075 + forward * 0.25, 0, 0, 0, forward);
    // Face the handle toward the character's right palm and keep the same rim at the lips.
    const facing = actor.root.getWorldQuaternion(new T.Quaternion());
    const carryBasis = facing
      .clone()
      .multiply(new T.Quaternion().setFromAxisAngle(tiltAxis, -0.47 * sip));
    carryBasis.multiply(handleTurn);
    cup.quaternion.slerp(carryBasis, lift);
    const carried = actorPoint(actor, 0.56, 0.48, 0.40);
    const mouth =
      actor.mouthPoint?.(new T.Vector3()) ?? actorPoint(actor, 0, 0.65, 0.45);
    const rimOffset = cup
      .getObjectByName("coffee-rim")!
      .position.clone()
      .applyQuaternion(carryBasis);
    carried.lerp(mouth.sub(rimOffset), sip);
    // Swing the cup around the rounded belly before the near lip reaches the mouth.
    // The bulge is zero at both endpoints and follows the employee's heading.
    carried.addScaledVector(new T.Vector3(0, 0, 1).applyQuaternion(facing), 0.72 * sip * (1 - sip));
    cup.position.lerp(carried, lift);
    const handle = cup.getObjectByName("coffee-grip")!;
    if (!brewing || p >= 0.71) fitHeldProp(actor, [{ side: "right", node: handle }], cup);
    liquid.position.y =
      0.103 -
      (brewing ? 1 - T.MathUtils.smoothstep(p, 0, 0.7) : 0.35 * sip) * 0.045;

    const flowing = brewing && p >= 0.08 && p < 0.7;
    if (brewing) {
      stream.visible = flowing;
      if (flowing) {
        const spout = station.point("spout");
        const surface = liquid.getWorldPosition(new T.Vector3());
        stream.position.lerpVectors(spout, surface, 0.5);
        stream.scale.y = spout.distanceTo(surface);
      }
    }
    const grip = handle.getWorldPosition(new T.Vector3());
    const pressing = brewing && p < 0.24;
    const button = station.group
      .getObjectByName("coffee-switch")!
      .getWorldPosition(new T.Vector3());
    actor.reach?.(pressing ? button : null, grip, brewing ? "contact" : undefined);
    const contacts: Contact[] = [
      {
        actor: run.actors[0],
        side: "right",
        error: handError(actor, "right", grip),
      },
    ];
    if (pressing)
      contacts.push({
        actor: run.actors[0],
        side: "left",
        error: handError(actor, "left", button),
      });
    return {
      props: flowing ? ["coffee-cup", stream.name] : ["coffee-cup"],
      contacts,
    };
  }

  function reset(id: number) {
    const cup = cups.get(id);
    if (!cup) return;
    cups.delete(id);
    if (cup === docked) {
      station.group.add(docked);
      docked.position.copy(home);
      docked.quaternion.identity();
      docked.getObjectByName("coffee-liquid")!.visible = true;
      docked.getObjectByName("coffee-liquid")!.position.y = 0.103;
    } else cup.removeFromParent();
    // Only one cup may occupy the tray, even if another customer is already drinking.
    docked.visible = cups.size === 0 || [...cups.values()].includes(docked);
    stream.visible = false;
  }
  return { draw: drink, reset, updateDesks };
}
