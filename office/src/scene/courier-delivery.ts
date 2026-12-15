import { Euler, Group, MathUtils, Quaternion, Vector3 } from "three";
import type { pigeon } from "./courier";
import type { OfficeSkin } from "./office-skin";

interface Notice {
  key: string;
  target: Vector3;
  origin?: { position: Vector3; orientation: Quaternion; scale: number };
  resumeAt?: number;
}
type Reaction = "waiting" | "received" | "failed" | "proud";
type Phase = "idle" | "pickup" | "pointing" | "flying" | "drop" | "returning";

const take = 0.65;
const point = 1.3;
const takeoff = 1.55;
const landing = 3.8;
const release = 3.39;
const returnAt = 4.14;
const end = 6;
const ease = MathUtils.smoothstep;

export function courierDelivery(
  bird: ReturnType<typeof pigeon>,
  mail: Group,
  dressPost: (letter: Group, skin: OfficeSkin) => void,
) {
  const perch = bird.rig.parent!;
  const rest = bird.rig.position.clone();
  const restRotation = bird.rig.quaternion.clone();
  const counter = mail.parent!;
  const paperAt = mail.position.clone();
  const paperRotation = mail.quaternion.clone();
  const corner = new Vector3(-0.17, 0.135, 0.019);
  const deskCorner = new Vector3();
  const slot = new Vector3(), offered = new Vector3();
  const pickupAt = new Vector3();
  const aisle = new Vector3();
  const pickupRotation = new Quaternion();
  const aimRotation = new Quaternion();
  const flightRotation = new Quaternion();
  const landRotation = new Quaternion();
  const upright = new Quaternion().setFromEuler(new Euler(0.09, 0.06, -0.08, "YXZ"));
  const hoverAt = new Vector3();
  const returnRotation = new Quaternion();
  const flat = perch.quaternion.clone().invert().multiply(paperRotation);
  const beakFacing = new Quaternion();
  const releasePoint = new Vector3();
  const flutter = new Quaternion();
  const roll = new Vector3(0, 0, 1);
  const flatInBeak = new Quaternion();
  const uprightInBeak = new Quaternion().setFromEuler(
    new Euler(0.1, 0.56, -0.18),
  );
  const scratch = new Vector3();
  const landingAt = new Vector3();
  const contactPoint = new Vector3();
  const desk = new Vector3();
  const angles = new Euler(0, 0, 0, "YXZ");
  const deposited = new Map<string, Group>();
  const dropped = new Set<string>();
  let pending: Notice[] = [];
  let active: string | null = null;
  let live = false;
  let seconds = 0;
  let started = 0;
  let drops = 0;
  let phase: Phase = "idle";
  let reaction: Reaction | undefined;
  let queuedReaction: Reaction | undefined;
  let reactionTime = 0;
  let fromMailbox = false;
  let pickupScale = 1;

  function react(signal: Reaction) {
    if (active) {
      queuedReaction = signal;
      return;
    }
    reaction = signal;
    reactionTime = 0;
  }

  function act(elapsed: number, dt: number) {
    bird.tick(elapsed);
    bird.rig.position.copy(rest);
    bird.rig.quaternion.copy(restRotation);
    if (!live || !dt) {
      reaction = queuedReaction = undefined;
      bird.spread(0);
      return;
    }
    if (!reaction) {
      const hello = Math.sin(Math.PI * ease(elapsed, 0.22, 1.68));
      bird.spread(hello * (0.58 + 0.16 * Math.sin(elapsed * 13)));
      return;
    }
    reactionTime += dt;
    const t = reactionTime;
    const beat = (start: number, length: number) => Math.sin(Math.PI * ease(t, start, start + length));
    const first = beat(0, 0.42), second = beat(0.32, 0.45);
    if (reaction === "failed") {
      // Recoil, a double take, then a lopsided shrug.
      bird.rig.position.y += 0.19 * first;
      bird.rig.rotation.x -= 0.32 * first;
      bird.rig.rotation.y += 0.33 * Math.sin(t * 16) * beat(0.18, 0.83);
      bird.rig.rotation.z += 0.34 * beat(0.71, 0.81);
      bird.emote(beat(0.04, 1.12), 0, first + 0.72 * second, -0.19 * second + 0.11 * beat(0.73, 0.54));
      bird.spread(first + 0.86 * beat(0.72, 0.82));
    } else if (reaction === "waiting") {
      bird.rig.rotation.z += 0.41 * first - 0.35 * second;
      bird.rig.rotation.y += 0.56 * beat(0.49, 0.88);
      bird.rig.rotation.x += 0.24 * beat(0.78, 0.53);
      bird.emote(0, 0, second, 0.12 * (second - first));
      bird.spread(0.55 * second);
    } else if (reaction === "received") {
      bird.rig.position.y += 0.12 * first + 0.08 * second;
      bird.rig.rotation.x += 0.32 * second - 0.13 * first;
      bird.emote(0, beat(0.41, 0.33), first + second, 0.12 * first);
      bird.spread(0.81 * first + 0.49 * second);
    } else {
      bird.rig.rotation.x -= 0.21 * beat(0, 0.82);
      bird.rig.rotation.z += 0.19 * second;
      bird.emote(0, beat(0.28, 0.5), second, -0.11 * second);
      bird.spread(0.94 * beat(0.12, 0.94));
    }
    if (t >= 1.55) reaction = undefined;
  }

  function putBack() {
    if (mail.parent !== counter) counter.add(mail);
    mail.scale.setScalar(1);
    mail.position.copy(paperAt);
    mail.quaternion.copy(paperRotation);
    mail.visible = !live;
  }
  function restPose() {
    putBack();
    bird.rig.position.copy(rest);
    bird.rig.quaternion.copy(restRotation);
    bird.spread(0);
    phase = "idle";
    active = null;
    seconds = 0;
  }
  function begin(notice: Notice) {
    reaction = undefined;
    bird.tick(0);
    bird.spread(0);
    bird.rig.position.copy(rest);
    if (!notice.resumeAt) started++;
    active = notice.key;
    phase = "pickup";
    bird.sampleLetter.visible = false;
    fromMailbox = !!notice.origin;
    pickupScale = notice.origin?.scale ?? 1;
    if (notice.origin) {
      const { position, orientation } = notice.origin;
      counter.worldToLocal(mail.position.copy(position));
      counter.getWorldQuaternion(mail.quaternion).invert().multiply(orientation);
      // The sorter slides the letter out first so the bird can reach even the
      // lowest row without putting its feet through the counter.
      slot.copy(mail.position);
      offered.set(0, 0.19, 0.37).applyQuaternion(mail.quaternion).add(slot);
      mail.position.copy(offered);
      aisle.set(0, 0, 1).applyQuaternion(orientation)
        .applyQuaternion(perch.getWorldQuaternion(beakFacing).invert());
    }
    mail.visible = true;
    mail.scale.setScalar(pickupScale);
    bird.tick(0);
    perch.worldToLocal(mail.localToWorld(deskCorner.copy(corner)));
    if (fromMailbox) mail.position.copy(slot);
    const yaw = Math.atan2(deskCorner.x - rest.x, deskCorner.z - rest.z);
    // Approach the pigeonholes from the open aisle, with the beak facing the rack.
    pickupRotation.setFromEuler(fromMailbox
      ? angles.set(0.77, Math.atan2(-aisle.x, -aisle.z), 0)
      : angles.set(1.28, yaw, 0));
    bird.rig.quaternion.copy(pickupRotation);
    const billAt = perch.worldToLocal(bird.beak.getWorldPosition(scratch));
    pickupAt.copy(rest).add(deskCorner).sub(billAt);
    bird.rig.quaternion.copy(restRotation);
    perch.worldToLocal(desk.copy(notice.target));
    const facing = Math.atan2(desk.x - rest.x, desk.z - rest.z) - Math.PI / 2;
    aimRotation.setFromEuler(angles.set(-0.09, facing + 0.18, -0.065));
    flightRotation.setFromEuler(angles.set(0.22, facing + Math.PI / 2, 0));
    landRotation.setFromEuler(angles.set(0.96, facing + Math.PI / 2, 0));
    returnRotation.setFromEuler(angles.set(-0.12, facing - Math.PI / 2, 0));
    releasePoint.copy(desk);
    releasePoint.y += 0.55;
    contactPoint.copy(corner).applyQuaternion(flat).add(releasePoint);
    bird.rig.quaternion.copy(landRotation);
    landingAt.copy(rest).add(contactPoint).sub(perch.worldToLocal(bird.beak.getWorldPosition(scratch)));
    // Ease away from the tray as soon as the bill releases the letter.
    hoverAt.copy(landingAt);
    perch.localToWorld(hoverAt);
    hoverAt.z += 0.58;
    hoverAt.y += 0.19;
    perch.worldToLocal(hoverAt);
    bird.rig.quaternion.copy(restRotation);
    // Rebuild the contact pose from the newly authorized mailbox and desk.
    // The first tick will interpolate the rest of the current phase.
    seconds = notice.resumeAt ?? 0;
    if (seconds >= take) collect();
    if (seconds >= takeoff) present(1);
  }
  function clearRack(progress: number, folding = false) {
    const arc = Math.sin(Math.PI * progress);
    bird.rig.position.addScaledVector(aisle, 1.24 * arc);
    bird.rig.position.y += 1.04 * arc;
    const flap = arc * (0.66 + 0.29 * Math.sin(seconds * 19));
    bird.spread(folding ? flap * (1 - ease(progress, 0.42, 0.72)) : flap, true);
  }
  function dip(progress: number) {
    bird.rig.position.lerpVectors(rest, pickupAt, progress);
    if (fromMailbox) {
      clearRack(progress);
      mail.position.lerpVectors(slot, offered, ease(progress, 0.1, 0.97));
    } else bird.rig.position.y += Math.sin(Math.PI * progress) * 0.09;
    bird.rig.quaternion.slerpQuaternions(
      restRotation,
      pickupRotation,
      progress,
    );
  }
  function collect() {
    dip(1);
    bird.beak.attach(mail);
    mail.visible = true;
    flatInBeak.copy(mail.quaternion);
  }
  function present(progress: number) {
    bird.rig.position.lerpVectors(pickupAt, rest, progress);
    bird.rig.position.y += Math.sin(Math.PI * progress) * 0.18;
    bird.rig.quaternion.slerpQuaternions(pickupRotation, aimRotation, progress);
    if (fromMailbox) clearRack(progress, true);
    if (!fromMailbox || progress >= 0.72) bird.spread(fromMailbox ? ease(progress, 0.72, 1) : progress);
    mail.quaternion.slerpQuaternions(flatInBeak, uprightInBeak, progress);
    mail.scale.setScalar(MathUtils.lerp(pickupScale, 1, progress));
    mail.position.copy(corner).applyQuaternion(mail.quaternion).multiplyScalar(-mail.scale.x);
  }
  function fly(start: Vector3, target: Vector3, progress: number) {
    const wave = Math.sin(progress * Math.PI);
    bird.rig.position.lerpVectors(start, target, progress);
    const flap = Math.sin(seconds * 19);
    bird.rig.position.y += wave * (2.47 + 0.052 * flap);
    bird.rig.position.x += wave * (target.z - start.z) * 0.095;
    bird.rig.position.z -= wave * (target.x - start.x) * 0.095;
    bird.spread((0.6 + 0.38 * flap) * ease(wave, 0, 0.24), true);
  }

  function drop() {
    if (!active || dropped.has(active)) return;
    for (const [key, envelope] of deposited) {
      if (envelope.position.distanceToSquared(desk) > 1e-8) continue;
      envelope.removeFromParent();
      deposited.delete(key);
    }
    const delivered = mail.clone();
    delivered.name = "delivered-work-envelope";
    delivered.userData.officeAssignmentId = active;
    delivered.position.copy(desk);
    delivered.quaternion.copy(flat);
    perch.add(delivered);
    deposited.set(active, delivered);
    dropped.add(active);
    drops++;
    putBack();
  }
  return {
    react,
    setSkin(skin: OfficeSkin) {
      bird.setSkin(skin);
      dressPost(mail, skin);
      for (const delivered of deposited.values()) dressPost(delivered, skin);
    },
    dispatch(key: string, target: Vector3, origin?: Notice["origin"], resumeAt?: number) {
      if (key === active || dropped.has(key) || pending.some((item) => item.key === key)) return;
      const notice = { key, target: target.clone(), origin, resumeAt };
      if (active) pending.push(notice);
      else begin(notice);
    },
    retainDeliveries(authorized: ReadonlySet<string>) {
      live = true;
      if (!authorized.size && active) queuedReaction = undefined;
      bird.sampleLetter.visible = false;
      if (!active) mail.visible = false;
      pending = pending.filter((item) => authorized.has(item.key));
      if (active && !authorized.has(active)) restPose();
      for (const key of dropped) if (!authorized.has(key)) dropped.delete(key);
      for (const [key, envelope] of deposited) {
        if (authorized.has(key)) continue;
        envelope.removeFromParent();
        deposited.delete(key);
      }
    },
    tick(elapsed: number, dt = 0) {
      if (!active && pending.length && dt > 0) begin(pending.shift()!);
      if (!active) {
        act(elapsed, dt);
        return;
      }
      if (dt <= 0) return;
      const previous = seconds;
      seconds += dt;
      if (seconds < take) {
        dip(ease(seconds, 0, take));
        return;
      }
      if (previous < take) collect();
      if (seconds < takeoff) {
        phase = "pointing";
        present(ease(seconds, take, point));
        return;
      }
      if (seconds < release) {
        phase = "flying";
        const progress = ease(seconds, takeoff, release);
        fly(rest, landingAt, progress);
        if (seconds < takeoff + 0.17)
          bird.spread(1 - ease(seconds, takeoff, takeoff + 0.17));
        bird.rig.quaternion.slerpQuaternions(aimRotation, flightRotation, Math.min(1, progress * 5));
        bird.rig.quaternion.slerp(landRotation, ease(progress, 0.78, 1));
        bird.beak.getWorldQuaternion(beakFacing).invert().multiply(perch.getWorldQuaternion(flutter)).multiply(flat);
        mail.quaternion.slerpQuaternions(uprightInBeak, beakFacing, ease(progress, 0.58, 1));
        mail.position.copy(corner).applyQuaternion(mail.quaternion).negate();
        return;
      }
      if (seconds < returnAt) {
        const u = ease(seconds, release, landing + 0.17);
        bird.rig.position.lerpVectors(landingAt, hoverAt, u);
        bird.rig.quaternion.slerpQuaternions(landRotation, upright, u);
        const flap = 0.5 + 0.33 * Math.sin((seconds - release) * 21);
        const lift = ease(seconds, release, release + 0.09);
        const fold = ease(seconds, returnAt - 0.13, returnAt);
        bird.spread(flap * lift * (1 - fold), true);
      }
      if (seconds < landing) {
        phase = "flying";
        // Brake above the desk and let the paper settle on the free corner.
        const u = (seconds - release) / (landing - release);
        const wave = Math.sin(Math.PI * u);
        bird.rig.position.y += 0.095 * wave;
        if (mail.parent !== perch) perch.add(mail);
        mail.position.lerpVectors(releasePoint, desk, u * u);
        mail.position.x -= wave * 0.065;
        mail.quaternion.copy(flat).multiply(flutter.setFromAxisAngle(roll, 0.17 * wave));
        return;
      }
      if (previous < landing) drop();
      if (seconds < returnAt) {
        phase = "drop";
      } else if (seconds < end) {
        phase = "returning";
        const progress = ease(seconds, returnAt, end);
        fly(hoverAt, rest, progress);
        bird.rig.quaternion.slerpQuaternions(upright, returnRotation, ease(progress, 0, 0.17));
        bird.rig.quaternion.slerp(restRotation, ease(progress, 0.53, 1));
      } else {
        restPose();
        react(queuedReaction ?? "proud");
        queuedReaction = undefined;
      }
    },
    courierTracking() {
      if (!active || phase === "returning") return null;
      return {
        position: bird.rig.getWorldPosition(new Vector3()),
        approach: ease(seconds, takeoff + 0.15, release - 0.1),
      };
    },
    courierState() {
      return {
        active,
        seconds,
        pending: pending.map((item) => item.key),
        phase,
        started,
        drops,
        reaction: reaction ?? "idle",
        mailAtBeak: mail.parent === bird.beak,
      };
    },
  };
}
