import { Euler, Group, MathUtils, Quaternion, Vector3 } from "three";
import type { pigeon } from "./courier";
import type { OfficeSkin } from "./office-skin";

interface Notice {
  key: string;
  target: Vector3;
  origin?: Vector3;
}
type Phase = "idle" | "pickup" | "pointing" | "flying" | "drop" | "returning";

const take = 0.65;
const point = 1.3;
const takeoff = 1.55;
const landing = 3.8;
const returnAt = 4.05;
const end = 6;
const ease = MathUtils.smoothstep;

/** The authorized reader supplies cues. This controller only moves the physical letter. */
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
  const pickupAt = new Vector3();
  const pickupRotation = new Quaternion();
  const aimRotation = new Quaternion();
  const flightRotation = new Quaternion();
  const landRotation = new Quaternion();
  const returnRotation = new Quaternion();
  const flat = paperRotation.clone();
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

  function putBack() {
    if (mail.parent !== counter) counter.add(mail);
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
    started++;
    active = notice.key;
    phase = "pickup";
    bird.sampleLetter.visible = false;
    if (notice.origin) mail.position.copy(counter.worldToLocal(notice.origin));
    mail.visible = true;
    bird.tick(0);
    deskCorner.copy(corner);
    perch.worldToLocal(mail.localToWorld(deskCorner));
    const yaw = Math.atan2(deskCorner.x - rest.x, deskCorner.z - rest.z);
    pickupRotation.setFromEuler(angles.set(1.28, yaw, 0));
    bird.rig.quaternion.copy(pickupRotation);
    const billAt = perch.worldToLocal(bird.beak.getWorldPosition(scratch));
    pickupAt.copy(rest).add(deskCorner).sub(billAt);
    bird.rig.quaternion.copy(restRotation);
    perch.worldToLocal(desk.copy(notice.target));
    // The extended right wing points along the bird's local +X axis.
    const facing = Math.atan2(desk.x - rest.x, desk.z - rest.z) - Math.PI / 2;
    aimRotation.setFromEuler(angles.set(-0.09, facing, -0.065));
    flightRotation.setFromEuler(angles.set(0.22, facing + Math.PI / 2, 0));
    landRotation.setFromEuler(angles.set(0.96, facing + Math.PI / 2, 0));
    returnRotation.setFromEuler(angles.set(-0.12, facing - Math.PI / 2, 0));
    contactPoint.copy(corner).applyQuaternion(flat).add(desk);
    bird.rig.quaternion.copy(landRotation);
    landingAt.copy(rest).add(contactPoint).sub(perch.worldToLocal(bird.beak.getWorldPosition(scratch)));
    bird.rig.quaternion.copy(restRotation);
  }
  function dip(progress: number) {
    bird.rig.position.lerpVectors(rest, pickupAt, progress);
    bird.rig.position.y += Math.sin(Math.PI * progress) * 0.09;
    bird.rig.quaternion.slerpQuaternions(
      restRotation,
      pickupRotation,
      progress,
    );
  }
  function collect() {
    dip(1);
    bird.beak.attach(mail);
    flatInBeak.copy(mail.quaternion);
  }
  function present(progress: number) {
    bird.rig.position.lerpVectors(pickupAt, rest, progress);
    bird.rig.position.y += Math.sin(Math.PI * progress) * 0.18;
    bird.rig.quaternion.slerpQuaternions(pickupRotation, aimRotation, progress);
    bird.spread(progress);
    mail.quaternion.slerpQuaternions(flatInBeak, uprightInBeak, progress);
    mail.position.copy(corner).applyQuaternion(mail.quaternion).negate();
  }
  function fly(start: Vector3, target: Vector3, progress: number) {
    const wave = Math.sin(progress * Math.PI);
    bird.rig.position.lerpVectors(start, target, progress);
    bird.rig.position.y += wave * 3.25;
    bird.spread(Math.min(1, wave * (1.13 + Math.sin(seconds * 25) * 0.2)));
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
    setSkin(skin: OfficeSkin) {
      bird.setSkin(skin);
      dressPost(mail, skin);
      for (const delivered of deposited.values()) dressPost(delivered, skin);
    },
    dispatch(key: string, target: Vector3, origin?: Vector3) {
      if (key === active || dropped.has(key) || pending.some((item) => item.key === key)) return;
      const notice = { key, target: target.clone(), origin: origin?.clone() };
      if (active) pending.push(notice);
      else begin(notice);
    },
    retainDeliveries(authorized: ReadonlySet<string>) {
      // The demo outfit includes a sample letter. In live rooms only the
      // envelope on the counter participates in assignment delivery.
      live = true;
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
      if (!active) return bird.tick(elapsed);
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
      if (seconds < landing) {
        phase = "flying";
        const progress = ease(seconds, takeoff, landing);
        fly(rest, landingAt, progress);
        bird.rig.quaternion.slerpQuaternions(aimRotation, flightRotation, Math.min(1, progress * 5));
        bird.rig.quaternion.slerp(landRotation, ease(progress, 0.78, 1));
        mail.quaternion.copy(uprightInBeak);
        mail.position.copy(corner).applyQuaternion(mail.quaternion).negate();
        return;
      }
      if (previous < landing) {
        bird.rig.position.copy(landingAt);
        bird.rig.quaternion.copy(landRotation);
        bird.spread(0);
        drop();
      }
      if (seconds < returnAt) {
        phase = "drop";
      } else if (seconds < end) {
        phase = "returning";
        const progress = ease(seconds, returnAt, end);
        fly(landingAt, rest, progress);
        bird.rig.quaternion.slerpQuaternions(returnRotation, restRotation, Math.max(0, progress * 2 - 1));
      } else {
        restPose();
      }
    },
    courierState() {
      return {
        active,
        pending: pending.map((item) => item.key),
        phase,
        started,
        drops,
        mailAtBeak: mail.parent === bird.beak,
      };
    },
  };
}
