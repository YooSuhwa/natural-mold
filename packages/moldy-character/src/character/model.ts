import * as T from "three";
import type { MoldyKit as ModelKit } from "../kit";
import { armTint, bodyGeometry, paintFace } from "./surface";
import { createJellyHand, createJellySkin, REST_PALM, SHOULDER_Y } from "./jelly-hand";

import {
  defaultAppearance,
  type Appearance,
  type Expression,
} from "../appearance";
import { createWardrobe } from "./wardrobe";
import { createYouth } from "./young";
import { fingerHeart } from "./finger-heart";
import { stateFrame, type ConversationState } from "../motion/states";
import { habitCurve, wornHabit, type GearHabit, type GearSlot, type HabitFrame } from "../motion/habits";
import { HOLD_UP } from "../motion/hold-up";
import {
  CHEER_CURVE,
  GESTURE_CARRY,
  createGesturePlayer,
  fingerHeartCurve,
  ease,
  type Gesture,
  type GestureCurve,
} from "../motion/gestures";
import { createLoginMotion, RESTING_FRAME, type LoginFrame, type LoginReaction } from "../motion/login";
import { createGaze, quantize, type GazeTarget } from "../motion/gaze";

export interface CharacterOptions {
  clock?: () => number;
  reducedMotion?: () => boolean;
}

const HAND_JUMP = 0.15;
const HAND_JUMP_SPEED = 5;
const HAND_SETTLED = 2e-5;
const HAND_TRAVEL = 0.4;

const COVER_TIP = { x: 0.12, y: 0.65, z: 0.485 };
const PEEK_SHIFT = { x: 0.2, y: -0.23, z: -0.05 };
const COVER_SWEEP = { x: 0.05, y: -0.025, z: 0.15 };
const TYPING_LIFT = [0.11, -0.025] as const;

function officeGaze(value: number) {
  return Math.round(T.MathUtils.clamp(value, -1, 1) * 3) / 3 || 0;
}

export function defaultLook(id: string) {
  const look = defaultAppearance(id);
  return { tint: look.tint, bow: look.neck === "bowtie" };
}

export function createEmployee(
  kit: ModelKit,
  parent: T.Group,
  id: string,
  initial = defaultAppearance(id),
  options: CharacterOptions = {},
) {
  let tint = initial.tint;
  let expression: Expression = "neutral";
  const root = kit.group(parent);
  root.userData.employeeId = id;
  const posture = kit.group(root);
  const body = kit.group(posture);
  const poseOrigin = new T.Vector3();
  const wanted = new T.Vector3(), limited = new T.Vector3(), adjustment = new T.Vector3();
  const canvas = document.createElement("canvas");
  paintFace(canvas, tint);
  const texture = new T.CanvasTexture(canvas);
  texture.colorSpace = T.SRGBColorSpace;
  const skin = createJellySkin({ map: texture });
  const geometry = bodyGeometry();
  const mesh = new T.Mesh(geometry, skin);
  mesh.castShadow = mesh.receiveShadow = true;
  body.add(mesh);
  const palm = createJellySkin({ color: armTint(tint) });
  const hands = [-1, 1].map((side) => {
    const hand = createJellyHand(palm, side, id);
    body.add(hand.mount);
    hand.update(new T.Vector3(side * REST_PALM.x, REST_PALM.y, REST_PALM.z));
    return hand;
  });
  const home: [T.Vector3, T.Vector3] = [
    new T.Vector3(-REST_PALM.x, REST_PALM.y, REST_PALM.z),
    new T.Vector3(REST_PALM.x, REST_PALM.y, REST_PALM.z),
  ];
  const homeGrip: [[boolean, number], [boolean, number]] = [[false, 0], [false, 0]];
  const shown: [T.Vector3, T.Vector3] = [home[0].clone(), home[1].clone()];
  const gestureTips: [T.Vector3, T.Vector3] = [new T.Vector3(), new T.Vector3()];
  const releaseTips: [T.Vector3, T.Vector3] = [new T.Vector3(), new T.Vector3()];
  const releaseFrom: [T.Vector3, T.Vector3] = [new T.Vector3(), new T.Vector3()];
  let releaseAt: number | null = null;
  let releasing = false;
  const priorHome: [T.Vector3, T.Vector3] = [home[0].clone(), home[1].clone()];
  const priorShown: [T.Vector3, T.Vector3] = [home[0].clone(), home[1].clone()];
  const glideFrom: [T.Vector3, T.Vector3] = [new T.Vector3(), new T.Vector3()];
  const glideTips: [T.Vector3, T.Vector3] = [new T.Vector3(), new T.Vector3()];
  const glideAt: [number | null, number | null] = [null, null];
  const priorFrom: [T.Vector3, T.Vector3] = [new T.Vector3(), new T.Vector3()];
  const priorAt: [number | null, number | null] = [null, null];
  let frameStep = 0;
  function glided(i: 0 | 1, target: T.Vector3, at: number) {
    const start = glideAt[i];
    if (start === null) return target;
    const carry = 1 - ease((at - start) / HAND_TRAVEL);
    if (carry * glideFrom[i].length() < HAND_SETTLED) {
      glideAt[i] = null;
      return target;
    }
    return glideTips[i].copy(target).addScaledVector(glideFrom[i], carry);
  }
  const motion = new T.Vector4(0, 0, 0, 0);
  const outgoing = new T.Vector4(0, 0, 0, 0);
  let carryAt: number | null = null;
  let blending = false;
  function carryBody() {
    blending = true;
    outgoing.copy(motion);
    carryAt = null;
  }
  const gestures = createGesturePlayer();
  const login = createLoginMotion(options.reducedMotion);
  const loginTips: [T.Vector3, T.Vector3] = [new T.Vector3(), new T.Vector3()];
  const coverPoint = new T.Vector3();
  const listeners = new Set<() => void>();
  let armsPosed = false;
  let loginStill = true;
  let loginGaze = false;
  let gazeDriven = false;
  const tracker = createGaze(options.reducedMotion);
  const now = () => options.clock?.() ?? lastUpdate;
  function moved() {
    for (const listener of listeners) listener();
  }
  function aimLogin(frame: LoginFrame) {
    for (const i of [0, 1] as const) {
      const side = i ? 1 : -1;
      const target = loginTips[i].copy(home[i]);
      target.y += TYPING_LIFT[i] * frame.beat;
      if (frame.cover > 0) {
        const peek = i ? frame.reveal : 0;
        coverPoint.set(
          side * COVER_TIP.x * (youth.on ? 1.08 : 1) + PEEK_SHIFT.x * peek,
          COVER_TIP.y - (youth.on ? 0.044 : 0) + PEEK_SHIFT.y * peek,
          COVER_TIP.z + (youth.on ? 0.014 : 0) + PEEK_SHIFT.z * peek,
        );
        const sweep = Math.sin(Math.PI * frame.cover);
        target.multiplyScalar(1 - frame.cover).addScaledVector(coverPoint, frame.cover);
        target.x += side * COVER_SWEEP.x * sweep;
        target.y += COVER_SWEEP.y * sweep;
        target.z += COVER_SWEEP.z * sweep;
      }
    }
    return loginTips;
  }
  const wardrobe = createWardrobe(kit, body);
  wardrobe.apply(initial);
  const youth = createYouth(mesh, hands, body);
  let look = { ...initial };
  let handOccupied = false;
  let habit: GearHabit | null = null;
  let state: ConversationState = "idle";
  let stateStart: number | null = null;
  let heart: ReturnType<typeof fingerHeart> | undefined;
  let heartActive = false;
  let reduced = options.reducedMotion?.() ?? false;
  let faceOverride: Expression | undefined;
  let eyeX: number | undefined, eyeY: number | undefined;
  let blink = false;
  const gaze = new T.Vector3();
  let gazeX = 0, gazeY = 0;
  let lastUpdate = 0;
  let lastPitch = 0, lastRoll = 0, compression = 0;
  const palmCenter = new T.Vector3();
  function shadeHands() {
    for (const [i, hand] of hands.entries()) {
      hand.palmWorld(palmCenter);
      skin.userData[i ? "rightPad" : "leftPad"].copy(body.worldToLocal(palmCenter));
    }
  }
  shadeHands();
  let unwindSip = false;
  let lastFaceUpdate = 0;
  let armProportion = 1;
  function refitHands() {
    for (const arm of hands) arm.repose(root.scale.x);
    wardrobe.moveHand(body.worldToLocal(hands[1].tipWorld(wanted)));
    shadeHands();
  }
  function resetGear() {
    if (habit) wardrobe.adjust(habit, 0);
    habit = null;
  }
  function startGesture(gesture: Gesture | GestureCurve) {
    if (gestures.playing || releasing || state !== "idle") carryBody();
    resetGear();
    heartActive = gesture === "finger_heart";
    if (heartActive) {
      const curve = fingerHeartCurve(look.hand === "none" ? 1 : -1);
      gesture = options.reducedMotion?.() ? { duration: curve.duration, frame: () => curve.frame(0.57) } : curve;
    }
    releasing = false;
    return gestures.play(gesture);
  }
  function release() {
    if (!gestures.playing) return;
    gestures.stop();
    resetGear();
    heartActive = false;
    carryPose();
  }
  function carryPose() {
    carryBody();
    releaseFrom[0].copy(shown[0]);
    releaseFrom[1].copy(shown[1]);
    releaseAt = null;
    releasing = true;
  }
  function redraw(elapsed: number) {
    paintFace(canvas, tint, blink, faceOverride ?? expression, elapsed, eyeX ?? gazeX, eyeY ?? gazeY, youth.on);
    texture.needsUpdate = true;
    lastFaceUpdate = elapsed;
  }
  return {
    root,
    attach(point: "head-decoration" | "right-wrist"): T.Object3D {
      return point === "head-decoration" ? body : hands[1].cuff;
    },
    setAppearance(appearance: Appearance) {
      if ((heartActive && appearance.hand !== look.hand) ||
          (habit && (appearance.head !== look.head || appearance.face !== look.face || appearance.hand !== look.hand))) release();
      look = { ...appearance };
      wardrobe.apply(appearance);
      if (appearance.tint !== tint) {
        tint = appearance.tint;
        palm.color.copy(armTint(tint));
        redraw(lastUpdate);
      }
    },
    lookAtPoint(point: T.Vector3 | null) {
      if (point) body.worldToLocal(gaze.copy(point));
      const x = point ? officeGaze(gaze.x) : 0;
      const y = point ? officeGaze(gaze.y - 0.6) : 0;
      if (x === gazeX && y === gazeY) return;
      if (point && lastUpdate >= lastFaceUpdate && lastUpdate - lastFaceUpdate < 0.12) return;
      gazeX = x;
      gazeY = y;
      redraw(lastUpdate);
    },
    swaySprout(angle: number) {
      wardrobe.sway(angle);
    },
    setExpression(next: Expression) {
      if (next !== expression) {
        expression = next;
        redraw(lastUpdate);
      }
    },
    compress(amount: number) {
      compression = T.MathUtils.clamp(amount, 0, 0.09);
    },
    setLeisurePose(pitch: number, roll: number, bob: number, yaw: number, lean = 0) {
      const turn = posture.rotation;
      const changed = turn.x !== pitch || turn.y !== yaw || turn.z !== roll;
      posture.rotation.set(pitch, yaw, roll, "YXZ");
      posture.position.y = bob;
      posture.position.x = Math.sin(yaw) * lean;
      posture.position.z = Math.cos(yaw) * lean;
      poseOrigin.copy(posture.position);
      for (const arm of hands) arm.mesh.matrixWorldNeedsUpdate = true;
      if (changed && root.scale.y !== root.scale.x) refitHands();
    },
    bodyPoint(out: T.Vector3) {
      return body.localToWorld(out);
    },
    handPoint(side: "left" | "right", out: T.Vector3) {
      return hands[side === "left" ? 0 : 1].tipWorld(out);
    },
    palmHeight(side: "left" | "right", base: T.Vector3, width: number, depth: number) {
      const arm = hands[side === "left" ? 0 : 1].mesh;
      const points = arm.geometry.getAttribute("position");
      arm.updateWorldMatrix(true, false);
      let height = -Infinity;
      for (let i = points.count >> 1; i < points.count; i++) {
        wanted.fromBufferAttribute(points, i).applyMatrix4(arm.matrixWorld).sub(base);
        const edge = Math.max(0, Math.abs(wanted.x) - width / 2, Math.abs(wanted.z) - depth / 2);
        height = Math.max(height, wanted.y - edge * 4);
      }
      return height;
    },
    reachableHandPoint(side: "left" | "right", out: T.Vector3) {
      const arm = hands[side === "left" ? 0 : 1];
      arm.mount.worldToLocal(out);
      arm.limit(out, root.scale.x, out, 0.025);
      return arm.mount.localToWorld(out);
    },
    setHandOccupied(occupied: boolean) {
      if (occupied && habit) release();
      handOccupied = occupied;
      wardrobe.setHandOccupied(occupied);
    },
    turnForSip(radians: number | null) {
      unwindSip = radians === null && body.rotation.y > 0;
      if (radians !== null && body.rotation.y !== radians) {
        body.rotation.y = radians;
        if (root.scale.y !== root.scale.x) refitHands();
      }
    },
    mouthPoint(out: T.Vector3) {
      return body.localToWorld(youth.mouthPoint(out));
    },
    holdUp(on: boolean) {
      for (const i of [0, 1] as const) {
        const side = i ? 1 : -1;
        const point = HOLD_UP.hands[i];
        home[i].set(...(on ? point : ([side * REST_PALM.x, REST_PALM.y, REST_PALM.z] as const)));
        homeGrip[i] = [false, 0];
        if (armsPosed || gestures.playing) continue;
        shown[i].copy(home[i]);
        hands[i].update(home[i], root.scale.x);
      }
      wardrobe.moveHand(body.worldToLocal(hands[1].tipWorld(wanted)));
      shadeHands();
      moved();
    },
    reach(
      button: T.Vector3 | null,
      cup: T.Vector3 | null,
      contact?: "contact" | "typing",
      cradle?: readonly [number, number],
    ) {
      posture.position.copy(poseOrigin);
      const targets = [button, cup];
      const holding = contact === "contact" || (handOccupied && contact !== "typing");
      if (contact === "contact") {
        for (let pass = 0; pass < 12; pass++) {
          let settled = true;
          for (const [i, target] of targets.entries()) {
            if (!target) continue;
            const arm = hands[i];
            arm.mount.worldToLocal(wanted.copy(target));
            arm.limit(wanted, root.scale.x, limited);
            arm.mount.localToWorld(limited);
            if (limited.distanceToSquared(target) < 1e-12) continue;
            settled = false;
            adjustment.subVectors(root.worldToLocal(wanted.copy(target)), root.worldToLocal(limited));
            posture.position.add(adjustment).sub(poseOrigin).clampLength(0, 0.32).add(poseOrigin);
          }
          if (settled) break;
        }
      }
      for (const i of [0, 1] as const) {
        const target = targets[i];
        const arm = hands[i];
        const tip = target
          ? arm.mount.worldToLocal(target.clone())
          : new T.Vector3((i ? 1 : -1) * REST_PALM.x, REST_PALM.y, REST_PALM.z);
        home[i].copy(tip);
        homeGrip[i] = [contact === "typing", cradle?.[i] ?? 0];
        if (armsPosed || gestures.playing) continue;
        glideAt[i] = priorAt[i];
        glideFrom[i].copy(priorFrom[i]);
        if (target && holding) glideAt[i] = null;
        else if (frameStep > 0 && !reduced && tip.distanceTo(priorHome[i]) > Math.max(HAND_JUMP, HAND_JUMP_SPEED * frameStep)) {
          glideFrom[i].copy(priorShown[i]).sub(tip);
          glideAt[i] = lastUpdate;
        }
        const place = glided(i, tip, lastUpdate);
        shown[i].copy(place);
        arm.update(place, root.scale.x, contact === "typing", cradle?.[i] ?? 0);
        if (i === 1) {
          wardrobe.moveHand(body.worldToLocal(arm.tipWorld(wanted)));
        }
      }
      shadeHands();
    },
    update(elapsed: number) {
      const preference = options.reducedMotion?.() ?? false;
      if (preference && !reduced) {
        gestures.stop();
        resetGear();
        heartActive = blending = releasing = false;
      }
      reduced = preference;
      const lag: T.Vector2 = skin.userData.gelLag;
      const step = elapsed - lastUpdate;
      if (step < 0) blending = releasing = false;
      frameStep = step > 0 && step < 0.1 ? step : 0;
      if (step > 0 && step < 0.1) {
        lag.multiplyScalar(Math.exp(-step * 7));
        lag.x += (posture.rotation.z - lastRoll) * 0.45;
        lag.y -= (posture.rotation.x - lastPitch) * 0.45;
        lag.clampLength(0, 0.14);
      } else lag.set(0, 0);
      lastRoll = posture.rotation.z;
      lastPitch = posture.rotation.x;
      if (unwindSip) {
        const dt =
          elapsed > lastUpdate ? Math.min(0.05, elapsed - lastUpdate) : 1 / 60;
        body.rotation.y = Math.max(0, body.rotation.y - 5 * dt);
        unwindSip = body.rotation.y > 0;
        if (root.scale.y !== root.scale.x) refitHands();
      }
      lastUpdate = elapsed;
      const frame = login.used ? login.step(elapsed) : RESTING_FRAME;
      body.position.y = frame.hop;
      const shownExpression = login.takeExpression(elapsed);
      if (shownExpression && shownExpression !== expression) {
        expression = shownExpression;
        redraw(elapsed);
      }
      let tips: [T.Vector3, T.Vector3] | null = null;
      if (gestures.playing) {
        gestures.step(elapsed, home, shown, gestureTips);
        if (gestures.playing) tips = gestureTips;
        else if (state !== "idle" && !options.reducedMotion?.()) carryPose();
      }
      if (!gestures.playing) {
        resetGear();
        heartActive = false;
      }
      if (stateStart === null || elapsed < stateStart) stateStart = elapsed;
      const pose = gestures.frame ?? (state !== "idle" && !login.covered
        ? stateFrame(state, options.reducedMotion?.() ? 0 : elapsed - stateStart) : null);
      if (pose && !tips && pose.weight > 0) {
        for (const i of [0, 1] as const) {
          const point = pose.hands[i];
          gestureTips[i].copy(home[i]);
          if (point) gestureTips[i].lerp(wanted.set(...point), pose.weight);
        }
        tips = gestureTips;
      }
      const weight = pose?.weight ?? 0;
      motion.set(pose?.shift ?? 0, pose?.lift ?? 0, pose?.tilt ?? 0, pose?.squash ?? 0).multiplyScalar(weight);
      if (blending) {
        if (carryAt === null) {
          carryAt = elapsed;
          outgoing.sub(motion);
        }
        const carry = 1 - ease((elapsed - carryAt) / GESTURE_CARRY);
        if (carry > 0) motion.addScaledVector(outgoing, carry);
        else blending = false;
      }
      body.position.x = motion.x;
      body.position.y += motion.y;
      if (habit && pose) wardrobe.adjust(habit, (pose as HabitFrame).adjust);
      const gazeStep = habit ? officeGaze : quantize;
      const attention = habit ? Math.round(weight) : weight;
      const nextX = pose?.gazeX === undefined ? undefined : gazeStep(pose.gazeX * attention);
      const nextY = pose?.gazeY === undefined ? undefined : gazeStep(pose.gazeY * attention);
      const faceChanged = (faceOverride ?? expression) !== (pose?.expression ?? expression) ||
        (eyeX ?? gazeX) !== (nextX ?? gazeX) || (eyeY ?? gazeY) !== (nextY ?? gazeY);
      faceOverride = pose?.expression;
      eyeX = nextX;
      eyeY = nextY;
      const lift = frame.cover;
      loginStill = frame.cover === 0 && frame.beat === 0;
      if (!tips && (frame.cover > 0 || frame.beat > 0)) tips = aimLogin(frame);
      if (releasing) {
        if (releaseAt === null) {
          releaseAt = elapsed;
          for (const i of [0, 1] as const) releaseFrom[i].sub(tips ? tips[i] : home[i]);
        }
        const carry = 1 - ease((elapsed - releaseAt) / GESTURE_CARRY);
        if (carry > 0) {
          for (const i of [0, 1] as const)
            releaseTips[i].copy(tips ? tips[i] : home[i]).addScaledVector(releaseFrom[i], carry);
          tips = releaseTips;
        } else releasing = false;
      }
      if (tips || armsPosed) {
        for (const [i, arm] of hands.entries()) {
          const target = tips ? tips[i] : home[i];
          shown[i].copy(target);
          const [typing, cradle] = tips ? [false, 0] : homeGrip[i];
          arm.update(target, root.scale.x, typing, cradle, lift);
        }
        wardrobe.moveHand(body.worldToLocal(hands[1].tipWorld(wanted)));
        shadeHands();
        armsPosed = tips !== null;
        glideAt[0] = glideAt[1] = null;
      } else if (glideAt[0] !== null || glideAt[1] !== null) {
        for (const i of [0, 1] as const) {
          if (glideAt[i] === null) continue;
          if (!frameStep || reduced) glideAt[i] = null;
          shown[i].copy(glided(i, home[i], elapsed));
          hands[i].update(shown[i], root.scale.x, ...homeGrip[i]);
        }
        wardrobe.moveHand(body.worldToLocal(hands[1].tipWorld(wanted)));
        shadeHands();
      }
      for (const i of [0, 1] as const) {
        priorHome[i].copy(home[i]);
        priorShown[i].copy(shown[i]);
        priorFrom[i].copy(glideFrom[i]);
        priorAt[i] = glideAt[i];
      }
      body.rotation.z = frame.tilt - 0.024 * frame.dip + 0.071 * frame.reveal;
      body.scale.y =
        1 - compression + Math.sin(elapsed * 2.1) * 0.014 + frame.squash - 0.03 * frame.dip;
      body.rotation.z += motion.z;
      body.scale.y += motion.w;
      let look: ReturnType<typeof tracker.step> | null = null;
      if (tracker.used || gazeDriven) {
        look = tracker.step(elapsed);
        gazeDriven = tracker.used;
        const reading = 1 - frame.dip;
        body.rotation.z -= 0.028 * look.rawX * reading;
        body.scale.y -= 0.013 * Math.max(0, -look.rawY) * reading;
      }
      if (look || frame.dip > 0 || loginGaze) {
        loginGaze = frame.dip > 0;
        const third = (value: number) => Math.round(T.MathUtils.clamp(value, -1, 1) * 3) / 3 || 0;
        const reading = 1 - frame.dip;
        const blend = (gaze: number, peek: number) =>
          T.MathUtils.clamp(quantize(gaze * reading) + third(peek), -1, 1) || 0;
        const x = loginGaze ? blend(look?.rawX ?? 0, 0.74 * frame.reveal) : (look?.x ?? 0);
        const y = loginGaze
          ? blend(look?.rawY ?? 0, -0.18 * frame.dip + 0.67 * frame.reveal)
          : (look?.y ?? 0);
        if (x !== gazeX || y !== gazeY) {
          gazeX = x;
          gazeY = y;
          redraw(elapsed);
        }
      }
      for (const arm of hands) {
        arm.mount.scale.y = 1 / body.scale.y;
        arm.mount.position.y = SHOULDER_Y * (1 - arm.mount.scale.y);
        arm.mesh.matrixWorldNeedsUpdate = true;
      }
      const proportion = root.scale.y / root.scale.x;
      if (Math.abs(proportion - armProportion) > 0.0001) {
        refitHands();
        armProportion = proportion;
      }
      if (pose?.heart && pose.heartSide) {
        heart ??= fingerHeart(kit, body, palm);
        const hand = hands[pose.heartSide > 0 ? 1 : 0];
        heart.show(body.worldToLocal(hand.tipWorld(wanted)), pose.heartSide, pose.heart);
      } else heart?.hide();
      const closed = elapsed % 4.1 < 0.12 || frame.lids > 0.5;
      if (
        faceChanged || closed !== blink ||
        ((faceOverride ?? expression) === "loading" && elapsed - lastFaceUpdate >= 1 / 12)
      ) {
        blink = closed;
        redraw(elapsed);
      }
    },
    setYoung(on: boolean) {
      if (!youth.set(on)) return;
      if (habit) release();
      refitHands();
      redraw(lastUpdate);
      moved();
    },
    setState(next: ConversationState) {
      if (state === next && !gestures.playing) return;
      if (gestures.playing) release();
      else if (state !== "idle" && !options.reducedMotion?.()) carryPose();
      if (state !== next) stateStart = null;
      state = next;
      moved();
    },
    gearHabit(slot?: GearSlot) {
      if (gestures.playing || releasing || handOccupied || login.covered || state !== "idle" || options.reducedMotion?.()) return null;
      const kind = wornHabit(look, slot);
      if (!kind) return null;
      void startGesture(habitCurve(kind, youth.on));
      habit = kind;
      moved();
      return kind;
    },
    stopGearHabit() {
      if (!habit) return;
      release();
      moved();
    },
    play(gesture: Gesture) {
      if (login.covered || (gesture !== "wave" && gesture !== "finger_heart" && options.reducedMotion?.()))
        return Promise.resolve();
      const played = startGesture(gesture);
      moved();
      return played;
    },
    setEyesCovered(covered: boolean, revealed = false) {
      const entering = covered && !login.covered;
      if (!login.setEyesCovered(covered, revealed, now())) return;
      if (entering) {
        release();
        tracker.clear();
      }
      moved();
    },
    cancelTyping() {
      login.cancelTyping();
    },
    typingImpulse() {
      if (!login.typingImpulse(now())) return;
      release();
      moved();
    },
    react(kind: LoginReaction) {
      const shownExpression = login.react(kind, now());
      if (!shownExpression) return;
      if (kind === "success" && !options.reducedMotion?.()) void startGesture(CHEER_CURVE);
      if (shownExpression !== expression) {
        expression = shownExpression;
        redraw(lastUpdate);
      }
      moved();
    },
    setGaze(target: GazeTarget | null) {
      if (login.covered || login.finished) return;
      if (tracker.set(target, now())) moved();
    },
    busy(at = now()) {
      return (state !== "idle" && !options.reducedMotion?.()) || gestures.playing || releasing || glideAt[0] !== null || glideAt[1] !== null || (armsPosed && loginStill) || login.busy(at) || tracker.busy(at);
    },
    wakeAt() {
      return tracker.wakeAt();
    },
    onMotion(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    dispose() {
      listeners.clear();
      gestures.stop();
      heart?.dispose();
      youth.dispose();
      wardrobe.dispose();
      for (const hand of hands) hand.mesh.geometry.dispose();
      skin.dispose();
      palm.dispose();
      texture.dispose();
      geometry.dispose();
      root.removeFromParent();
    },
  };
}
