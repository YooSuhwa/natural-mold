import * as T from "three";
import type { createRoom } from "./room";
import { ModelKit } from "./model";
import { pairKeys, type LeisureRunView } from "./leisure";
import {
  actorPoint,
  faceStation,
  handError,
  resetLeisureActor,
  type Contact,
  type LeisureActor,
} from "./leisure-art";
import { coffeeArt } from "./leisure-coffee";
import { wateringArt } from "./leisure-watering";
import { readingArt } from "./leisure-reading";

type SoloSnapshot = {
  id: number;
  key: string;
  step: string;
  actors: number[];
  props: string[];
  contacts: Contact[];
};

export function soloLeisureArt(
  room: ReturnType<typeof createRoom>,
  cast: readonly LeisureActor[],
) {
  const kit = new ModelKit();
  const root = kit.group(room.root);
  root.name = "personal-leisure";
  const coffee = coffeeArt(room, kit, root);
  const watering = wateringArt(room, kit, root);
  const reading = readingArt(room, kit, root);
  const fish = ["aquarium-fish-a", "aquarium-fish-b"].map((name) => {
    const model = room.aquarium.group.getObjectByName(name)!;
    return { model, center: model.position.clone(), yaw: model.rotation.y };
  });
  const back = room.lounge.group.getObjectByName("massage-back-hinge")!;
  const foot = room.lounge.group.getObjectByName("massage-foot-hinge")!;
  const backZ = back.position.z;
  const lamps = kit.group(root);
  lamps.name = "jukebox-playing";
  lamps.position.copy(room.jukebox.point("button"));
  lamps.quaternion.copy(
    room.jukebox.group.getWorldQuaternion(new T.Quaternion()),
  );
  const bulbs = [-1, 0, 1].map((i) =>
    kit.oval(lamps, "#f2c479", 0.035, 0.023, 0.026, i * 0.17, 0.008, 0.094),
  );
  lamps.visible = false;
  const prior = new Map<number, { key: string; actor: number }>();
  let active: SoloSnapshot[] = [];

  function release(id: number, owner: { key: string; actor: number }) {
    if (owner.key === "coffee") coffee.reset(id);
    if (owner.key === "read" || owner.key === "magazine") reading.reset(id);
    if (owner.key === "plant") watering.reset();
    if (owner.key === "jukebox") lamps.visible = false;
    if (owner.key === "massage") {
      back.rotation.x = foot.rotation.x = 0;
      back.position.z = backZ;
    }
    if (owner.key === "fishtank")
      for (const { model, center, yaw } of fish) {
        model.position.copy(center);
        model.rotation.y = yaw;
      }
    resetLeisureActor(cast[owner.actor]);
    prior.delete(id);
  }

  function rest(run: LeisureRunView, actor: LeisureActor) {
    const contacts: Contact[] = [];
    const props: string[] = [];
    const t = run.seconds;
    const ease = Math.min(
      T.MathUtils.smoothstep(run.progress, 0, 0.09),
      1 - T.MathUtils.smoothstep(run.progress, 0.92, 1),
    );
    const wave = Math.sin(t * 1.55);
    const arms = (
      left: T.Vector3 | null,
      right: T.Vector3 | null,
      touch = false,
    ) => {
      actor.reach?.(left, right);
      if (!touch) return;
      if (left)
        contacts.push({
          actor: run.actors[0],
          side: "left",
          error: handError(actor, "left", left),
        });
      if (right)
        contacts.push({
          actor: run.actors[0],
          side: "right",
          error: handError(actor, "right", right),
        });
    };
    actor.setHandOccupied?.(run.key !== "fishtank");
    switch (run.key) {
      case "window": {
        const pane = room.westWindow.point("pane");
        faceStation(actor, pane);
        actor.setExpression?.("think");
        actor.setLeisurePose?.(-0.1 * ease, 0, 0, 0.2 * wave * ease);
        const pointing =
          T.MathUtils.smoothstep(t, 2, 3) *
          (1 - T.MathUtils.smoothstep(t, 5, 6));
        const hand = actorPoint(actor, 0.52, 0.25, 0.19);
        hand.lerp(actorPoint(actor, 0.39, 0.91, 0.58), pointing);
        arms(null, hand);
        break;
      }
      case "stretch": {
        const arch = Math.sin(Math.PI * run.progress);
        actor.setExpression?.("happy");
        actor.setLeisurePose?.(
          -0.18 * arch,
          0.12 * wave * arch,
          0.09 * arch,
          0,
        );
        arms(
          actorPoint(actor, -0.5 - 0.035 * arch, 0.28 + arch, 0.16),
          actorPoint(actor, 0.5 + 0.035 * arch, 0.28 + arch, 0.16),
        );
        break;
      }
      case "nap": {
        actor.setExpression?.("sleep");
        actor.setLeisurePose?.(
          0.43 * ease,
          -0.09 * ease,
          -0.12 * ease + 0.012 * wave,
          0,
        );
        const paper = room.workstations[run.actors[0]].point("paper");
        faceStation(actor, paper);
        const left = paper.clone().add(new T.Vector3(-0.22, 0.025, -0.06));
        const right = paper.clone().add(new T.Vector3(0.2, 0.025, -0.06));
        arms(left, right, true);
        break;
      }
      case "massage": {
        // The chair faces local +Z, irrespective of the direction used to enter it.
        const seat = room.lounge.point("massage");
        faceStation(
          actor,
          seat
            .clone()
            .add(
              new T.Vector3(0, 0, 1).applyQuaternion(
                room.lounge.group.quaternion,
              ),
            ),
        );
        back.rotation.x = -0.27 * ease;
        back.position.z = backZ + 0.29 * ease;
        foot.rotation.x = -0.46 * ease;
        const pulse = ease * Math.sin(t * 18);
        actor.setLeisurePose?.(-0.28 * ease, 0.011 * pulse, 0.013 * pulse, 0);
        actor.setExpression?.("sleep");
        const left = room.lounge.group.localToWorld(
          new T.Vector3(2.35 - 0.411, 0.97, 0.32),
        );
        const right = room.lounge.group.localToWorld(
          new T.Vector3(2.35 + 0.411, 0.97, 0.32),
        );
        arms(left, right, true);
        break;
      }
      case "fishtank": {
        fish.forEach(({ model, center, yaw }, i) => {
          const phase = t * 1.45 + i * Math.PI;
          model.position.copy(center);
          model.position.z += 0.22 * Math.sin(phase);
          model.position.y += 0.047 * Math.sin(phase * 1.8);
          model.rotation.y = yaw + Math.sin(phase * 2.7) * 0.23;
        });
        const target = fish[0].model.getWorldPosition(new T.Vector3());
        faceStation(actor, target);
        actor.setLeisurePose?.(0.115 * ease, 0, 0.025 * wave, 0);
        actor.setExpression?.("happy");
        arms(null, actorPoint(actor, 0.41, 0.51, 0.53 + 0.04 * wave));
        break;
      }
      case "jukebox": {
        const button = room.jukebox.point("button");
        faceStation(actor, button);
        const pushing = t < 1.25;
        actor.setHandOccupied?.(pushing);
        actor.setExpression?.(pushing ? "focus" : "happy");
        actor.setLeisurePose?.(
          pushing ? 0.12 : 0,
          pushing ? 0 : Math.sin(t * 5) * 0.08,
          pushing ? 0 : Math.abs(Math.sin(t * 5)) * 0.055,
          0,
          pushing ? 0.22 : 0,
        );
        arms(
          null,
          pushing ? button : actorPoint(actor, 0.48, 0.37 + 0.12 * wave, 0.31),
          pushing,
        );
        lamps.visible = t > 0.45;
        if (lamps.visible) {
          bulbs.forEach((bulb, i) => {
            bulb.visible = Math.sin(t * 6 + i * 2) > -0.5;
          });
          props.push(lamps.name);
        }
        break;
      }
    }
    return { props, contacts };
  }

  function releaseFinished(runs: readonly LeisureRunView[]) {
    coffee.updateDesks(runs);
    for (const [id, owner] of prior)
      if (!runs.some((r) => r.id === id)) release(id, owner);
  }
  function draw(runs: readonly LeisureRunView[]) {
    releaseFinished(runs);
    const personal = runs.filter(
      (r) => r.key !== "water" && !pairKeys.includes(r.key),
    );
    active = [];
    for (const run of personal) {
      const actor = cast[run.actors[0]];
      if (!actor || run.phase === "queued") continue;
      // Only the acquired book, mug or can follows its owner between stations.
      const carrying =
        (run.key === "coffee" && run.step === "sipping") ||
        (run.key === "read" && run.step === "reading") ||
        (run.key === "plant" && run.step !== "lifting");
      if (run.phase !== "using" && !carrying) continue;
      prior.set(run.id, { key: run.key, actor: run.actors[0] });
      let result;
      if (run.key === "coffee") result = coffee.draw(run, actor);
      else if (run.key === "plant") result = watering.draw(run, actor);
      else if (run.key === "read" || run.key === "magazine")
        result = reading.draw(run, actor);
      else result = rest(run, actor);
      active.push({
        id: run.id,
        key: run.key,
        step: run.step,
        actors: run.actors.slice(),
        ...result,
      });
    }
  }
  return {
    draw,
    release: releaseFinished,
    snapshot: () => ({ active }),
    dispose() {
      coffee.updateDesks([]);
      for (const [id, owner] of prior) release(id, owner);
      root.removeFromParent();
      kit.dispose();
      active = [];
    },
  };
}
