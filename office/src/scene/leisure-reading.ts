import {
  MathUtils,
  Quaternion,
  Vector3,
  type Group,
  type Object3D,
} from "three";
import {
  actorPoint,
  faceStation,
  fitHeldProp,
  handError,
  type Contact,
  type LeisureActor,
  type LeisureMotion,
} from "./leisure-art";
import type { ModelKit } from "./model";
import type { createRoom } from "./room";
import { closedCoverAngle } from "./reading-volume";

function dockedVolume(root: Object3D) {
  return {
    root,
    dock: root.parent!,
    at: root.position.clone(),
    basis: root.quaternion.clone(),
    ribbon: root.getObjectByName("reader-bookmark")!,
    left: root.getObjectByName("left-cover")!,
    right: root.getObjectByName("right-cover")!,
    turn: root.getObjectByName("turning-page")!,
    grips: [
      root.getObjectByName("left-grip")!,
      root.getObjectByName("right-grip")!,
    ],
  };
}

export function readingArt(
  room: ReturnType<typeof createRoom>,
  _kit: ModelKit,
  stage: Group,
) {
  const stock: ReturnType<typeof dockedVolume>[] = [];
  room.root.traverse((object) => {
    if (object.userData.readingKind) stock.push(dockedVolume(object));
  });
  const loans = new Map<number, ReturnType<typeof dockedVolume>>();
  const worldPos = new Vector3(),
    worldBasis = new Quaternion(),
    handBasis = new Quaternion();
  const xAxis = new Vector3(1, 0, 0);

  function reset(id: number, interrupted: boolean) {
    const loan = loans.get(id);
    if (!loan) return;
    loan.ribbon.visible = interrupted;
    loan.dock.add(loan.root);
    loan.root.position.copy(loan.at);
    loan.root.quaternion.copy(loan.basis);
    loan.left.rotation.z = -closedCoverAngle;
    loan.right.rotation.z = loan.turn.rotation.z = closedCoverAngle;
    delete loan.root.userData.readerRunId;
    loans.delete(id);
  }

  function draw(run: LeisureMotion, actor: LeisureActor) {
    const contacts: Contact[] = [];
    const props: string[] = [];
    const collecting = run.step === "collecting";
    let loan = loans.get(run.id);
    if (!loan) {
      if (run.phase !== "using") return { props, contacts };
      loan = stock.find(
        (item) =>
          item.root.userData.readingKind === run.key &&
          item.root.userData.readerRunId === undefined,
      );
      if (!loan) return { props, contacts };
      loan.ribbon.visible = false;
      loan.root.userData.readerRunId = run.id;
      loans.set(run.id, loan);
      stage.attach(loan.root);
    }

    const reading = !collecting && run.phase === "using";
    const magazine = run.key === "magazine";
    const p = run.progress;
    const lift = collecting
      ? MathUtils.smoothstep(p, 0.14, 0.88)
      : magazine
        ? MathUtils.smoothstep(p, 0.03, 0.17) *
          (1 - MathUtils.smoothstep(p, 0.85, 1))
        : 1;
    const opening = magazine
      ? lift * MathUtils.smoothstep(p, 0.03, 0.17)
      : collecting
        ? 0.76 * MathUtils.smoothstep(lift, 0.72, 1)
        : 0.76 + (reading ? 0.24 * MathUtils.smoothstep(p, 0, 0.08) : 0);
    loan.dock.localToWorld(worldPos.copy(loan.at));
    if (collecting || (magazine && lift < 0.95)) faceStation(actor, worldPos);
    actor.setHandOccupied?.(true);
    actor.setExpression?.(reading ? "focus" : "neutral");
    actor.setLeisurePose?.(
      opening * 0.075,
      Math.sin(run.seconds * 1.7) * opening * 0.01,
      0,
      0,
    );

    const forward = 0.57 + (magazine ? 0.22 : 0.255) / actor.root.scale.z;
    const carried = actorPoint(actor, 0, 0.23 + opening * 0.022, forward);
    loan.dock.getWorldQuaternion(worldBasis).multiply(loan.basis);
    actor.root.getWorldQuaternion(handBasis);
    handBasis.multiply(
      new Quaternion().setFromAxisAngle(xAxis, -0.21 + 0.14 * opening),
    );
    worldPos.lerp(carried, lift);
    if (collecting) {
      const arc = 4 * lift * (1 - lift);
      worldPos.addScaledVector(new Vector3(0, 0, 1).applyQuaternion(actor.root.quaternion),
        0.14 * arc);
    }
    loan.root.position.copy(stage.worldToLocal(worldPos));
    loan.root.quaternion
      .copy(stage.getWorldQuaternion(new Quaternion()).invert())
      .multiply(worldBasis.slerp(handBasis, lift));
    const angle = MathUtils.lerp(closedCoverAngle, 0.14, opening);
    loan.left.rotation.z = -angle;
    loan.right.rotation.z = angle;
    const flip = MathUtils.smoothstep((run.seconds / 2.8) % 1, 0.61, 1);
    loan.turn.rotation.z = angle + (Math.PI - 2 * angle) * flip;

    fitHeldProp(actor, [
      { side: "left", node: loan.grips[0] },
      { side: "right", node: loan.grips[1] },
    ], loan.root);
    const left = loan.grips[0].getWorldPosition(new Vector3());
    const right = loan.grips[1].getWorldPosition(new Vector3());
    const scan = Math.sin(run.seconds * 2.3);
    actor.lookAtPoint?.(left.clone().lerp(right, 0.5 + 0.45 * scan));
    actor.reach?.(left, right);
    contacts.push(
      {
        actor: run.actors[0],
        side: "left",
        error: handError(actor, "left", left),
      },
      {
        actor: run.actors[0],
        side: "right",
        error: handError(actor, "right", right),
      },
    );
    props.push(loan.root.name);
    return { props, contacts };
  }
  return { draw, reset };
}
