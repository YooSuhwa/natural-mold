import * as T from "three";
import type { createRoom } from "./room";
import { ModelKit } from "./model";
import { mouthHeight, radiusAt } from "../characters/moldy/surface";
import type { LeisureRunView } from "./leisure";
import {
  actorPoint,
  faceStation,
  handError,
  resetLeisureActor,
  type LeisureActor,
} from "./leisure-art";

function named(parent: T.Object3D, name: string) {
  const child = parent.getObjectByName(name);
  if (!child) throw new Error("Missing office model part: " + name);
  return child;
}

function world(part: T.Object3D) {
  return part.getWorldPosition(new T.Vector3());
}

function poseAtWorld(
  part: T.Object3D,
  position: T.Vector3,
  rotation: T.Quaternion,
) {
  const parent = part.parent!;
  part.position.copy(parent.worldToLocal(position.clone()));
  part.quaternion.copy(
    parent.getWorldQuaternion(new T.Quaternion()).invert().multiply(rotation),
  );
}

function remember(part: T.Object3D) {
  const pos = part.position.clone(),
    turn = part.quaternion.clone(),
    scale = part.scale.clone();
  return () => {
    part.position.copy(pos);
    part.quaternion.copy(turn);
    part.scale.copy(scale);
  };
}

function ceramicMug(kit: ModelKit, root: T.Group, index: number) {
  const g = kit.group(root);
  g.name = "pair-mug-" + index;
  const color = index % 2 ? "#e8bf87" : "#b0cec0";
  kit.cylinder(g, color, 0.126, 0.105, 0.226, 0, 0.005, 0);
  kit.group(g, 0, 0.118, -0.126).name = "sip-rim";
  kit.cylinder(g, "#664432", 0.111, 0.111, 0.012, 0, 0.12, 0);
  const handle = kit.shape(
    g,
    "pair-mug-handle",
    () => new T.TorusGeometry(0.062, 0.018, 8, 18),
    color,
    0.136,
    0.008,
    0,
  );
  kit.group(handle, 0.062, 0, 0).name = "mug-grip";
  g.visible = false;
  return g;
}

function visitBook(kit: ModelKit, root: T.Group, index: number) {
  const book = kit.group(root);
  book.name = "visit-book-" + index;
  const spread = [1, -1].map((side) => {
    const page = kit.group(book);
    kit.box(page, "#578078", 0.245, 0.028, 0.37, 0.125 * side, 0, 0);
    kit.box(page, "#ead6ad", 0.232, 0.045, 0.35, 0.125 * side, 0.027, 0);
    for (let i = 0; i < 4; i++)
      kit.box(
        page,
        "#a99b81",
        0.156 - (i % 2) * 0.028,
        0.006,
        0.011,
        0.126 * side,
        0.052,
        -0.105 + 0.054 * i,
        0,
      );
    return page;
  });
  const ribbon = kit.box(
    spread[0],
    "#aa623e",
    0.035,
    0.009,
    0.35,
    0.155,
    0.057,
    0.036,
  );
  ribbon.name = "bookmark";
  book.visible = false;
  return { book, spread, ribbon };
}

type Grip = {
  actor: number;
  side: "left" | "right";
  prop: string;
  error: number | null;
};
type PairFrame = {
  id: number;
  key: LeisureRunView["key"];
  actors: number[];
  grips: Grip[];
  winner?: number;
  bookmark?: boolean;
};
function arcadeDisplay(kit: ModelKit) {
  const canvas = document.createElement("canvas");
  canvas.width = 96;
  canvas.height = 72;
  const c = canvas.getContext("2d")!;
  const map = new T.CanvasTexture(canvas);
  map.colorSpace = T.SRGBColorSpace;
  map.magFilter = T.NearestFilter;
  const material = kit.surface(
    "arcade playing",
    () =>
      new T.MeshStandardMaterial({
        map,
        emissiveMap: map,
        emissive: "#e8f3ff",
        emissiveIntensity: 0.58,
        roughness: 0.35,
      }),
  );
  let lastFrame = "";
  function draw(run: LeisureRunView, finished: boolean) {
    const tick = Math.floor(run.seconds * 12),
      key = [run.id, tick, finished].join("/");
    if (lastFrame === key) return;
    lastFrame = key;
    const s = tick / 12,
      volley = s % 2,
      left = Math.sin(s * 3.2),
      right = Math.cos(s * 3.2);
    c.fillStyle = "#203850";
    c.fillRect(0, 0, 96, 72);
    c.fillStyle = "#446677";
    for (let y = 6; y < 68; y += 7) c.fillRect(47, y, 2, 3);
    for (const [side, color, pos] of [
      [0, "#e5b77f", left],
      [1, "#9ed9c6", right],
    ] as const) {
      c.fillStyle = color;
      c.fillRect(side ? 88 : 5, 28 + Math.round(pos * 14), 4, 15);
      const score =
        finished && side === run.id % 2 ? 4 : 1 + Math.floor(run.progress * 2);
      for (let n = 0; n < score; n++)
        c.fillRect(side ? 82 - 4 * n : 12 + 4 * n, 4, 2, 3);
    }
    c.fillStyle = "#fff0ac";
    if (finished) {
      const x = run.id % 2 ? 69 : 24;
      c.fillRect(x - 8, 25, 16, 9);
      c.fillRect(x - 8, 21, 3, 7);
      c.fillRect(x - 1, 19, 3, 9);
      c.fillRect(x + 5, 21, 3, 7);
      c.fillRect(x - 6, 35, 12, 3);
    } else {
      const ratio = volley < 1 ? volley : 2 - volley;
      const y = T.MathUtils.lerp(left, right, ratio) * 14 + 34;
      c.fillRect(9 + Math.round(76 * ratio), Math.round(y), 3, 3);
    }
    map.needsUpdate = true;
  }
  return { material, draw };
}

export function pairLeisureArt(
  room: ReturnType<typeof createRoom>,
  cast: readonly LeisureActor[],
) {
  const kit = new ModelKit(),
    root = kit.group(room.root);
  root.name = "pair-leisure-props";
  const table = room.pingPong.group,
    cabinet = room.arcade.group;
  const ball = named(table, "pingpong-ball");
  const firstPaddle = named(table, "pingpong-paddle-0");
  const secondPaddle = firstPaddle.clone(true);
  secondPaddle.name = "pingpong-paddle-1";
  secondPaddle.visible = false;
  table.add(secondPaddle);
  const paddles = [firstPaddle, secondPaddle];
  const grips = paddles.map((p) => named(p, "racket-grip"));
  const faces = paddles.map((p) => named(p, "racket-face"));
  const restorePaddle = remember(firstPaddle),
    restoreBall = remember(ball);
  const stick = named(cabinet, "arcade-stick"),
    knob = named(cabinet, "arcade-stick-tip");
  const buttons = [0, 1].map((i) => named(cabinet, "arcade-button-" + i));
  const buttonY = buttons.map((b) => b.position.y);
  const screen = named(cabinet, "arcade-screen") as T.Mesh<
    T.PlaneGeometry,
    T.MeshStandardMaterial
  >;
  const idleScreen = screen.material,
    game = arcadeDisplay(kit);
  const pillow = named(room.lounge.group, "sofa-pillow-left"),
    restorePillow = remember(pillow);
  const otherPillow = named(room.lounge.group, "sofa-pillow-right");
  const restoreOtherPillow = remember(otherPillow);
  const mugs = cast.map((_, i) => ceramicMug(kit, root, i));
  const books = new Map<number, ReturnType<typeof visitBook>>();
  const active = new Map<number, LeisureRunView>();
  let frames: PairFrame[] = [];
  const pairKeys = new Set([
    "sofaChat",
    "arcade",
    "pingpong",
    "visit",
    "pantryChat",
  ]);

  function grip(
    frame: PairFrame,
    actor: number,
    side: Grip["side"],
    prop: string,
    point: T.Vector3,
  ) {
    frame.grips.push({
      actor,
      side,
      prop,
      error: handError(cast[actor], side, point),
    });
  }

  let lastRally = -1;
  let rallyCount = 0;
  function playPingPong(run: LeisureRunView, frame: PairFrame) {
    if (run.id !== lastRally) {
      lastRally = run.id;
      rallyCount++;
    }
    const seconds = run.seconds;
    const leg = Math.floor(seconds),
      t = seconds - leg;
    const won = rallyCount % 2;
    const cheer = T.MathUtils.smoothstep(seconds, 17.08, 17.54);
    if (cheer > 0) frame.winner = run.actors[won];
    const clipsTape = rallyCount % 3 === 1 && leg === 7;
    const surprise = clipsTape ? T.MathUtils.smoothstep(t, 0.5, 0.58) *
      (1 - T.MathUtils.smoothstep(t, 0.72, 0.95)) : 0;
    for (const [i, actor] of run.actors.entries()) {
      const a = cast[actor],
        other = cast[run.actors[1 - i]];
      faceStation(a, other.root.position);
      const swing = Math.cos(seconds * Math.PI - i * Math.PI) *
        (i !== leg % 2 ? 1 - surprise : 1);
      a.swaySprout?.(0.13 * Math.sin(seconds * Math.PI - i * Math.PI));
      a.setLeisurePose?.(
        0.1 + (i === won ? -0.17 : 0.09) * cheer,
        0.08 * swing,
        0.025 * Math.abs(swing) + (i === won ? 0.085 * Math.sin(cheer * Math.PI) : 0),
        0.22 * swing,
      );
      a.setExpression?.(surprise > 0.25 ? (i === leg % 2 ? "wink" : "think") :
        cheer > 0.2 ? (i === won ? "wink" : "sad") : "focus");
      a.setHandOccupied?.(true);
      const q = a.root
        .getWorldQuaternion(new T.Quaternion())
        .multiply(
          new T.Quaternion().setFromEuler(
            new T.Euler(1.39, 0.17 * swing, -0.19 * swing),
          ),
        );
      const end = i === 0 ? -1 : 1;
      const forehand = table.localToWorld(
        new T.Vector3(
          end * (2.07 - 0.16 * swing),
          1.12 + 0.085 * swing + 0.08 * (a.root.scale.y - 1),
          end * (0.61 * a.root.scale.x - 0.10 * swing),
        ),
      );
      poseAtWorld(paddles[i], forehand, q);
      paddles[i].visible = true;
      const handle = world(grips[i]);
      a.reach?.(actorPoint(a, -0.49, 0.46 + cheer * (i === won ? 0.42 : -0.2), 0.18 - 0.08 * swing), handle);
      const hand = a.handPoint?.("right", new T.Vector3());
      if (hand) poseAtWorld(paddles[i], forehand.add(hand.sub(handle)), q);
      grip(frame, actor, "right", paddles[i].name, world(grips[i]));
    }
    const hitter = leg % 2,
      receiver = 1 - hitter;
    const contactCenter = (face: T.Object3D) =>
      face.localToWorld(new T.Vector3(0, ball.scale.y, 0));
    const p = contactCenter(faces[hitter]),
      q = contactCenter(faces[receiver]);
    const bounce = table.localToWorld(new T.Vector3(0, 1.054 + 0.047, 0)).y;
    const at = p.clone().lerp(q, t);
    if (clipsTape && t < 0.72) {
      // Meet the tape exactly halfway across, then drop short on the far side.
      const tape = table.localToWorld(new T.Vector3(0, 1.297 + 0.035 / 2 + 0.047, 0));
      const from = table.worldToLocal(p.clone()).x;
      const to = table.worldToLocal(q.clone()).x;
      const across = from / (from - to);
      const before = t < 0.5;
      const u = before ? t / 0.5 : (t - 0.5) / 0.22;
      const distance = before ? u * across : T.MathUtils.lerp(across, 0.72, u);
      at.copy(p).lerp(q, distance);
      at.y = before
        ? T.MathUtils.lerp(p.y, tape.y, u) + 0.31 * 4 * u * (1 - u)
        : T.MathUtils.lerp(tape.y, bounce, u) + 0.085 * 4 * u * (1 - u);
    } else if (t < 0.72) {
      const flight = t / 0.72;
      at.y =
        T.MathUtils.lerp(p.y, bounce, flight) +
        0.76 * 4 * flight * (1 - flight);
    } else {
      const flight = (t - 0.72) / 0.28;
      at.y =
        T.MathUtils.lerp(bounce, q.y, flight) +
        0.19 * 4 * flight * (1 - flight);
    }
    for (const actor of run.actors) cast[actor].lookAtPoint?.(at);
    ball.position.copy(table.worldToLocal(at));
  }

  function playArcade(run: LeisureRunView, frame: PairFrame) {
    const seconds = run.seconds,
      finished = run.progress >= 0.82;
    const winner = run.actors[run.id % 2];
    stick.rotation.z = finished ? 0 : Math.sin(seconds * 3.2) * 0.31;
    stick.rotation.x = finished ? 0 : Math.cos(seconds * 3) * 0.19;
    const button = Math.floor(seconds * 3) % 2;
    buttons.forEach((b, i) => {
      b.position.y =
        buttonY[i] -
        (!finished && i === button
          ? (0.5 + 0.5 * Math.cos(seconds * 6 * Math.PI)) * 0.023
          : 0);
    });
    game.draw(run, finished);
    screen.material = game.material;
    for (const [i, actor] of run.actors.entries()) {
      const a = cast[actor];
      const target =
        i === 0
          ? world(knob)
          : buttons[button].localToWorld(new T.Vector3(0, 0.0165, 0));
      // Both players face the cabinet. Use the inside hands so neither
      // needs to reach across its body or turn into its neighbour.
      faceStation(a, cabinet.localToWorld(new T.Vector3(i === 0 ? -0.68 : 0.68, 1.37, 0.4)));
      a.setHandOccupied?.(i === 1 && !finished);
      if (finished) {
        frame.winner = winner;
        a.setExpression?.(actor === winner ? "happy" : "sad");
        const release = T.MathUtils.smoothstep(run.progress, 0.82, 0.866);
        const cheer = T.MathUtils.smoothstep(run.progress, 0.84, 0.89)
          * (1 - T.MathUtils.smoothstep(run.progress, 0.955, 1));
        a.setLeisurePose?.(
          0.12 * (1 - release) + (actor === winner ? -0.06 : 0.11) * cheer,
          0,
          actor === winner ? 0.06 * cheer * Math.abs(Math.sin(seconds * 6)) : 0,
          0, 0.065 * (1 - release),
        );
        const y = 0.24 + (actor === winner ? 0.72 : 0.06) * cheer;
        // Celebrate with the inside palm in front of the chest, keeping
        // the elbow clear even when both players have the widest body.
        const left = i === 0 ? actorPoint(a, -0.22, y, 0.74) : actorPoint(a, -0.58, y, 0.22);
        const right = i === 1 ? actorPoint(a, 0.22, y, 0.74) : actorPoint(a, 0.58, y, 0.22);
        const playingHand = (i === 0 ? left : right).lerp(target, 1 - release);
        playingHand.addScaledVector(
          new T.Vector3(0, 0, 1).applyQuaternion(a.root.quaternion),
          0.105 * Math.sin(Math.PI * release),
        );
        a.reach?.(left, right, "contact");
      } else {
        a.setExpression?.("focus");
        a.setLeisurePose?.(0.12, 0.025 * Math.sin(seconds * 6 + i), 0, 0, 0.065);
        if (i === 0) a.reach?.(target, null, "contact");
        else a.reach?.(null, target, "contact");
        grip(
          frame,
          actor,
          i === 0 ? "left" : "right",
          i === 0 ? knob.name : buttons[button].name,
          target,
        );
      }
    }
  }

  function chat(run: LeisureRunView, frame: PairFrame, sofa: boolean) {
    const hugging = sofa && run.progress < 0.22;
    if (sofa) {
      restorePillow();
      restoreOtherPillow();
      const offer = T.MathUtils.smoothstep(run.seconds, 3.2, 4.26);
      pillow.position.set(-0.14 + 0.14 * offer, 1.06, -0.26);
      pillow.rotation.set(1.32, Math.PI / 2, 0, "YXZ");
      otherPillow.position.set(0.31, 0.96, -0.51);
    }
    for (const [i, actor] of run.actors.entries()) {
      const a = cast[actor],
        b = cast[run.actors[1 - i]];
      faceStation(a, b.root.position);
      a.lookAtPoint?.(actorPoint(b, 0, 0.6, 0));
      const beat = run.seconds * 3.3 + i * Math.PI,
        speaking = Math.sin(beat * 0.52) > 0;
      const doze = sofa && i === 1 ? T.MathUtils.smoothstep(run.seconds, 2.2, 2.9) *
        (1 - T.MathUtils.smoothstep(run.seconds, 3.5, 4.1)) : 0;
      a.setExpression?.(doze > 0.48 ? "sleep" : speaking ? "happy" : "think");
      a.setLeisurePose?.(
        0.055 * Math.sin(beat) + doze * 0.12,
        0.025 * Math.cos(beat),
        0.014 * Math.abs(Math.sin(beat)),
        0,
      );
      if (hugging && i === 0) {
        const blend = Math.sin((Math.PI * run.progress) / 0.22);
        const p = world(pillow).lerp(actorPoint(a, 0, 0.45, 0.59), blend);
        pillow.position.copy(pillow.parent!.worldToLocal(p));
        pillow.scale.y = 1 - 0.14 * blend;
        const left = pillow.localToWorld(new T.Vector3(-0.245, 0, 0)),
          right = pillow.localToWorld(new T.Vector3(0.245, 0, 0));
        a.setHandOccupied?.(true);
        a.reach?.(left, right, "contact");
        grip(frame, actor, "right", pillow.name, right);
        continue;
      }
      const mug = mugs[actor];
      const release = sofa && i === 0 ? T.MathUtils.smoothstep(run.progress, 0.22, 0.252) : 1;
      mug.visible = true;
      const raised = (1 - doze) * (1 - Math.cos(beat * 0.48)) / 2;
      const resting = actorPoint(a, 0.42, 0.38, 0.43);
      const mouth =
        a.mouthPoint?.(new T.Vector3()) ??
        actorPoint(a, 0, mouthHeight, radiusAt(mouthHeight));
      const q = a.root
        .getWorldQuaternion(new T.Quaternion())
        .multiply(
          new T.Quaternion().setFromAxisAngle(
            new T.Vector3(1, 0, 0),
            -0.48 * raised,
          ),
        );
      const rimOffset = named(mug, "sip-rim")
        .position.clone()
        .applyQuaternion(q);
      const lift = raised ** 3;
      const cupCenter = resting.lerp(mouth.sub(rimOffset), lift);
      const forward = new T.Vector3(0, 0, 1).applyQuaternion(
        a.root.getWorldQuaternion(new T.Quaternion()),
      );
      cupCenter.addScaledVector(forward, 0.13 * 4 * lift * (1 - lift));
      poseAtWorld(mug, cupCenter, q);
      const handle = world(named(mug, "mug-grip"));
      a.setHandOccupied?.(true);
      const free = actorPoint(a, -0.51, 0.36 + (speaking ? 0.18 : 0) * raised, 0.31);
      if (release < 1) {
        free.lerp(pillow.localToWorld(new T.Vector3(-0.245, 0, 0)), 1 - release);
        const start = pillow.localToWorld(new T.Vector3(0.245, 0, 0));
        const offset = start.sub(handle).multiplyScalar(1 - release);
        poseAtWorld(mug, cupCenter.add(offset), q);
        handle.add(offset);
      }
      a.reach?.(free, handle, release < 1 ? "contact" : undefined);
      grip(frame, actor, "right", mug.name, handle);
    }
  }

  function visit(run: LeisureRunView, frame: PairFrame) {
    const [guestIndex, hostIndex] = run.actors,
      guest = cast[guestIndex],
      host = cast[hostIndex];
    const desk = room.workstations[hostIndex];
    let prop = books.get(hostIndex);
    if (!prop) {
      prop = visitBook(kit, root, hostIndex);
      books.set(hostIndex, prop);
    }
    prop.book.visible = true;
    prop.book.position.copy(root.worldToLocal(desk.point("paper"))).y += 0.035;
    const marking = run.progress < 0.23 || run.progress > 0.79;
    const closure =
      T.MathUtils.smoothstep(run.progress, 0.08, 0.23) *
      (1 - T.MathUtils.smoothstep(run.progress, 0.79, 0.95));
    prop.spread[0].rotation.z = closure * 2.88;
    frame.bookmark = closure > 0.01;
    const page = world(prop.ribbon);
    faceStation(guest, host.root.position);
    const engage = T.MathUtils.smoothstep(run.progress, 0.23, 0.30) *
      (1 - T.MathUtils.smoothstep(run.progress, 0.72, 0.79));
    const turn = T.MathUtils.smoothstep(engage, 0.46, 1);
    faceStation(host, page.clone().lerp(guest.root.position, turn));
    host.lookAtPoint?.(engage > 0.48 ? actorPoint(guest, 0, 0.58, 0) : page);
    guest.lookAtPoint?.(engage > 0.48 ? actorPoint(host, 0, 0.58, 0) : page);
    guest.setExpression?.(marking ? "think" : "happy");
    host.setExpression?.(marking ? "focus" : "happy");
    host.setLeisurePose?.(
      T.MathUtils.lerp(0.095, 0.05 * Math.sin(run.seconds * 3), engage),
      0,
      0,
      0,
      (1 - engage) * Math.min(0.18, 0.82 / host.root.scale.x - 0.52),
    );
    guest.setLeisurePose?.(
      0.04 * Math.cos(run.seconds * 3),
      0.045 * Math.sin(run.seconds * 2),
      0,
      0,
    );
    guest.reach?.(
      actorPoint(guest, -0.47, 0.46, 0.39),
      actorPoint(guest, 0.47, 0.53 + 0.12 * Math.sin(run.seconds * 3), 0.45),
    );
    host.setHandOccupied?.(engage < 1);
    const pull = T.MathUtils.smoothstep(engage, 0, 0.62);
    const hand = page.clone().lerp(actorPoint(host, 0.48, 0.49, 0.35), pull);
    hand.addScaledVector(new T.Vector3(0, 0.08, 0.16).applyQuaternion(host.root.quaternion),
      Math.sin(Math.PI * pull));
    host.reach?.(null, hand, engage < 1 ? "contact" : undefined);
    if (marking) grip(frame, hostIndex, "right", prop.ribbon.name, page);
  }

  function release(runs: readonly LeisureRunView[]) {
    for (const [id, old] of active) {
      if (
        runs.some(
          (r) => r.id === id && r.phase === "using" && r.key === old.key,
        )
      )
        continue;
      for (const actor of old.actors) {
        resetLeisureActor(cast[actor]);
        mugs[actor].visible = false;
      }
      if (old.key === "pingpong") {
        restorePaddle();
        restoreBall();
        secondPaddle.visible = false;
      }
      if (old.key === "arcade") {
        stick.rotation.set(0, 0, 0);
        buttons.forEach((b, i) => {
          b.position.y = buttonY[i];
        });
        screen.material = idleScreen;
      }
      if (old.key === "sofaChat") {
        restorePillow();
        restoreOtherPillow();
      }
      if (old.key === "visit") {
        const prop = books.get(old.actors[1]);
        if (prop) prop.book.visible = false;
      }
      active.delete(id);
    }
  }

  return {
    release,
    draw(runs: readonly LeisureRunView[]) {
      release(runs);
      frames = [];
      for (const run of runs) {
        if (
          run.phase !== "using" ||
          !pairKeys.has(run.key) ||
          run.actors.length !== 2
        )
          continue;
        active.set(run.id, run);
        const frame: PairFrame = {
          id: run.id,
          key: run.key,
          actors: [...run.actors],
          grips: [],
        };
        frames.push(frame);
        switch (run.key) {
          case "pingpong":
            playPingPong(run, frame);
            break;
          case "arcade":
            playArcade(run, frame);
            break;
          case "visit":
            visit(run, frame);
            break;
          case "sofaChat":
            chat(run, frame, true);
            break;
          case "pantryChat":
            chat(run, frame, false);
            break;
        }
      }
    },
    snapshot() {
      return {
        runs: frames,
        playingBall: secondPaddle.visible,
        heldPaddles: secondPaddle.visible ? 2 : 0,
        heldCups: mugs.filter((m) => m.visible).length,
        ballPosition: world(ball).toArray(),
        paddleFaces: faces.map((f) => world(f).toArray()),
        visibleBooks: [...books.values()].filter((p) => p.book.visible).length,
      };
    },
    dispose() {
      release([]);
      frames = [];
      root.removeFromParent();
      secondPaddle.removeFromParent();
      kit.dispose();
    },
  };
}
