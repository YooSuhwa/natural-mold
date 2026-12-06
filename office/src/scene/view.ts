import * as T from "three";
import {
  defaultAppearance,
  type Appearance,
} from "@moldy/room-client/appearance";
import type { DoorKind } from "./automatic-door";
import type {
  OfficeRoomCollaboration,
  OfficeRoomObject,
} from "../room-collaboration";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { createEmployee } from "../characters/moldy/model";
import { bodyDimensions, type MoldyShape } from "../characters/moldy/shape";
import { ModelKit } from "./model";
import { createRoom, desks } from "./room";

import { WaterBreak, type WorkState } from "./water-break";
import { waterProps } from "./water-props";
import { LeisureDirector, type LeisureKey } from "./leisure";
import { soloLeisureArt } from "./leisure-solo";
import { pairLeisureArt } from "./leisure-pair";
import { pouringIntoCan } from "./leisure-watering";
import { reflectedInterior } from "./finishes";
import { studioBackdrop } from "./interior";
import type { Weather } from "./window-rain";
import type { Daypart } from "./daypart";
import type { OfficeSkin } from "./office-skin";
import { officeFloor } from "./office-floor";
import { OfficeTraffic } from "./traffic";
import { trafficOverlay } from "./traffic-overlay";

import { RoomSeats } from "./room-seats";
import type { ApprovalReading } from "../approval-arrival";
import { liveReception, type ReceptionState } from "./live-reception";
import { createRoomLabels } from "./room-labels";
import { applyRoomWorkPose, clearRoomWorkPose } from "./room-work-pose";
import type { SceneAssignment } from "./room-activity-eligibility";
import {
  createRoomCollaborationScene,
  pickRoomObject,
} from "./room-collaboration-scene";

export interface RoomSceneEmployee {
  id: string;
  name: string;
  teamLead?: boolean;
  question?: boolean;
  appearance: Appearance;
  work: "unknown" | "idle" | "queued" | "running" | "waiting";
  assignments?: readonly SceneAssignment[];
}
export interface RoomSceneState {
  employees: readonly RoomSceneEmployee[];
  arrivals?: readonly { id: string; kind: "greenhouse" | "entrance" }[];
  /** True while this room is rechecking which employees the viewer may see. */
  rosterPending?: boolean;
  replacingRoster?: boolean;
  synchronized: boolean;
  reception?: ReceptionState;
  collaboration?: OfficeRoomCollaboration;
  readingApproval?: ApprovalReading;
  approvedIds?: readonly string[];
  approvalLabel?: string;
  questionLabel?: string;
  teamLeadLabel?: string;
  activityLabels?: Readonly<Record<string, string>>;
}
export interface RoomCameraPose {
  position: [number, number, number];
  target: [number, number, number];
}
function sceneWork(status: RoomSceneEmployee["work"]): WorkState {
  return status === "unknown" || status === "idle" ? status : "busy";
}
function equalLook(a: Appearance, b: Appearance) {
  return (
    a.tint === b.tint &&
    a.shape === b.shape &&
    a.head === b.head &&
    a.face === b.face &&
    a.neck === b.neck &&
    a.hand === b.hand &&
    a.top === b.top
  );
}
function emptyDesk() {
  return { root: new T.Group(), update() {}, dispose() {} };
}

export function mountRealRoomScene(
  canvas: HTMLCanvasElement,
  initial: RoomSceneState,
  onSelect: (id: string) => void,
  dispatcherLabel: string,
  onSelectObject?: (target: OfficeRoomObject) => void,
  onSelectWorkplace?: (target: OfficeWorkplace) => void,
  onDecision?: (id: string, kind: "approval" | "question") => void,
  onLeisure?: (ids: readonly string[]) => void,
  onArrival?: (id: string) => void,
) {
  return mountOffice(
    canvas,
    onSelect,
    undefined,
    false,
    dispatcherLabel,
    null,
    initial,
    onSelectObject,
    onSelectWorkplace,
    onDecision,
    onLeisure,
    onArrival,
  );
}

export type OfficeWorkplace = "reception" | "greenhouse" | "approval" | "board" | "shelf";

export const staff = desks.map((_, index) =>
  index === 0 ? "studio-guide" : "studio-" + (index + 1),
);

const studioShapes: readonly MoldyShape[] = [
  "normal",
  "mini",
  "normal",
  "chubby",
  "tall",
  "normal",
];

export function mountOffice(
  canvas: HTMLCanvasElement,
  onSelect: (id: string) => void,
  portrait:
    | typeof import("../characters/portrait/actor").createPortrait
    | undefined,
  compare: boolean,
  dispatcherLabel: string,
  pose?: string | null,
  initialRoom?: RoomSceneState,
  onSelectObject?: (target: OfficeRoomObject) => void,
  onSelectWorkplace?: (target: OfficeWorkplace) => void,
  onDecision?: (id: string, kind: "approval" | "question") => void,
  onLeisure?: (ids: readonly string[]) => void,
  onArrival?: (id: string) => void,
) {
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  const renderer = new T.WebGLRenderer({
    canvas,
    antialias: true,
    alpha: false,
  });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = T.VSMShadowMap;
  renderer.toneMapping = T.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  const scene = new T.Scene();
  const backdrop = studioBackdrop();
  const reflection = reflectedInterior();
  scene.environment = reflection;
  scene.background = backdrop;
  const kit = new ModelKit();
  const room = createRoom(kit, dispatcherLabel);
  scene.add(room.root);
  const seats = initialRoom ? new RoomSeats(desks.length) : undefined;
  const seatIds = seats ? desks.map(() => "") : [...staff];
  let publishedSeats: readonly (string | null)[] = seats
    ? [...seats.slots]
    : seatIds;
  const seatListeners = new Set<() => void>();
  let roomState: RoomSceneState | undefined;
  let employees = new Map<string, RoomSceneEmployee>();
  let collaboration:
    | ReturnType<typeof createRoomCollaborationScene>
    | undefined;
  const editingSlots = new Set<number>();
  const samples = seatIds.map((id, index) => ({
    ...defaultAppearance(id),
    shape: studioShapes[index],
  }));
  const fittedShapes = [...studioShapes];
  const fittedAppearances = samples.map((appearance) => ({ ...appearance }));
  const pendingFits = new Map<number, Appearance>();
  const cast: Array<
    | ReturnType<typeof createEmployee>
    | ReturnType<NonNullable<typeof portrait>>
    | ReturnType<typeof emptyDesk>
  > = [];
  try {
    for (const [i, id] of seatIds.entries()) {
      const member = seats
        ? emptyDesk()
        : portrait && (!compare || i % 2 === 1)
          ? portrait(room.root, id)
          : createEmployee(kit, room.root, id, samples[i]);
      member.root.position.copy(room.workstations[i].point("seat"));
      const { widthScale, heightScale } = bodyDimensions(fittedShapes[i]);
      member.root.scale.set(widthScale, heightScale, widthScale);
      if (pose === "reception" && i === 0) {
        member.root.position.copy(room.reception.point("visitor"));
        member.root.rotation.y = -0.29;
        if ("reach" in member) {
          const greeting = member.root.localToWorld(
            new T.Vector3(-0.62, 0.7, 0.32),
          );
          member.reach(greeting, null);
        }
      }
      if (pose === "meeting" && i === 0) {
        member.root.position.copy(room.whiteboard.point("presenter"));
        member.root.rotation.y = 0.66;
      }
      if (pose === "meeting" && i === 1) {
        member.root.position.copy(room.meeting.point("questionSeat"));
        member.root.rotation.y = -2.56;
      }
      cast.push(member);
    }
  } catch (error) {
    for (const member of cast) member.dispose();
    room.dispose();
    kit.dispose();
    backdrop.dispose();
    reflection.dispose();
    renderer.dispose();
    renderer.forceContextLoss();
    throw error;
  }
  let traffic: OfficeTraffic | undefined;
  let overlay: ReturnType<typeof trafficOverlay> | undefined;
  let water: WaterBreak | undefined;
  let props: ReturnType<typeof waterProps> | undefined;
  let director: LeisureDirector | undefined;
  let soloArt: ReturnType<typeof soloLeisureArt> | undefined;
  let pairArt: ReturnType<typeof pairLeisureArt> | undefined;

  function leisureDirector() {
    if (!director) {
      const sim = simulation();
      water = new WaterBreak(sim);
      director = new LeisureDirector(sim, water, Math.random,
        (slot) => collaboration?.blocksLeisure(slot) ?? false);
    }
    return director;
  }

  function drawLeisure() {
    if (!director || !water) return;
    const runs = director.views();
    soloArt?.release(runs);
    pairArt?.release(runs);
    if (water.owner !== null) props ??= waterProps(room, cast);
    props?.draw(water);
    if (runs.some((run) => run.key !== "water" && run.actors.length === 1))
      soloArt ??= soloLeisureArt(room, cast);
    if (runs.some((run) => run.actors.length > 1))
      pairArt ??= pairLeisureArt(room, cast);
    soloArt?.draw(runs);
    pairArt?.draw(runs);
    room.pressWater(
      (water.owner !== null && water.phase === "filling") ||
        runs.some(pouringIntoCan),
    );
  }

  function leisureState() {
    const snapshot = director?.snapshot();
    return {
      ...snapshot,
      work: snapshot?.work ?? seatIds.map(() => "unknown" as WorkState),
      runs: snapshot?.runs ?? [],
      claims: snapshot?.claims ?? [],
      automatic: snapshot?.automatic ?? false,
      members: cast.map((member, i) => {
        const trafficMember = traffic?.members[i];
        const hand = member.root.getObjectByName("wardrobe-hand");
        return {
          id: seatIds[i],
          occupied: trafficMember
            ? (trafficMember.occupied?.id ?? null)
            : "desk-" + i,
          target: trafficMember?.target.id ?? "desk-" + i,
          phase: trafficMember?.phase ?? "using",
          position: member.root.position.toArray(),
          radius: bodyDimensions(fittedShapes[i]).radius,
          appearance: { ...fittedAppearances[i] },
          handVisible: !!hand?.visible && hand.children.length > 0,
        };
      }),
      props: {
        solo: soloArt?.snapshot(),
        pair: pairArt?.snapshot(),
        water: props?.status(),
      },
    };
  }

  function requestLeisure(id: string, key: LeisureKey, partnerId?: string) {
    const i = seatIds.indexOf(id);
    const partner =
      partnerId === undefined ? undefined : seatIds.indexOf(partnerId);
    if (i < 0 || partner === -1) return false;
    const accepted = leisureDirector().request(key, i, partner);
    if (accepted) {
      moving = true;
      drawLeisure();
    }
    return accepted;
  }

  let moving = false;
  function simulation() {
    if (!traffic) {
      if (pose === "reception" && "reach" in cast[0]) cast[0].reach(null, null);
      traffic = new OfficeTraffic(
        officeFloor(room),
        seatIds.map((id, i) => ({
          id,
          radius: bodyDimensions(fittedShapes[i]).radius,
        })),
      );
      if (seats) {
        seatIds.forEach((id, index) => {
          if (!id) traffic!.setOccupant(index, null);
        });
      } else {
        overlay = trafficOverlay(traffic);
        scene.add(overlay.mesh);
      }
    }
    return traffic;
  }
  function fitShape(index: number, shape: MoldyShape) {
    if (shape === fittedShapes[index]) return true;
    if (collaboration?.owns(index)) return false;
    // Keep the same mouth, rim and grip through the end of the active sip.
    if (water?.owner === index && water.phase !== "approaching") return false;
    if (
      director
        ?.views()
        .some(
          (run) =>
            run.key !== "water" &&
            run.phase === "using" &&
            run.actors.includes(index),
        )
    )
      return false;
    const { radius, widthScale, heightScale } = bodyDimensions(shape);
    if (traffic && !traffic.tryResize(index, radius)) return false;
    cast[index].root.scale.set(widthScale, heightScale, widthScale);
    fittedShapes[index] = shape;
    return true;
  }

  function changeAppearance(index: number, appearance: Appearance) {
    const member = cast[index];
    if (!member || !("setAppearance" in member)) return;
    if (fitShape(index, appearance.shape)) {
      pendingFits.delete(index);
      member.setAppearance(appearance);
      fittedAppearances[index] = { ...appearance };
      member.root.userData.officeAppearance = fittedAppearances[index];
    } else {
      // Color and accessories can change now. Only the unsafe silhouette waits.
      pendingFits.set(index, appearance);
      fittedAppearances[index] = { ...appearance, shape: fittedShapes[index] };
      member.root.userData.officeAppearance = fittedAppearances[index];
      member.setAppearance(fittedAppearances[index]);
    }
  }

  const sky = new T.HemisphereLight();
  const sun = new T.DirectionalLight();
  const bounce = new T.DirectionalLight();
  bounce.position.set(5, 6, 14);
  const readingLight = new T.PointLight(0xffcc8b, 0, 6, 2);
  readingLight.position.set(-1.35, 1.63, -0.24);
  room.approvals.group.add(readingLight);
  const lighting = {
    morning: {
      sky: 0xfff2df,
      ground: 0xb59482,
      ambient: 1.63,
      beam: 0xffda9d,
      power: 2.28,
      at: [-17, 15, -7],
      fill: 0xfdebd6,
      bounce: 0.64,
      background: "#795f4d",
    },
    noon: {
      sky: 0xfff6e9,
      ground: 0xab8d7e,
      ambient: 1.7,
      beam: 0xffe5bf,
      power: 2.68,
      at: [-9, 23, -3],
      fill: 0xffede2,
      bounce: 0.52,
      background: "",
    },
    evening: {
      sky: 0xffd8ca,
      ground: 0x806f83,
      ambient: 1.18,
      beam: 0xffad72,
      power: 2.18,
      at: [19, 14, -7],
      fill: 0xffcf98,
      bounce: 0.73,
      background: "#624b50",
    },
    night: {
      sky: 0xa5bfdb,
      ground: 0x686075,
      ambient: 1.07,
      beam: 0xc9d9ed,
      power: 0.94,
      at: [-3, 14, 4],
      fill: 0xffdcaf,
      bounce: 0.58,
      background: "#3b4151",
    },
  } as const;
  let weather: Weather = "clear";
  let skin: OfficeSkin = "default";
  let daypart: Daypart = "noon";
  const backgroundWash = new T.Color();
  const cloudLight = new T.Color(0xc6d8e5);
  const winterLight = new T.Color(0xdce8fa);
  const autumnLight = new T.Color(0xf5c691);
  function illuminate(period: Daypart) {
    const light = lighting[period];
    const wet = weather === "rain" && skin !== "christmas";
    room.setSky(period, weather, skin);
    scene.environmentIntensity = period === "night" ? 0.13 : 0.4;
    readingLight.visible = period === "night" || period === "evening";
    readingLight.intensity = period === "night" ? 2.1 : 0.8;
    sun.color.set(light.beam);
    sun.intensity = light.power * (wet ? 0.46 : 1);
    sun.position.fromArray(light.at);
    sky.color.set(light.sky).lerp(cloudLight, wet ? 0.28 : 0);
    if (skin === "christmas") sky.color.lerp(winterLight, 0.24);
    if (skin === "halloween") sky.color.lerp(autumnLight, 0.21);
    sky.groundColor.set(light.ground);
    sky.intensity = light.ambient * (wet ? 1.09 : 1);
    bounce.color.set(light.fill);
    bounce.intensity = light.bounce;
    scene.background = light.background
      ? backgroundWash.set(light.background)
      : backdrop;
  }
  let automaticTime = false;
  function setDaypart(period: Daypart | null) {
    automaticTime = period === null;
    daypart = period ?? localDaypart();
    room.setDaypart(daypart, automaticTime);
    illuminate(daypart);
  }
  function setWeather(next: Weather) {
    weather = next;
    illuminate(daypart);
  }
  function setSkin(next: OfficeSkin) {
    if (skin === next) return;
    skin = next;
    room.setSkin(skin);
    for (const [index, actor] of cast.entries()) {
      if ("setSantaHat" in actor) actor.setSantaHat(skin === "christmas" && index % 2 === 0);
    }
    illuminate(daypart);
  }
  function localDaypart(): Daypart {
    const h = new Date().getHours();
    return h < 6 || h >= 20
      ? "night"
      : h < 11
        ? "morning"
        : h < 17
          ? "noon"
          : "evening";
  }
  setDaypart(seats ? null : "noon");
  sun.castShadow = true;
  sun.shadow.camera.left = -23;
  sun.shadow.camera.right = 23;
  sun.shadow.camera.top = 20;
  sun.shadow.camera.bottom = -20;
  sun.shadow.camera.far = 65;
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.normalBias = 0.02;
  sun.shadow.bias = -0.00018;
  sun.shadow.radius = 8;
  sun.shadow.blurSamples = 12;
  scene.add(sun, sky, bounce);
  const camera = new T.PerspectiveCamera(31, 1, 0.1, 130);
  const controls = new OrbitControls(camera, canvas);
  controls.enablePan = false;
  controls.enableDamping = !reduced.matches;
  controls.minDistance = 2.6;
  controls.maxDistance = 72;
  controls.minPolarAngle = 0.16;
  controls.maxPolarAngle = Math.PI * 0.474;
  const wallNormals = room.walls.map((w) =>
    new T.Vector3(0, 0, 1).applyQuaternion(w.quaternion),
  );
  let overview = true;
  let arrivalCamera: string | null = null;
  function home() {
    arrivalCamera = null;
    overview = true;
    const direction = (camera.aspect < 0.82
      ? new T.Vector3(1, 1.26, 0.35)
      : new T.Vector3(0.74, 0.9, 1)).normalize();
    const right = new T.Vector3(direction.z, 0, -direction.x).normalize();
    const up = direction.clone().cross(right);
    const corners = [
      [-14, 0, -9],
      [14, 0, -9],
      [-14, 0, 9],
      [14, 0, 9],
      [-14, 3.6, -9],
      [14, 3.6, -9],
      [-14, 1.1, 9],
      [-17.63, 3.35, 3.25],
      [-17.63, 3.35, 7.75],
      [-17.63, 0, 7.75],
      [-17.63, 0, -1.2],
    ].map(([x, y, z]) => new T.Vector3(x, y, z));
    // Fit the asymmetric floor and the exterior greenhouse without losing the mockup's camera angle.
    const tan = Math.tan(T.MathUtils.degToRad(camera.fov / 2));
    function extent(axis: T.Vector3, slope: number) {
      const max = Math.max(
        ...corners.map((p) => p.dot(axis) + slope * p.dot(direction)),
      );
      const min = Math.min(
        ...corners.map((p) => p.dot(axis) - slope * p.dot(direction)),
      );
      return { center: (max + min) / 2, distance: (max - min) / (2 * slope) };
    }
    const horizontal = extent(right, tan * camera.aspect * 0.955),
      vertical = extent(up, tan * (camera.aspect > 1.25 ? 0.975 : 0.94));
    controls.target
      .copy(right)
      .multiplyScalar(horizontal.center)
      .addScaledVector(up, vertical.center);
    const lift = (0.5 - controls.target.y) / direction.y;
    controls.target.addScaledVector(direction, lift);
    const distance = Math.max(horizontal.distance, vertical.distance) - lift;
    controls.maxDistance = Math.max(72, distance * 1.6);
    camera.far = Math.max(130, controls.maxDistance + 40);
    camera.updateProjectionMatrix();
    camera.position.copy(controls.target).addScaledVector(direction, distance);
    controls.update();
  }
  const resize = new ResizeObserver(() => {
    const { width, height } = canvas.getBoundingClientRect();
    if (!width || !height) return;
    renderer.setSize(width, height, false);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    if (overview) home();
  });
  resize.observe(canvas);
  const moved = () => {
    arrivalCamera = null;
    overview = false;
  };
  controls.addEventListener("start", moved);
  home();
  const ray = new T.Raycaster();
  let start: T.Vector2 | null = null;
  let drag = false;
  function down(e: PointerEvent) {
    if (!e.isPrimary) {
      drag = true;
      return;
    }
    start = new T.Vector2(e.clientX, e.clientY);
    drag = false;
  }
  function move(e: PointerEvent) {
    if (start && Math.hypot(e.clientX - start.x, e.clientY - start.y) > 5)
      drag = true;
  }
  function up(e: PointerEvent) {
    if (!start || drag || !e.isPrimary) {
      start = null;
      return;
    }
    start = null;
    const r = canvas.getBoundingClientRect();
    ray.setFromCamera(
      new T.Vector2(
        ((e.clientX - r.left) / r.width) * 2 - 1,
        1 - ((e.clientY - r.top) / r.height) * 2,
      ),
      camera,
    );
    const hit = ray
      .intersectObjects(room.root.children, true)
      .find(({ object }) => {
        for (
          let ancestor: T.Object3D | null = object;
          ancestor;
          ancestor = ancestor.parent
        )
          if (!ancestor.visible || ancestor.userData.officeDecoration) return false;
        return true;
      });
    let obj: T.Object3D | null = hit?.object ?? null;
    while (obj) {
      const target = obj.userData.officeRoomObject;
      if (target) {
        if (
          roomState?.synchronized &&
          pickRoomObject(roomState.collaboration, target)
        )
          onSelectObject?.(target);
        break;
      }
      if (typeof obj.userData.employeeId === "string") {
        onSelect(obj.userData.employeeId);
        break;
      }
      if (roomState?.synchronized && onSelectWorkplace) {
        if (obj === room.reception.group) {
          onSelectWorkplace("reception");
          break;
        }
        if (obj === room.glasshouse.group) {
          onSelectWorkplace("greenhouse");
          break;
        }
        if (obj === room.whiteboard.group) {
          onSelectWorkplace("board");
          break;
        }
        if (obj === room.bookcase.group) {
          onSelectWorkplace("shelf");
          break;
        }
        if (obj === room.approvals.group) {
          onSelectWorkplace("approval");
          break;
        }
      }
      obj = obj.parent;
    }
  }
  function cancel() {
    start = null;
  }
  canvas.addEventListener("pointerdown", down);
  canvas.addEventListener("pointermove", move);
  canvas.addEventListener("pointerup", up);
  canvas.addEventListener("pointercancel", cancel);
  let elapsed = 0,
    last = 0;
  const labels =
    seats && canvas.parentElement
      ? createRoomLabels(canvas.parentElement, onSelect, onDecision)
      : null;
  let leisureKey = "";
  let departure: RoomSeats["departure"] = null;
  const workingPose = new Set<number>();
  let autoEnabled = false;
  const endings = new Map<
    string,
    {
      key: string;
      status: "completed" | "failed" | "canceled" | "rejected";
      until: number;
    }
  >();
  function stopEnding(id: string) {
    const i = seatIds.indexOf(id);
    const actor = cast[i];
    if (actor && "setAppearance" in actor) {
      actor.setExpression("neutral");
      actor.setLeisurePose(0, 0, 0, 0);
    }
    endings.delete(id);
  }
  let nextDaypartCheck = 60;
  const reception = seats
    ? liveReception(canvas, room.reception, seatIds, (index) => room.workstations[index].point("delivery"))
    : null;
  const seenArrivals = new Set<string>();
  const growing = new Map<string, number>();
  const arriving = new Map<string, "greenhouse" | "entrance">();
  const pot = room.glasshouse.point("sprout");
  const growthSeconds = 5.2;
  let visitor: { id: string; since: number; actor: ReturnType<typeof createEmployee>; look: Appearance } | undefined;
  function resetVisitor() {
    visitor?.actor.dispose();
    visitor = undefined;
  }
  function announceArrival(id: string, kind: "greenhouse" | "entrance") {
    canvas.dataset.officeArrivalId = id;
    canvas.dataset.officeArrivalKind = kind;
    canvas.dataset.officeArrivalPhase = kind === "greenhouse" ? "growing" : "walking";
    canvas.dataset.officeArrivalDoor = "closed";
    delete canvas.dataset.officeArrivalScale;
    if (kind === "greenhouse") {
      focusGreenhouse(true);
      arrivalCamera = id;
    }
  }
  function grow(root: T.Group, body: ReturnType<typeof bodyDimensions>, progress: number, landing: T.Vector3) {
    const scale = 0.21 + 0.79 * T.MathUtils.smoothstep(progress, 0.11, 0.72);
    const step = T.MathUtils.smoothstep(progress, 0.78, 1);
    root.position.lerpVectors(pot, landing, step);
    root.position.y += 0.18 * Math.sin(step * Math.PI);
    root.rotation.y = Math.atan2(camera.position.x - root.position.x, camera.position.z - root.position.z);
    root.scale.set(body.widthScale * scale, body.heightScale * scale, body.widthScale * scale);
    return scale;
  }
  function completeArrival(id: string, phase: "seated" | "inside") {
    seenArrivals.add(id);
    if (canvas.dataset.officeArrivalId === id) canvas.dataset.officeArrivalPhase = phase;
    if (arrivalCamera === id) {
      saved = null;
      home();
    }
    onArrival?.(id);
  }
  function leaveGreenhouse(id: string) {
    if (arrivalCamera !== id) return;
    focus(room.doors.greenhouse.group.position.clone().add(new T.Vector3(0.8, 0.95, 0)),
      new T.Vector3(7.15, 2.25, -2.2));
    arrivalCamera = id;
  }
  function publishMeeting() {
    if (!seats) return;
    const state = collaboration?.meetingState();
    const count = String(state?.started ?? 0);
    const id = state?.active?.id ?? "";
    const phase = state?.active?.phase ?? "idle";
    if (canvas.dataset.officePeerMeetings !== count)
      canvas.dataset.officePeerMeetings = count;
    if (canvas.dataset.officePeerMeetingId !== id)
      canvas.dataset.officePeerMeetingId = id;
    if (canvas.dataset.officePeerMeetingPhase !== phase)
      canvas.dataset.officePeerMeetingPhase = phase;
  }
  function syncSeats() {
    if (!seats || !roomState) return;
    const sim = simulation(),
      manager = leisureDirector();
    const desired = seats.slots;
    let changed = false;
    for (let i = 0; i < desired.length; i++) {
      const id = desired[i] ?? "";
      if (id && visitor?.id === id) continue;
      const arrival = roomState.synchronized && !reduced.matches && visitor?.id !== id && !seenArrivals.has(id) && !arriving.has(id)
        ? roomState.arrivals?.find((item) => item.id === id)
        : undefined;
      if (id === seatIds[i] && !arrival) continue;
      changed = true;
      stopEnding(seatIds[i]);
      growing.delete(seatIds[i]);
      arriving.delete(seatIds[i]);
      manager.retire(i);
      editingSlots.delete(i);
      drawLeisure();
      workingPose.delete(i);
      pendingFits.delete(i);
      cast[i].dispose();
      seatIds[i] = id;
      const person = employees.get(id);
      if (!person) {
        sim.setOccupant(i, null);
        cast[i] = emptyDesk();
        fittedAppearances[i] = defaultAppearance("");
        fittedShapes[i] = "normal";
        continue;
      }
      const look = person.appearance;
      const dimensions = bodyDimensions(look.shape);
      sim.setOccupant(i, { id, radius: dimensions.radius }, arrival ? sim.floor.visits[arrival.kind] : undefined);
      if (arrival?.kind === "greenhouse") {
        growing.set(id, elapsed);
      } else if (arrival) sim.send(i, sim.floor.desks[i]);
      if (arrival) {
        arriving.set(id, arrival.kind);
        announceArrival(id, arrival.kind);
      }
      const actor = createEmployee(kit, room.root, id, look);
      actor.setSantaHat(skin === "christmas" && i % 2 === 0);
      actor.root.position.copy(sim.members[i].position);
      actor.root.scale.set(
        dimensions.widthScale,
        dimensions.heightScale,
        dimensions.widthScale,
      );
      actor.root.rotation.y = sim.members[i].heading;
      if (arrival?.kind === "greenhouse") grow(actor.root, dimensions, 0, sim.members[i].position);
      cast[i] = actor;
      fittedShapes[i] = look.shape;
      fittedAppearances[i] = { ...look };
      actor.root.userData.officeWorkPose = "neutral";
    }
    if (
      departure &&
      departure !== seats.departure &&
      seatIds[departure.slot] === departure.outgoingId
    ) {
      sim.send(departure.slot, sim.floor.desks[departure.slot]);
    }
    departure = seats.departure;
    for (let i = 0; i < desired.length; i++) {
      const person = employees.get(seatIds[i]);
      if (!person) continue;
      if (
        !equalLook(
          pendingFits.get(i) ?? fittedAppearances[i],
          person.appearance,
        )
      ) {
        changeAppearance(i, person.appearance);
      }
      cast[i].root.userData.officeAppearance = fittedAppearances[i];
      cast[i].root.userData.officeSeat = i;
      const staffActor = cast[i];
      if ("setTeamLead" in staffActor) staffActor.setTeamLead(person.teamLead === true);
      staffActor.root.userData.officeQuestion = person.question === true;

      if (
        endings.has(person.id) &&
        (!roomState.synchronized ||
          person.work !== "idle" ||
          i === departure?.slot)
      )
        stopEnding(person.id);
      const state =
        roomState.synchronized &&
        departure?.slot !== i &&
        !endings.has(person.id)
          && !growing.has(person.id)
          ? sceneWork(person.work)
          : "unknown";
      if (water!.work[i] !== state) manager.updateWork(i, state);
    }
    if (departure) sim.send(departure.slot, sim.floor.visits.greenhouse);
    if (roomState.collaboration || collaboration) {
      collaboration ??= createRoomCollaborationScene(
        kit,
        room,
        sim,
        (slot) => {
          const member = cast[slot];
          return member && "setAppearance" in member ? member : null;
        },
        (slot) => {
          if (
            slot === departure?.slot ||
            editingSlots.has(slot) ||
            growing.has(seatIds[slot]) || arriving.has(seatIds[slot])
          )
            return null;
          return employees.get(seatIds[slot])?.work ?? null;
        },
        (slot) => employees.get(seatIds[slot])?.assignments,
        (slot) => endings.has(seatIds[slot]) ||
          water?.owner === slot ||
          water?.waiting.includes(slot) === true ||
          manager.views().some((run) => run.actors.includes(slot)),
        (slot) => {
          if (endings.has(seatIds[slot])) stopEnding(seatIds[slot]);
          manager.cancel(slot);
          water?.cancel(slot);
          drawLeisure();
        },
      );
      collaboration.sync(
        roomState.collaboration,
        roomState.synchronized,
        roomState.replacingRoster === true,
        reduced.matches,
        roomState.readingApproval,
        roomState.approvedIds,
      );
    }
    publishMeeting();
    const allowLeisure =
      roomState.synchronized && !reduced.matches && employees.size > 0;
    if (allowLeisure !== autoEnabled) {
      autoEnabled = allowLeisure;
      manager.setAutomatic(allowLeisure);
    }
    if (roomState.synchronized && !reduced.matches && !visitor) {
      const overflow = roomState.arrivals?.find(({ id, kind }) =>
        kind === "greenhouse" && employees.has(id) && !desired.includes(id) && !seenArrivals.has(id));
      if (overflow) {
        const look = employees.get(overflow.id)!.appearance;
        const actor = createEmployee(kit, room.root, overflow.id, look);
        visitor = { id: overflow.id, since: elapsed, actor, look };
        announceArrival(overflow.id, "greenhouse");
        grow(actor.root, bodyDimensions(look.shape), 0, sim.floor.visits.greenhouse.use);
      }
    }
    drawLeisure();
    labels?.updateEmployees(
      seatIds.flatMap((id, i) =>
        id ? [{ id, name: employees.get(id)!.name, root: cast[i].root }] : [],
      ),
    );
    if (changed) {
      publishedSeats = seatIds.map((id) => id || null);
      for (const listener of seatListeners) listener();
    }
    moving = true;
  }
  function motionChanged() {
    controls.enableDamping = !reduced.matches;
    if (!roomState) return;
    if (reduced.matches) {
      for (const id of endings.keys()) stopEnding(id);
      if (visitor) {
        completeArrival(visitor.id, "inside");
        resetVisitor();
      }
      for (const [id] of arriving) {
        const slot = seatIds.indexOf(id);
        const member = employees.get(id);
        if (slot < 0 || !member) continue;
        const body = bodyDimensions(member.appearance.shape);
        const actor = cast[slot].root;
        actor.scale.set(body.widthScale, body.heightScale, body.widthScale);
        const sim = simulation();
        sim.setOccupant(slot, { id, radius: body.radius });
        actor.position.copy(sim.members[slot].position);
        completeArrival(id, "seated");
      }
      growing.clear();
      arriving.clear();
    }
    syncSeats();
  }
  if (seats) reduced.addEventListener("change", motionChanged);
  function setRoomState(next: RoomSceneState) {
    if (!seats) return;
    roomState = next;
    employees = new Map(next.employees.map((row) => [row.id, row]));
    if (visitor && !employees.has(visitor.id)) resetVisitor();
    if (canvas.dataset.officeArrivalId && !employees.has(canvas.dataset.officeArrivalId)) {
      delete canvas.dataset.officeArrivalId;
      delete canvas.dataset.officeArrivalKind;
      delete canvas.dataset.officeArrivalPhase;
      delete canvas.dataset.officeArrivalDoor;
      delete canvas.dataset.officeArrivalScale;
    }
    reception?.update(next.synchronized ? next.reception ?? null : null,
      next.employees.map(({ id, name, appearance }) => ({ id, name, tint: appearance.tint })));
    if (!next.employees.length) {
      if (next.rosterPending) seats.suspend();
      else seats.clear();
    } else {
      seats.reconcile(
        [...employees.keys()],
        next.synchronized
          ? new Set(
              next.employees
                .filter((row) => sceneWork(row.work) === "busy")
                .map((row) => row.id),
            )
          : null,
      );
    }
    syncSeats();
  }
  let nextFitCheck = 0;
  const tick = (ms: number) => {
    const dt = last ? Math.min(0.05, (ms - last) / 1000) : 0;
    last = ms;
    elapsed += dt;
    room.tickClock(ms);
    room.tickEquipment(elapsed, reduced.matches);
    room.aquarium.swim(reduced.matches ? 0 : elapsed);
    room.tickSeasonal(dt, reduced.matches);
    if (reception) reception.tick(elapsed, dt, reduced.matches);
    else room.reception.tick(reduced.matches ? 0.5 : elapsed, reduced.matches ? 0 : dt);
    if (automaticTime && elapsed >= nextDaypartCheck) {
      nextDaypartCheck = elapsed + 60;
      setDaypart(null);
    }
    if (!reduced.matches) room.tickWindow(dt);
    if (moving && traffic) {
      traffic.tick(dt);
      if (visitor) {
        const age = elapsed - visitor.since;
        const body = bodyDimensions(visitor.look.shape);
        const { use, approach } = traffic.floor.visits.greenhouse;
        const actor = visitor.actor.root;
        if (age < growthSeconds) {
          const scale = grow(actor, body, age / growthSeconds, use);
          canvas.dataset.officeArrivalScale = scale.toFixed(2);
        } else {
          const walk = age - growthSeconds;
          if (canvas.dataset.officeArrivalPhase === "growing") leaveGreenhouse(visitor.id);
          const door = traffic.doors.greenhouse;
          actor.position.lerpVectors(use, approach, Math.min(1, Math.max(0, (walk - 0.62) / 1.25)));
          actor.rotation.y = Math.atan2(approach.x - use.x, approach.z - use.z);
          door.advance(dt, [{ position: door.center, radius: body.radius }]);
          canvas.dataset.officeArrivalPhase = "walking";
          if (door.openness > 0.8) canvas.dataset.officeArrivalDoor = "open";
          if (walk > 2.35) {
            completeArrival(visitor.id, "inside");
            resetVisitor();
            syncSeats();
          }
        }
        visitor?.actor.update(elapsed);
      }
      room.doors.entrance.setOpen(traffic.doors.entrance.openness);
      room.doors.greenhouse.setOpen(traffic.doors.greenhouse.openness);
      if (departure && seats) {
        const current = traffic.members[departure.slot];
        if (
          current.phase === "using" &&
          current.occupied === traffic.floor.visits.greenhouse &&
          seats.finishDeparture(departure)
        )
          syncSeats();
      }
      director?.tick(dt, daypart);
      traffic.members.forEach((m, i) => {
        cast[i].root.position.copy(m.position);
        cast[i].root.rotation.y = m.heading;
        const since = growing.get(seatIds[i]);
        if (since !== undefined) {
          const progress = Math.min((elapsed - since) / growthSeconds, 1);
          const shape = bodyDimensions(fittedShapes[i]);
          const scale = grow(cast[i].root, shape, progress, m.position);
          if (canvas.dataset.officeArrivalId === seatIds[i]) canvas.dataset.officeArrivalScale = scale.toFixed(2);
          if (progress >= 1) {
            growing.delete(seatIds[i]);
            leaveGreenhouse(seatIds[i]);
            traffic?.send(i, traffic.floor.desks[i]);
            if (canvas.dataset.officeArrivalId === seatIds[i])
              canvas.dataset.officeArrivalPhase = "walking";
            syncSeats();
          }
        }
        const arrival = arriving.get(seatIds[i]);
        if (!arrival || !traffic) return;
        const currentArrival = canvas.dataset.officeArrivalId === seatIds[i];
        if (currentArrival && traffic.doors[arrival].openness > 0.8)
          canvas.dataset.officeArrivalDoor = "open";
        if (m.phase === "using" && m.occupied === traffic.floor.desks[i]) {
          arriving.delete(seatIds[i]);
          completeArrival(seatIds[i], "seated");
        }
      });
    }
    if (pendingFits.size && elapsed >= nextFitCheck) {
      nextFitCheck = elapsed + 0.12;
      for (const [index, appearance] of pendingFits) {
        if (fitShape(index, appearance.shape)) {
          const member = cast[index];
          if ("setAppearance" in member) {
            member.setAppearance(appearance);
            fittedAppearances[index] = { ...appearance };
            member.root.userData.officeAppearance = fittedAppearances[index];
          }
          pendingFits.delete(index);
        }
      }
    }
    overlay?.draw();
    cast.forEach((c, i) =>
      c.update(reduced.matches ? 0.5 : elapsed + i * 0.71, camera),
    );
    if (roomState && traffic) {
      for (const [i, actor] of cast.entries()) {
        if (!("setAppearance" in actor)) continue;
        const work = employees.get(seatIds[i])?.work ?? "unknown";
        const m = traffic.members[i];
        if (
          !collaboration?.owns(i) &&
          sceneWork(work) === "busy" &&
          m.phase === "using" &&
          m.occupied === traffic.floor.desks[i]
        ) {
          applyRoomWorkPose(
            actor,
            work,
            reduced.matches || !roomState.synchronized ? 0.5 : elapsed,
            room.workstations[i],
          );
          actor.root.userData.officeWorkPose = work;
          workingPose.add(i);
        } else if (workingPose.delete(i)) {
          actor.root.userData.officeWorkPose = "neutral";
          clearRoomWorkPose(actor);
        }
      }
      for (const [id, ending] of endings) {
        if (elapsed >= ending.until) {
          stopEnding(id);
          syncSeats();
          continue;
        }
        const actor = cast[seatIds.indexOf(id)];
        if (!actor || !("setAppearance" in actor)) continue;
        const phase = 1 - (ending.until - elapsed) / 0.85;
        actor.setExpression(
          ending.status === "completed"
            ? "happy"
            : ending.status === "failed"
              ? "error"
              : ending.status === "rejected"
                ? "sad"
                : "neutral",
        );
        actor.setLeisurePose(0.09 * Math.sin(Math.PI * phase), 0, 0, 0);
      }
    }
    drawLeisure();
    collaboration?.tick(dt, ms, reduced.matches);
    if (collaboration) {
      publishMeeting();
      const approval = collaboration.approvalState();
      const fields = {
        officeApprovalLine: JSON.stringify(approval.line),
        officeApprovalSlots: String(approval.slots),
        officeApprovalVisualOverflow: String(approval.overflow),
        officeApprovalStamps: String(approval.stamps),
        officeApprovalStampMark: String(approval.stampMark),
      };
      for (const [key, value] of Object.entries(fields))
        if (canvas.dataset[key] !== value) canvas.dataset[key] = value;
    }
    controls.update();
    room.walls.forEach((wall, index) => {
      const normal = wallNormals[index];
      wall.visible = normal.dot(camera.position) >= normal.dot(wall.position);
    });
    renderer.render(scene, camera);
    if (roomState && traffic) {
      const hobbies = new Map<number, string>();
      for (const activity of director?.views() ?? []) {
        for (const slot of activity.actors) hobbies.set(slot, activity.key);
      }
      const leisure = [...hobbies.keys()].map((slot) => seatIds[slot]).filter(Boolean);
      const key = leisure.join("/");
      if (leisureKey !== key) {
        leisureKey = key;
        onLeisure?.(leisure);
      }
      for (const [slot, member] of traffic.members.entries()) {
        const work = employees.get(seatIds[slot])?.work;
        const action = member.phase !== "using" ? "moving" : hobbies.get(slot) ??
          (work === "running" ? "thinking" : work === "queued" ? "working" : undefined);
        cast[slot].root.userData.officeActivity = action;
      }
    }
    labels?.draw(camera, roomState);
  };
  function visibility() {
    last = 0;
    if (automaticTime && !document.hidden) setDaypart(null);
    renderer.setAnimationLoop(document.hidden ? null : tick);
  }
  visibility();
  document.addEventListener("visibilitychange", visibility);
  let saved: { position: T.Vector3; target: T.Vector3 } | null = null;
  function focus(point: T.Vector3, direction = new T.Vector3(0.9, 2, 5.6)) {
    arrivalCamera = null;
    saved ??= {
      position: camera.position.clone(),
      target: controls.target.clone(),
    };
    overview = false;
    controls.target.copy(point);
    camera.position
      .copy(point)
      .addScaledVector(direction, Math.max(1, 1 / camera.aspect));
    controls.update();
  }
  function focusGreenhouse(arrival = false) {
    const direction = arrival
      ? new T.Vector3(5.85, 1.05, -1.18)
      : new T.Vector3(-2.15, 4.0, 9.3);
    focus(arrival ? pot.clone().add(new T.Vector3(0.42, 0.58, 0)) : room.glasshouse.point("closeup"), direction);
  }
  function focusDispenser(side: boolean) {
    const offset = side
      ? new T.Vector3(-3, 2.4, 2.9)
      : new T.Vector3(1.8, 1.65, 4.5);
    offset.applyQuaternion(room.water.group.quaternion);
    // Frame both the machine and the employee who turns away to sip.
    focus(room.water.group.localToWorld(new T.Vector3(0, 0.93, 1.13)), offset);
  }
  function focusActivity(index: number) {
    const run = director
      ?.views()
      .find((r) => r.phase === "using" && r.actors.includes(index));
    if (!run) return false;
    const actor = cast[index].root.position;
    if (run.key === "pingpong") {
      const target = room.pingPong.group.localToWorld(new T.Vector3(0, 1.1, 0));
      const direction = new T.Vector3(-0.12, 0.76, -1).normalize();
      // Frame both players' full width from the meeting side, clear of the sofa back.
      const distance = Math.max(
        4.8,
        3.56 /
          (Math.tan(T.MathUtils.degToRad(camera.fov / 2)) *
            Math.max(1, camera.aspect)),
      );
      focus(target, direction.multiplyScalar(distance));
    } else if (run.key === "arcade") {
      const cabinet = room.arcade.group;
      focus(
        cabinet.localToWorld(new T.Vector3(0, 1.18, 0.85)),
        new T.Vector3(0.85, 2.9, 5.6).applyQuaternion(cabinet.quaternion),
      );
    } else if (
      (run.key === "read" || run.key === "magazine") &&
      run.step === "reading"
    ) {
      focus(
        actor.clone().add(new T.Vector3(0, 0.48, 0.28)),
        new T.Vector3(2.2, 2.75, 3.3),
      );
    } else if (run.key === "coffee" && run.step === "sipping") {
      focus(
        actor.clone().add(new T.Vector3(0.19, 0.82, 0.2)),
        new T.Vector3(3.25, 1.9, 1.35),
      );
    } else if (run.key === "plant") {
      if (run.step === "filling") focusDispenser(true);
      else {
        const soil = room.loungePlant.point("soil");
        const forward = soil.clone().sub(actor).setY(0).normalize();
        const offset = new T.Vector3(forward.z, 0, -forward.x)
          .multiplyScalar(4.6)
          .addScaledVector(forward, 0.72)
          .setY(2.35);
        focus(
          soil.clone().lerp(actor.clone().add(new T.Vector3(0, 1.05, 0)), 0.48),
          offset,
        );
      }
    } else return false;
    return true;
  }

  function doorState(id: string) {
    const i = seatIds.indexOf(id);
    if (i < 0) return null;
    const member = traffic?.members[i];
    const desk = "desk-" + i;
    const target = member?.target.id ?? desk;
    const onVisit = target === "entrance" || target === "greenhouse";
    const inActivity = director?.views().some((run) => run.actors.includes(i));
    const free =
      !inActivity &&
      (target === desk || onVisit) &&
      water?.work[i] !== "busy" &&
      water?.owner !== i &&
      !water?.waiting.includes(i);
    const available = (kind: DoorKind) =>
      free &&
      target !== kind &&
      !traffic?.members.some(
        (other, index) =>
          index !== i &&
          (other.target.id === kind || other.occupied?.id === kind),
      );
    return {
      target,
      place: member ? member.occupied?.id : desk,
      moving: member
        ? member.phase !== "using" || member.target !== member.occupied
        : false,
      x: member?.position.x ?? cast[i].root.position.x,
      z: member?.position.z ?? cast[i].root.position.z,
      entranceOpen: traffic?.doors.entrance.openness ?? 0,
      greenhouseOpen: traffic?.doors.greenhouse.openness ?? 0,
      canExit: available("entrance"),
      canVisit: available("greenhouse"),
      canReturn: onVisit,
    };
  }

  if (initialRoom) setRoomState(initialRoom);
  return {
    setRoomState,
    setSelectedObject(target: OfficeRoomObject | null) {
      collaboration?.setSelected(
        target &&
          roomState?.synchronized &&
          pickRoomObject(roomState.collaboration, target)
          ? target
          : null,
      );
    },
    getSeats: () => publishedSeats,
    subscribeSeats(listener: () => void) {
      seatListeners.add(listener);
      return () => {
        seatListeners.delete(listener);
      };
    },
    finish(
      assignmentId: string,
      id: string,
      status: "completed" | "failed" | "canceled" | "rejected",
    ) {
      const i = seatIds.indexOf(id);
      if (
        i < 0 ||
        !roomState?.synchronized ||
        reduced.matches ||
        collaboration?.owns(i) ||
        employees.get(id)?.work !== "idle" ||
        endings.get(id)?.key === assignmentId
      )
        return;
      leisureDirector().updateWork(i, "unknown");
      drawLeisure();
      endings.set(id, { key: assignmentId, status, until: elapsed + 0.85 });
    },
    getCameraPose(): RoomCameraPose {
      return {
        position: camera.position.toArray(),
        target: controls.target.toArray(),
      };
    },
    setCameraPose(pose: RoomCameraPose) {
      if (![...pose.position, ...pose.target].every(Number.isFinite)) return;
      overview = false;
      camera.position.fromArray(pose.position);
      controls.target.fromArray(pose.target);
      controls.update();
    },
    setEmployeeAppearance(slotId: string, appearance: Appearance) {
      changeAppearance(seatIds.indexOf(slotId), appearance);
    },
    resetEmployeeAppearance(slotId: string) {
      const index = seatIds.indexOf(slotId);
      if (index >= 0) changeAppearance(index, samples[index]);
    },
    doorState,
    visit(id: string, destination: DoorKind | "desk") {
      const state = doorState(id);
      if (
        !state ||
        !(destination === "desk"
          ? state.canReturn
          : destination === "entrance"
            ? state.canExit
            : state.canVisit)
      )
        return;
      const sim = simulation();
      const i = seatIds.indexOf(id);
      const door = destination === "desk" ? state.target : destination;
      sim.send(
        i,
        destination === "desk"
          ? sim.floor.desks[i]
          : sim.floor.visits[destination],
      );
      moving = true;
      if (door === "entrance" || door === "greenhouse") {
        const center = sim.floor.doorways[door].clone().setY(1.02);
        focus(center, new T.Vector3(8.7, 4.7, 5.2));
      }
    },
    updateWork(id: string, state: WorkState) {
      const i = seatIds.indexOf(id);
      if (i < 0) return;
      leisureDirector().updateWork(i, state);
      moving = true;
      const sim = simulation();
      const trip = sim.members[i].target;
      if (
        state === "busy" &&
        (trip.id === "entrance" || trip.id === "greenhouse")
      )
        sim.send(i, sim.floor.desks[i]);
      drawLeisure();
    },
    waterBreak(id: string) {
      const index = seatIds.indexOf(id);
      if (index < 0 || !leisureDirector().requestWaterBreak(index))
        return false;
      moving = true;
      drawLeisure();
      return true;
    },
    requestLeisure,
    leisureState,
    setLeisureAutomatic(enabled: boolean) {
      leisureDirector().setAutomatic(enabled);
      moving = true;
    },
    setEmployeeEditing(id: string, editing: boolean) {
      const index = seatIds.indexOf(id);
      if (index < 0) return;
      if (editing) editingSlots.add(index);
      else editingSlots.delete(index);
      leisureDirector().setEditing(index, editing);
      if (collaboration) syncSeats();
      drawLeisure();
    },
    resyncLeisure() {
      director?.reset();
      drawLeisure();
    },
    waterState() {
      return {
        phase: water?.owner == null ? "off" : water.phase,
        owner: water?.owner ?? null,
        waiting: water?.waiting.slice() ?? [],
        work: water?.work.slice() ?? seatIds.map(() => "unknown"),
        props: props?.status(),
      };
    },
    gather(at: "meeting" | "approval" | "desks") {
      director?.cancelAll();
      drawLeisure();
      simulation().gather(at);
      moving = true;
    },
    release() {
      return simulation().release();
    },
    debug(enabled: boolean) {
      simulation();
      overlay!.mesh.visible = enabled;
    },
    trafficState() {
      return (
        traffic?.members.map((m) => ({
          id: m.id,
          occupied: m.occupied?.id,
          target: m.target.id,
          phase: m.phase,
          yielding: m.yielding,
        })) ?? []
      );
    },
    get renderedFrames() {
      return renderer.info.render.frame;
    },
    diagnostics() {
      return {
        contextsIntact:
          !renderer.getContext().isContextLost() &&
          cast.every(
            (member) => !("contextIntact" in member) || member.contextIntact(),
          ),
        daypart,
        weather,
        memory: { ...renderer.info.memory },
        frames: renderer.info.render.frame,
        camera: camera.position.toArray(),
        target: controls.target.toArray(),
        staffCount: seatIds.filter(Boolean).length,
        courier: room.reception.courierState(),
        leisure: leisureState(),
        zoom: controls.getDistance(),
        limits: [controls.minDistance, controls.maxDistance],
        draws: renderer.info.render.calls,
        staffScreen: cast.map(({ root }) =>
          root.position
            .clone()
            .add(new T.Vector3(0, root.scale.y * 0.69, 0))
            .project(camera)
            .toArray(),
        ),
      };
    },
    home() {
      saved = null;
      home();
    },
    focus(id: string) {
      const i = seatIds.indexOf(id);
      if (water?.owner === i && water.phase !== "approaching") {
        focusDispenser(false);
        return;
      }
      if (i >= 0 && focusActivity(i)) return;
      if (i >= 0)
        focus(cast[i].root.position.clone().add(new T.Vector3(0, 0.7, 0)));
    },
    board() {
      focus(room.whiteboard.point("closeup"), new T.Vector3(-5.9, 3.8, 7));
    },
    reviewDesk() {
      const line = simulation().floor.approval;
      const page = roomState?.collaboration?.approvals;
      const count = page?.complete
        ? Math.min(line.length, page.items.length)
        : 0;
      const points = [
        ...line.slice(0, Math.max(1, count)).map((p) => p.use),
        room.approvals.group.localToWorld(new T.Vector3(-2.1, 1.4, 1)),
        room.approvals.group.localToWorld(new T.Vector3(2.1, 1.4, 1)),
      ];
      const center = new T.Box3()
        .setFromPoints(points)
        .getCenter(new T.Vector3());
      const direction = new T.Vector3(-2.65, 8.9, -7.4).normalize();
      const right = new T.Vector3(0, 1, 0).cross(direction).normalize();
      const up = direction.clone().cross(right);
      const slope = Math.tan(T.MathUtils.degToRad(camera.fov * 0.5));
      let distance = 5.5;
      for (const p of points) {
        const delta = p.clone().sub(center);
        const depth = delta.dot(direction);
        distance = Math.max(
          distance,
          depth +
            (Math.abs(delta.dot(right)) + 0.89) / (slope * camera.aspect * 0.9),
          depth + (Math.abs(delta.dot(up)) + 0.45) / (slope * 0.9),
        );
      }
      // The fit above already includes the actual viewport aspect and all occupied queue spots.
      focus(
        center,
        direction.multiplyScalar(distance / Math.max(1, 1 / camera.aspect)),
      );
    },
    shelf() {
      focus(room.bookcase.point("book"), new T.Vector3(0.3, 1.1, 5.1));
    },
    dispenser: focusDispenser,
    reception() {
      focus(room.reception.point("closeup"), new T.Vector3(4.8, 3.94, -5.62));
    },
    greenhouse() { focusGreenhouse(); },
    server() {
      focus(room.server.point("closeup"), new T.Vector3(1.9, 1.35, 5.4));
    },
    restore() {
      arrivalCamera = null;
      if (!saved) {
        home();
        return;
      }
      camera.position.copy(saved.position);
      controls.target.copy(saved.target);
      controls.update();
      saved = null;
    },
    orbit(angle: number, scale: number) {
      arrivalCamera = null;
      overview = false;
      const offset = camera.position.clone().sub(controls.target);
      offset
        .applyAxisAngle(new T.Vector3(0, 1, 0), angle)
        .setLength(
          T.MathUtils.clamp(
            offset.length() * scale,
            controls.minDistance,
            controls.maxDistance,
          ),
        );
      camera.position.copy(controls.target).add(offset);
      controls.update();
    },
    setDaypart,
    setWeather,
    setSkin,
    night(enabled: boolean) {
      setDaypart(enabled ? "night" : "noon");
    },
    dispose() {
      renderer.setAnimationLoop(null);
      document.removeEventListener("visibilitychange", visibility);
      canvas.removeEventListener("pointerdown", down);
      canvas.removeEventListener("pointermove", move);
      canvas.removeEventListener("pointerup", up);
      canvas.removeEventListener("pointercancel", cancel);
      resize.disconnect();
      if (seats) {
        seats.clear();
        reduced.removeEventListener("change", motionChanged);
        delete canvas.dataset.officeCourierDeliveries;
        delete canvas.dataset.officeCourierAssignment;
        delete canvas.dataset.officeCourierPhase;
        delete canvas.dataset.officeCourierDrops;
        delete canvas.dataset.officePeerMeetings;
        delete canvas.dataset.officePeerMeetingId;
        delete canvas.dataset.officePeerMeetingPhase;
      }
      labels?.dispose();
      collaboration?.dispose();
      seatListeners.clear();
      endings.clear();
      controls.dispose();
      director?.reset();
      drawLeisure();
      soloArt?.dispose();
      pairArt?.dispose();
      props?.dispose();
      cast.forEach((c) => c.dispose());
      resetVisitor();
      reception?.dispose();
      room.dispose();
      kit.dispose();
      backdrop.dispose();
      reflection.dispose();
      overlay?.dispose();
      sun.shadow.dispose();
      readingLight.dispose();
      scene.clear();
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
}
