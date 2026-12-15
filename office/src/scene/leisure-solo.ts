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
import { windowVisit } from "./window-visit";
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
  const visit = windowVisit(room, kit, root);
  const coffee = coffeeArt(room, kit, root);
  const watering = wateringArt(room, kit, root);
  const reading = readingArt(room, kit, root);
  const back = room.lounge.group.getObjectByName("massage-back-hinge")!;
  const foot = room.lounge.group.getObjectByName("massage-foot-hinge")!;
  const backZ = back.position.z;
  const armrests = ["massage-left-grip", "massage-right-grip"].map(
    (name) => room.lounge.group.getObjectByName(name)!,
  );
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
  type Owner = { key: string; actor: number; friend?: number; interrupted: boolean };
  const prior = new Map<number, Owner>();
  const programs = new Map<string, number>();
  let currentMassage = -1;
  let program = 0;
  let active: SoloSnapshot[] = [];

  function release(id: number, owner: Owner) {
    if (owner.key === "coffee") coffee.reset(id);
    if (owner.key === "read" || owner.key === "magazine") reading.reset(id, owner.interrupted);
    if (owner.key === "plant") watering.reset();
    if (owner.key === "jukebox") lamps.visible = false;
    if (owner.key === "massage") {
      back.rotation.z = back.rotation.x = foot.rotation.x = 0;
      back.position.z = backZ;
    }
    if (owner.key === "window") visit.reset();
    if (owner.friend !== undefined) resetLeisureActor(cast[owner.friend]);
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
      actor.reach?.(left, right, touch ? "contact" : undefined);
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
      case "window":
        props.push(...visit.draw(t, actor, cast[run.actors[1]]));
        break;
      case "stretch": {
        const arch = Math.sin(Math.PI * run.progress);
        const spread = 0.72 - 0.32 * arch ** 3 + 0.12 * Math.sin(Math.PI * arch);
        actor.compress?.(0.085 * arch ** 4);
        actor.swaySprout?.(0.13 * wave * arch);
        actor.setExpression?.("happy");
        actor.setLeisurePose?.(
          -0.18 * arch,
          0.12 * wave * arch,
          0.09 * arch,
          0,
        );
        arms(
          actorPoint(actor, -spread, 0.17 + arch, 0.235 - 0.065 * arch),
          actorPoint(actor, spread, 0.17 + arch, 0.235 - 0.065 * arch),
        );
        break;
      }
      case "nap": {
        actor.setExpression?.("sleep");
        const breath = Math.sin(t * 1.55);
        const nod = (0.5 - 0.5 * Math.cos(t * 1.06)) ** 3;
        actor.setLeisurePose?.(
          (0.078 + 0.06 * nod) * ease,
          (-0.19 + 0.018 * breath) * ease,
          (0.17 + 0.017 * breath - 0.029 * nod) * ease,
          0.31 * ease,
        );
        actor.swaySprout?.(ease * (0.055 * breath - 0.1 * nod));
        const desk = room.workstations[run.actors[0]];
        faceStation(actor, desk.point("paper"));
        const left = desk.group.localToWorld(new T.Vector3(-0.38, 1.275, -0.51));
        const right = desk.group.localToWorld(new T.Vector3(0.39, 1.275, -0.51));
        arms(left, right, true);
        break;
      }
      case "massage": {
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
        back.position.z = backZ + 0.085 * ease;
        foot.rotation.x = -0.46 * ease;
        const stage = (a: number, b: number) => T.MathUtils.smoothstep(t, a, b);
        if (currentMassage !== run.id) {
          currentMassage = run.id;
          const id = actor.root.userData.employeeId ?? String(run.actors[0]);
          program = ((programs.get(id) ?? -1) + 1) % 4;
          programs.set(id, program);
        }
        const pulse = Math.sin(t * [12, 5, 16, 9][program]) * ease;
        const bell = (center: number, width: number) =>
          Math.exp(-(((t - center) / width) ** 2));
        const kick = (at: number) => bell(at, 0.098) - 0.45 * bell(at + 0.158, 0.148);
        const aftershock = (at: number) => t < at ? 0 :
          Math.sin((t - at) * 17) * Math.exp(-3.8 * (t - at));
        const comic = program === 0;
        const sleepy = program === 1;
        const ticklish = program === 2;
        const surprise = comic ? 12.72 : sleepy ? 15.14 : ticklish ? 4.12 : 13.91;
        const shock = kick(surprise) * (sleepy ? 0.56 : 0.86) +
          (comic ? kick(3.45) + 0.57 * kick(4.04) : 0);
        const ripple = comic ? stage(4.62, 5.12) * (1 - stage(6.4, 6.95))
          : ticklish ? stage(4.25, 4.72) - stage(5.4, 6) + stage(8.2, 8.6) - stage(10.2, 10.75) : 0;
        const shake = ripple * Math.sin((t - 4.62) * 24);
        const doze = comic ? (stage(7.3, 8.6) - stage(12.2, 12.69)) * 0.09
          : sleepy ? -0.14 * (stage(1, 5) - stage(14.9, 15.25))
          : ticklish ? 0 : 0.125 * Math.sin(t * 1.83) * (stage(1, 3) - stage(12, 13.7));
        if (program === 3) back.rotation.z = doze * 0.42;
        foot.rotation.x -= 0.09 * shock;
        actor.setLeisurePose?.(
          -0.255 * ease + 0.13 * shock + 0.033 * shake,
          doze + 0.006 * pulse + 0.036 * shake - 0.075 * shock,
          0.036 + 0.006 * pulse + 0.082 * shock + 0.026 * Math.abs(shake) + 0.01 * wave,
          0.05 * Math.sin(t * 1.2) * ease,
        );
        actor.setExpression?.(t < 1.15 || t >= 17.38 ? "neutral"
          : Math.abs(t - surprise - 0.18) < 0.23 ? "surprised"
          : sleepy ? t < 15.5 ? "sleep" : "wink"
          : ticklish ? ripple > 0.1 ? "wink" : t < 4 ? "think" : t > 11 ? "sleep" : "happy"
          : program === 3 ? t > 14.6 ? "wink" : doze > 0.08 ? "think" : "happy"
          : t < 3.4 || (t >= 7.61 && t < 12.68) || t >= 16.5 ? "sleep"
          : t < 3.96 || (t >= 4.58 && t < 5.33) || (t >= 12.68 && t < 13.27) ? "surprised"
          : t < 4.58 || (t >= 13.27 && t < 14.1) ? "think"
          : t >= 6.89 && t < 7.61 ? "wink" : "happy");
        actor.swaySprout?.(0.05 * wave + 0.32 * aftershock(17.35) + (comic ?
          0.72 * aftershock(3.52) - 0.51 * aftershock(4.1) : 0)
          + 0.76 * aftershock(surprise + 0.08) + 0.38 * ripple * Math.sin((t - 4.72) * 24) - doze);
        const [left, right] = armrests.map((grip) => grip.getWorldPosition(new T.Vector3()));
        arms(left, right, true);
        break;
      }
      case "fishtank": {
        const trace = T.MathUtils.smoothstep(t, 1.2, 3.2) * (1 - T.MathUtils.smoothstep(t, 7, 9.6));
        const hand = actorPoint(actor, 0.41 + trace * wave * 0.15, 0.51, 0.53 + 0.04 * wave);
        room.aquarium.followHand(hand, trace);
        const target = room.aquarium.watchTarget(new T.Vector3());
        faceStation(actor, target);
        actor.lookAtPoint?.(target);
        actor.setLeisurePose?.(0.115 * ease, 0, 0.025 * wave, 0);
        actor.setExpression?.("happy");
        arms(null, hand);
        break;
      }
      case "jukebox": {
        const button = room.jukebox.point("button");
        faceStation(actor, button);
        const release = T.MathUtils.smoothstep(t, 1.05, 1.44);
        const pushing = release < 1;
        actor.setHandOccupied?.(pushing);
        actor.setExpression?.(pushing ? "focus" : "happy");
        actor.setLeisurePose?.(
          0.12 * (1 - release),
          pushing ? 0 : Math.sin(t * 5) * 0.08,
          pushing ? 0 : Math.abs(Math.sin(t * 5)) * 0.055,
          0,
          0.18 * (1 - release),
        );
        arms(
          null,
          button.lerp(actorPoint(actor, 0.48, 0.37 + 0.12 * wave, 0.31), release),
          release === 0,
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
      const carrying =
        (run.key === "coffee" && run.step === "sipping") ||
        (run.key === "read" && run.step === "reading") ||
        (run.key === "plant" && run.step !== "lifting");
      if (run.phase !== "using" && !carrying) continue;
      prior.set(run.id, {
        key: run.key, actor: run.actors[0], friend: run.actors[1],
        interrupted: run.step === "reading" && run.phase === "using" && run.progress < 0.98,
      });
      let result;
      if (run.key === "coffee") {
        const friend = run.step === "sipping" && run.progress > 0.71 ? cast.find(other =>
          other !== actor && other.root.visible && !!other.root.userData.employeeId &&
          actor.root.position.distanceTo(other.root.position) < 4.3) : undefined;
        result = coffee.draw(run, actor, friend);
      }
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
    settle: coffee.settle,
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
