import { GearHabits } from "./gear-habits";
import { HABIT_DURATION, REST_PALM, type GearSlot } from "../characters/moldy";
import { pairFocus, filingFocus, courierFocus, type WorkFocus } from "./work-focus";
import { employeeFocus } from "./employee-focus";
import { emerge, growthSeconds } from "./greenhouse-arrival";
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
import { createEmployee } from "../characters/moldy";
import { bodyDimensions, type MoldyShape } from "../characters/moldy";
import { ModelKit } from "./model";
import { createRoom, desks } from "./room";

import { Commute } from "./commute";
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
import { mannerFor } from "../manner";
import { resetLeisureActor } from "./leisure-art";
import { deskReaction, endingDuration, foldedReport, type Reaction } from "./desk-reactions";
import { applyRoomWorkPose, clearRoomWorkPose } from "./room-work-pose";
import type { SceneAssignment } from "./room-activity-eligibility";
import type { CompletedReport } from "./live-handoff";
import { collectGpuTimes, type RenderTiming, type TimerQueryExtension } from "./render-timing";
import {
  createRoomCollaborationScene,
  pickRoomObject,
} from "./room-collaboration-scene";

export interface RoomSceneEmployee {
  id: string;
  name: string;
  teamLead?: boolean;
  question?: boolean;
  waitingForPeer?: boolean;
  continueBreak?: boolean;
  appearance: Appearance;
  work: "unknown" | "idle" | "queued" | "running" | "waiting";
  assignments?: readonly SceneAssignment[];
}
export interface RoomSceneState {
  employees: readonly RoomSceneEmployee[];
  arrivals?: readonly { id: string; kind: "greenhouse" | "entrance" }[];
  reports?: readonly CompletedReport[];
  requestsOnly?: boolean;
  followWork?: boolean;
  autoLeisure?: boolean;
  afterHours?: boolean;
  rosterPending?: boolean;
  replacingRoster?: boolean;
  synchronized: boolean;
  reception?: ReceptionState;
  collaboration?: OfficeRoomCollaboration;
  readingApproval?: ApprovalReading;
  approvedIds?: readonly string[];
  localApproval?: string;
  approvalLabel?: string;
  questionLabel?: string;
  teamLeadLabel?: string;
  activityLabels?: Readonly<Record<string, string>>;
}
export interface RoomCameraPose {
  overview?: boolean;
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
  onSelect: (id: string, key?: string) => void,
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

export const studioShapes: readonly MoldyShape[] = [
  "normal",
  "mini",
  "normal",
  "chubby",
  "tall",
  "normal",
];

export function mountOffice(
  canvas: HTMLCanvasElement,
  onSelect: (id: string, key?: string) => void,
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
  const seasonalSkies = new Map<Exclude<OfficeSkin, "default">, T.CanvasTexture>();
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
    ReturnType<typeof createEmployee> | ReturnType<typeof emptyDesk>
  > = [];
  try {
    for (const [i, id] of seatIds.entries()) {
      const member = seats
        ? emptyDesk()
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
        (slot) => collaboration?.blocksLeisure(slot) ?? false,
        () => !!visitor || !!arriving.size || !!collaboration?.meetingState().active ||
          !!roomState?.employees.some((person) => person.question || person.work === "waiting"),
        () => room.windowScene === "christmas");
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
    if (runs.some((run) => run.key !== "water" && (run.actors.length === 1 || run.key === "window")))
      soloArt ??= soloLeisureArt(room, cast);
    if (runs.some((run) => run.actors.length > 1 && run.key !== "window"))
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
  const autumnLight = new T.Color(0xc1a3f7);
  function fitSeasonalSky() {
    if (skin === "default") return;
    const texture = seasonalSkies.get(skin)!;
    const ratio = camera.aspect / (texture.image.width / texture.image.height);
    texture.repeat.set(Math.min(1, ratio), Math.min(1, 1 / ratio));
    texture.offset.set(1 - texture.repeat.x, 1 - texture.repeat.y);
  }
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
    sky.groundColor.set(light.ground);
    sky.intensity = light.ambient * (wet ? 1.09 : 1);
    bounce.color.set(light.fill);
    bounce.intensity = light.bounce;
    if (skin === "default") {
      scene.background = light.background ? backgroundWash.set(light.background) : backdrop;
    } else {
      if (!seasonalSkies.has(skin)) seasonalSkies.set(skin, studioBackdrop(skin));
      scene.background = seasonalSkies.get(skin)!;
      fitSeasonalSky();
      const winter = skin === "christmas";
      sky.color.lerp(winter ? winterLight : autumnLight, winter ? 0.47 : 0.65);
      sky.intensity *= winter ? 0.94 : 0.83;
      sun.color.lerp(new T.Color(winter ? 0xffddb0 : 0xff9f59), 0.56);
      bounce.color.lerp(new T.Color(winter ? 0x9dded9 : 0xd3aaff), 0.64);
    }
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
      if ("setHolidayHat" in actor) actor.setHolidayHat(index % 2 === 0 ? skin : "default");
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
  const pressCamera = new T.PerspectiveCamera(32, 1, 0.05, 130);
  const pressTarget = room.approvals.group.localToWorld(new T.Vector3(0.32, 1.68, 0.08));
  const pressOffset = new T.Vector3(0.9, 2.22, 2.5);
  let pressSince = -Infinity;
  let showingPress = false;
  let overview = true;
  let arrivalCamera: string | null = null;
  let watching: { id: string; eye: T.Vector3; target: T.Vector3; overview: boolean } | null = null;
  let pullBack: { start: number; eye: T.Vector3; target: T.Vector3; endEye: T.Vector3; endTarget: T.Vector3 } | null = null;
  let workOrigin: { eye: T.Vector3; target: T.Vector3 } | undefined;

  function workShot(): WorkFocus | undefined {
    if (!roomState?.synchronized || !roomState.followWork || reduced.matches) return;
    const transfer = collaboration?.handoffState();
    const meeting = collaboration?.meetingState().active;
    const handoff = transfer && transfer.phase !== "return" && transfer.phase !== "file" ? transfer : null;
    const flight = room.reception.courierTracking();
    if (flight && (!handoff || handoff.phase === "approach") && (!meeting || meeting.phase === "walking"))
      return courierFocus(flight, camera.aspect);
    if (handoff && (handoff.phase !== "approach" || !meeting || meeting.phase === "walking")) {
      return pairFocus("handoff", cast[handoff.fromSlot].root.position, cast[handoff.toSlot].root.position,
        handoff.phase === "approach", room.whiteboard.point("closeup"), camera.aspect);
    }
    if (meeting) {
      return pairFocus("meeting", cast[meeting.senderSlot].root.position, cast[meeting.recipientSlot].root.position,
        meeting.phase === "walking", room.whiteboard.point("closeup"), camera.aspect);
    }
    if (transfer) {
      return filingFocus(
        cast[transfer.toSlot].root.position, transfer.pickup,
        transfer.direction, camera.aspect, transfer.filingTime,
      );
    }
  }

  function followWork(dt: number) {
    if (!overview || watching || arrivalCamera || pullBack) return;
    if (workOrigin && roomState?.replacingRoster && !roomState.synchronized && !reduced.matches) return;
    const next = workShot();
    if (!next) {
      if (!workOrigin) return;
      const { eye, target } = workOrigin;
      workOrigin = undefined;
      delete canvas.dataset.officeWorkFocus;
      if (reduced.matches || !roomState?.synchronized) {
        camera.position.copy(eye);
        controls.target.copy(target);
        camera.lookAt(target);
      } else {
        pullBack = { start: elapsed, eye: camera.position.clone(), target: controls.target.clone(),
          endEye: eye, endTarget: target };
      }
      return;
    }
    const first = !workOrigin;
    workOrigin ??= { eye: camera.position.clone(), target: controls.target.clone() };
    if (canvas.dataset.officeWorkFocus !== next.kind) canvas.dataset.officeWorkFocus = next.kind;
    const blend = 1 - Math.exp(-dt * (next.kind === "courier" && !first ? 9.5 : 4.8));
    controls.target.lerp(next.target, blend);
    camera.position.lerp(next.target.add(next.offset), blend);
    camera.lookAt(controls.target);
  }

  function stopFollowing() {
    workOrigin = undefined;
    delete canvas.dataset.officeWorkFocus;
    pressSince = -Infinity;
    pullBack = null;
    arrivalCamera = null;
    watching = null;
    delete canvas.dataset.officeFollowing;
    if (camera.fov !== 31) {
      camera.fov = 31;
      camera.updateProjectionMatrix();
    }
  }
  function home() {
    stopFollowing();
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
      [-18.59, 3.74, 3.07],
      [-18.59, 3.74, 7.93],
      [-18.59, -0.4, 7.93],
      [-17.63, 0, -1.2],
    ].map(([x, y, z]) => new T.Vector3(x, y, z));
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
    fitSeasonalSky();
    camera.updateProjectionMatrix();
    if (overview) home();
  });
  resize.observe(canvas);
  const moved = () => {
    stopFollowing();
    overview = false;
  };
  controls.addEventListener("start", moved);
  home();
  const ray = new T.Raycaster();
  let start: T.Vector2 | null = null;
  let drag = false;
  function down(e: PointerEvent) {
    if (showingPress) {
      pressSince = -Infinity;
      start = null;
      return;
    }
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
      if (obj.name === "completed-report") {
        const i = files.findIndex(item => item.file === obj);
        const key = filed.get(seatIds[i]);
        if (key && readable(seatIds[i], key)) onSelect(seatIds[i], key);
        break;
      }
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
  const commute = new Commute();
  const workingPose = new Set<number>();
  let autoEnabled = false;
  const files = room.workstations.map(desk => foldedReport(kit, desk.group));
  const filed = new Map<string, string>();
  function readable(id: string, key: string) {
    return roomState?.synchronized && employees.get(id)?.work === "idle" &&
      roomState.reports?.some(row => row.employee === id && row.key === key);
  }
  const gear = new GearHabits();
  const reactions = new Map<string, {
    gearSlot?: GearSlot; gearDuration?: number;
    kind: Reaction; key?: string; target?: T.Vector3; expires: number; start?: number;
  }>();
  function stopReaction(id: string) {
    const actor = cast[seatIds.indexOf(id)];
    if (reactions.get(id)?.start !== undefined && actor && "setAppearance" in actor) {
      if (reactions.get(id)?.gearSlot) actor.stopGearHabit();
      else resetLeisureActor(actor);
    }
    const i = seatIds.indexOf(id);
    if (i >= 0 && filed.has(id) && reactions.get(id)?.kind === "habit") files[i].open(1, false);
    reactions.delete(id);
  }
  function notice(i: number, kind: "welcome" | "startled") {
    if (!traffic || !roomState?.synchronized || reduced.matches) return;
    const target = cast[i].root.position.clone();
    target.y += 0.8;
    let near = -1, best = Infinity;
    for (const [j, m] of traffic.members.entries()) {
      if (i === j || !m.active || m.occupied !== traffic.floor.desks[j] ||
          employees.get(seatIds[j])?.work !== "idle" || reactions.has(seatIds[j]) ||
          collaboration?.owns(j) || endings.has(seatIds[j]) || editingSlots.has(j)) continue;
      const score = m.position.distanceTo(target) - (mannerFor(seatIds[j]) === "social" ? 3 : 0);
      if (score < best) { near = j; best = score; }
    }
    if (near >= 0) reactions.set(seatIds[near], { kind, target, expires: elapsed + 2.6 });
  }
  let nextHabit = 6, habitSeat = 0;
  function idleHabit() {
    if (!director || elapsed < nextHabit) return;
    nextHabit = elapsed + 6.2 + 2.5 * Math.abs(Math.sin(elapsed));
    const available = (id: string) => {
      const i = seatIds.indexOf(id);
      return !!id && i >= 0 && !!director?.idleAtDesk(i) && !reactions.has(id) && !endings.has(id) &&
        mannerFor(id) !== "off";
    };
    const wearsFreely = (id: string) => {
      const i = seatIds.indexOf(id);
      return available(id) && !editingSlots.has(i) && !collaboration?.owns(i);
    };
    for (const id of seatIds) if (id) gear.sync(id, mannerFor(id));
    const due = gear.due(wearsFreely);
    for (let tries = 0; tries < seatIds.length; tries++) {
      const i = !tries && due ? seatIds.indexOf(due) : habitSeat++ % seatIds.length;
      const id = seatIds[i];
      if (!available(id)) continue;
      const style = mannerFor(id);
      let target: T.Vector3 | undefined;
      if (style === "social") {
        const peer = cast.find((actor, j) => j !== i && seatIds[j] && actor.root.visible &&
          actor.root.position.distanceTo(cast[i].root.position) < 4.5);
        if (peer) target = peer.root.position.clone().add(new T.Vector3(0, 0.7, 0));
      }
      const personality = style !== "social" || !!target;
      const gearSlot = wearsFreely(id)
        ? gear.choose(id, fittedAppearances[i], style, personality)
        : null;
      if (gearSlot) {
        reactions.set(id, { kind: "habit", gearSlot, expires: elapsed + 0.5 });
        break;
      }
      if (!personality) continue;
      if (style === "tidy" || style === "thoughtful")
        target = room.workstations[i].group.localToWorld(new T.Vector3(0.64, 1.29, -0.28));
      reactions.set(id, { kind: "habit", target, expires: elapsed + 0.5 });
      break;
    }
  }
  let lastMassage = -1;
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
    if (actor && "setAppearance" in actor && endings.has(id)) resetLeisureActor(actor);
    if (filed.has(id) && files[i]) files[i].open(1, false);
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
  let pendingArrival = false;
  const glides = new WeakMap<ReturnType<typeof createEmployee>, {
    phase: number; energy: number; heading: number;
  }>();
  const tucked = new WeakMap<ReturnType<typeof createEmployee>, number>();
  const leftPalm = new T.Vector3(), rightPalm = new T.Vector3();
  function passagePose(sim: OfficeTraffic, i: number, dt: number) {
    const actor = cast[i];
    if (!("setAppearance" in actor)) return;
    const m = sim.members[i];
    const previous = tucked.get(actor) ?? 0;
    const glide = glides.get(actor);
    if (glide && (reduced.matches || m.phase === "using")) {
      actor.setLeisurePose(0, 0, 0, 0);
      actor.swaySprout(0);
      actor.reach(null, null);
      glides.delete(actor);
    }
    if (m.phase === "using" && !m.occupied?.id.startsWith("approval-") && !m.yielding) {
      if (previous) {
        actor.reach(null, null);
        actor.swaySprout(0);
        tucked.delete(actor);
      }
      return;
    }
    const atDoor = Object.values(sim.doors).some(({ center }) =>
      Math.abs(m.position.x - center.x) < 2.05 && Math.abs(m.position.z - center.z) < 1.38);
    let amount = atDoor ? 1 : 0;
    let front = 0, greet = 0;
    for (const other of sim.members) {
      if (!other.active || m === other) continue;
      const gap = m.position.distanceTo(other.position) - m.radius - other.radius;
      const close = 1 - T.MathUtils.smoothstep(gap, 0.32, 0.91);
      if (!atDoor && !reduced.matches && other.phase !== "using" && !other.held && gap < 1.65) {
        const ahead = Math.cos(Math.atan2(other.position.x - m.position.x, other.position.z - m.position.z) - m.heading);
        greet = Math.max(greet, (1 - T.MathUtils.smoothstep(gap, 0.32, 1.65)) *
          T.MathUtils.smoothstep(ahead, -0.6, 0.38));
      }
      amount = Math.max(amount, close);
      if (close && !atDoor) {
        const offset = Math.atan2(other.position.x - m.position.x, other.position.z - m.position.z) - m.heading;
        front = Math.max(front, close * T.MathUtils.smoothstep(Math.cos(offset), 0.4, 0.82));
      }
    }
    const blend = T.MathUtils.clamp(amount, previous - dt * 6, previous + dt * 10);
    let swing = 0;
    if (m.phase !== "using" && !reduced.matches) {
      const motion = glide ?? { phase: 0, energy: 0, heading: m.heading };
      glides.set(actor, motion);
      const speed = m.yielding ? 0 : m.speed;
      const stride = 1.05 + m.radius * 0.52;
      motion.phase += speed * dt * Math.PI / stride;
      motion.energy = T.MathUtils.damp(motion.energy, speed / 2.65, 17, dt);
      const turn = Math.sin(m.heading - motion.heading);
      motion.heading += turn * (1 - Math.exp(-12 * dt));
      const strength = motion.energy * (1 - 0.72 * blend) *
        (1 - T.MathUtils.smoothstep(m.position.y, 0.04, 0.48));
      const rock = Math.sin(motion.phase) * strength;
      const style = mannerFor(seatIds[i]);
      greet *= style === "social" ? 1 : style === "off" ? 0 : 0.58;
      const lift = (style === "bouncy" ? 0.093 : style === "sleepy" ? 0.044 : 0.068) * strength * Math.sin(motion.phase) ** 2;
      actor.setLeisurePose(0.061 * strength + 0.08 * greet, rock * 0.064 - 0.11 * turn * strength, lift, 0);
      actor.swaySprout(0.21 * strength * Math.sin(motion.phase - 0.76) + 0.12 * turn * strength);
      swing = rock * (1 - blend);
    } else if (blend === 0 && !previous) return;
    tucked.set(actor, blend);
    const x = T.MathUtils.lerp(REST_PALM.x, 0.22 + 0.21 * front, blend);
    const z = T.MathUtils.lerp(REST_PALM.z, 0.555 - 0.29 * front, blend);
    const y = T.MathUtils.lerp(REST_PALM.y, 0.24, blend);
    actor.reach(
      actor.bodyPoint(leftPalm.set(-x, y + 0.32 * greet + 0.043 * swing, z + 0.105 * swing)),
      actor.bodyPoint(rightPalm.set(x, y - 0.043 * swing, z - 0.105 * swing)),
    );
  }
  let visitor: { id: string; kind: DoorKind; since: number; actor: ReturnType<typeof createEmployee>; look: Appearance } | undefined;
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
    if (kind === "greenhouse") focusGreenhouse(true);
    else focusEntrance();
    arrivalCamera = id;
  }
  function followArrival(dt: number) {
    if (pullBack) {
      const u = T.MathUtils.smoothstep(elapsed - pullBack.start, 0.26, 1.65);
      camera.position.lerpVectors(pullBack.eye, pullBack.endEye, u);
      controls.target.lerpVectors(pullBack.target, pullBack.endTarget, u);
      camera.lookAt(controls.target);
      if (u >= 1) pullBack = null;
      return;
    }
    const id = arrivalCamera;
    if (!id) return;
    const guest = visitor?.id === id ? visitor : undefined;
    const root = guest?.actor.root ?? cast[seatIds.indexOf(id)]?.root;
    if (!root || !employees.has(id)) {
      if (roomState?.rosterPending) return;
      return home();
    }
    if (canvas.dataset.officeArrivalKind === "entrance") {
      const center = room.doors.entrance.group.position;
      const inside = T.MathUtils.smoothstep(root.position.x - center.x, -1.2, 2.35);
      const target = center.clone().setY(1.08).lerp(
        root.position.clone().add(new T.Vector3(0, 0.56, 0)), inside,
      );
      const offset = entranceOffset().lerp(new T.Vector3(3.6, 8.35, 3.65), inside);
      const blend = 1 - Math.exp(-dt * 10);
      controls.target.lerp(target, blend);
      camera.position.lerp(target.addScaledVector(offset, Math.max(1, 0.86 / camera.aspect)), blend);
      camera.lookAt(controls.target);
      return;
    }
    const since = guest?.since ?? growing.get(id);
    const age = since === undefined ? growthSeconds : elapsed - since;
    const ease = (start: number, end: number) => T.MathUtils.smoothstep(age, start, end);
    const pan = ease(1.92, 3.72), pull = ease(0.5, 2.48);
    const target = pot.clone().add(new T.Vector3(
      1.39 * pan, 0.22 + 0.25 * pull - 0.47 * pan
        + 0.52 * Math.sin(Math.PI * T.MathUtils.clamp((age - 2.64) / 0.99, 0, 1)), 0.17 * pan,
    ));
    const eye = pot.clone().add(new T.Vector3(
      1.38 + 0.27 * pull, 0.74 + 0.51 * pull - 0.42 * pan, 0.82 + 0.79 * pull + 0.3 * pan,
    ));
    const wide = age >= 3.67 ? 1 : 0;
    const follow = root.position.clone();
    follow.y += Math.max(0.81, root.scale.y * 0.65);
    target.lerp(follow, wide);
    const direction = new T.Vector3(4.6, 1.68, -0.82);
    if (root.position.x > -14.1) {
      direction.lerp(new T.Vector3(3.6, 8.35, 3.65), T.MathUtils.smoothstep(root.position.x, -14.1, -10.6));
    }
    const aspectScale = Math.max(1, 0.82 / camera.aspect);
    if (wide) {
      eye.copy(follow).addScaledVector(direction, aspectScale * (0.76 + 0.24 * ease(3.67, 4.9)));
    }
    const blend = age < growthSeconds ? 1 : 1 - Math.exp(-dt * 8);
    controls.target.lerp(target, blend);
    camera.position.lerp(eye, blend);
    const fov = wide ? 36 : (35 + 14 * pull + 9 * pan) * Math.min(1.48, aspectScale);
    if (camera.fov !== fov) {
      camera.fov = fov;
      camera.updateProjectionMatrix();
    }
    camera.lookAt(controls.target);
  }
  function completeArrival(id: string, phase: "seated" | "inside") {
    if (phase === "seated" && seatIds.includes(id)) notice(seatIds.indexOf(id), "welcome");
    seenArrivals.add(id);
    if (canvas.dataset.officeArrivalId === id) canvas.dataset.officeArrivalPhase = phase;
    if (arrivalCamera === id) {
      saved = null;
      const eye = camera.position.clone(), target = controls.target.clone();
      home();
      if (!reduced.matches && phase === "seated") {
        pullBack = { start: elapsed, eye, target,
          endEye: camera.position.clone(), endTarget: controls.target.clone() };
      }
    }
    onArrival?.(id);
  }
  function publishMeeting() {
    if (!seats) return;
    const handoff = collaboration?.handoffState();
    const handoffPhase = handoff?.phase ?? "idle";
    if (canvas.dataset.officeHandoffPhase !== handoffPhase)
      canvas.dataset.officeHandoffPhase = handoffPhase;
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
      if (arrival && (visitor || [...arriving.values()].includes(arrival.kind))) {
        pendingArrival = true;
        continue;
      }
      changed = true;
      stopEnding(seatIds[i]);
      stopReaction(seatIds[i]);
      gear.clear(seatIds[i]);
      filed.delete(seatIds[i]);
      files[i].file.visible = false;
      growing.delete(seatIds[i]);
      arriving.delete(seatIds[i]);
      commute.reset(i);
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
      if (!arrival && roomState.afterHours && sceneWork(person.work) !== "busy") {
        commute.startAway(i, sim);
        actor.root.visible = false;
      }
      actor.setHolidayHat(i % 2 === 0 ? skin : "default");
      actor.root.position.copy(sim.members[i].position);
      actor.root.scale.set(
        dimensions.widthScale,
        dimensions.heightScale,
        dimensions.widthScale,
      );
      actor.root.rotation.y = sim.members[i].heading;
      if (arrival?.kind === "greenhouse") emerge(actor, dimensions, pot, sim.members[i].position, 0);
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
      const report = filed.get(person.id);
      if (report && (!readable(person.id, report) || departure?.slot === i)) {
        files[i].file.visible = false;
        filed.delete(person.id);
      }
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
          && !growing.has(person.id) && !commute.stage(i)
          && !(roomState.afterHours && person.work === "idle")
          ? sceneWork(person.work)
          : "unknown";
      if (water!.work[i] !== state) manager.updateWork(i, state, person.continueBreak);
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
            slot === departure?.slot || commute.stage(slot) ||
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
        roomState.reports,
      );
    }
    publishMeeting();
    const allowLeisure =
      roomState.synchronized && !reduced.matches && employees.size > 0 && !roomState.afterHours && roomState.autoLeisure !== false;
    if (allowLeisure !== autoEnabled) {
      if (autoEnabled && roomState.autoLeisure === false) manager.cancelAll();
      autoEnabled = allowLeisure;
      manager.setAutomatic(allowLeisure);
    }
    if (roomState.synchronized && !reduced.matches && !visitor) {
      const overflow = roomState.arrivals?.find(({ id }) =>
        employees.has(id) && !desired.includes(id) && !seenArrivals.has(id));
      if (overflow && !arriving.size) {
        const look = employees.get(overflow.id)!.appearance;
        const actor = createEmployee(kit, room.root, overflow.id, look);
        const { kind, id } = overflow;
        visitor = { id, kind, since: elapsed, actor, look };
        announceArrival(id, kind);
        const body = bodyDimensions(look.shape);
        const start = sim.floor.visits[kind].use;
        if (kind === "greenhouse") emerge(actor, body, pot, start, 0);
        else {
          actor.root.position.copy(start);
          actor.root.rotation.y = Math.PI / 2;
          actor.root.scale.set(body.widthScale, body.heightScale, body.widthScale);
        }
      }
    }
    drawLeisure();
    labels?.updateEmployees(
      seatIds.flatMap((id, i) =>
        id ? [{ id, name: employees.get(id)!.name, root: cast[i].root }] : [],
      ),
    );
    if (changed) publishSeats();
    moving = true;
  }
  function publishSeats() {
    publishedSeats = seatIds.map((id, slot) => commute.stage(slot) === "away" ? null : id || null);
    for (const listener of seatListeners) listener();
  }
  function updateShift(sim: OfficeTraffic, dt: number) {
    if (!roomState?.synchronized || (!roomState.afterHours && !commute.active)) return;
    const closed = roomState.afterHours;
    const changed = commute.tick(sim, dt, (i) => {
      const id = seatIds[i];
      const status = employees.get(id)?.work;
      if (!id || status === "unknown" || !status || growing.has(id) || arriving.has(id) ||
        departure?.slot === i || editingSlots.has(i) || endings.has(id) || collaboration?.owns(i))
        return "hold";
      return closed && status === "idle" ? "off" : "on";
    }, i => ({ id: seatIds[i], radius: bodyDimensions(fittedShapes[i]).radius }),
    reduced.matches, !!visitor || arriving.size > 0 || pendingArrival);
    if (!changed) return;
    for (const [i, id] of seatIds.entries()) {
      if (!id) continue;
      cast[i].root.visible = commute.stage(i) !== "away";
      if (!cast[i].root.visible) {
        stopReaction(id);
        files[i].file.visible = false;
      }
    }
    syncSeats();
    publishSeats();
  }
  function motionChanged() {
    controls.enableDamping = !reduced.matches;
    if (!roomState) return;
    if (reduced.matches) {
      if (pullBack) home();
      director?.cancelAll();
      drawLeisure();
      for (const id of reactions.keys()) stopReaction(id);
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
        const employee = cast[slot];
        if ("setAppearance" in employee && growing.has(id)) {
          emerge(employee, body, pot, simulation().members[slot].position, growthSeconds);
        }
        const actor = employee.root;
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
    const showApproval = roomState && next.localApproval !== roomState.localApproval &&
      next.localApproval && next.approvedIds?.includes(next.localApproval);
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
    reception?.update(
      next.synchronized ? next.reception ?? null : null,
      next.employees.map(({ id, name, appearance }) => ({ id, name, tint: appearance.tint })),
      next.replacingRoster === true && !reduced.matches,
    );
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
    const stampTime = next.synchronized && next.localApproval
      ? collaboration?.stampTime(next.localApproval) ?? -Infinity : -Infinity;
    if (pressSince !== stampTime) pressSince = -Infinity;
    if (showApproval && !arrivalCamera && !pullBack && !reduced.matches) pressSince = stampTime;
  }
  let nextFitCheck = 0;
  let renderTiming: RenderTiming | undefined;
  const tick = (ms: number) => {
    const frameStart = renderTiming?.recording ? performance.now() : 0;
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
      if (pendingArrival && !visitor && !arriving.size) {
        pendingArrival = false;
        syncSeats();
      }
      const birth = visitor?.kind === "greenhouse" ? visitor.since : growing.values().next().value;
      if (visitor?.kind === "entrance") traffic.doors.entrance.requestOpen();
      const age = birth === undefined ? -1 : elapsed - birth;
      room.glasshouse.grow(age);
      if (age > 3.1 && age < 7.6) traffic.doors.greenhouse.requestOpen();
      updateShift(traffic, dt);
      traffic.tick(dt);
      const people = traffic.members;
      traffic.floor.meeting.forEach((place, i) => {
        let distance = 2;
        for (const person of people) {
          if (person.active && (person.occupied === place || person.journey === place))
            distance = Math.min(distance, person.position.distanceTo(place.use));
        }
        room.meeting.tuckSeat(i, reduced.matches ? 0 : distance);
      });
      if (visitor) {
        const age = elapsed - visitor.since;
        const body = bodyDimensions(visitor.look.shape);
        const { kind } = visitor;
        const { use, approach } = traffic.floor.visits[kind];
        const duration = kind === "greenhouse" ? growthSeconds : 0;
        const actor = visitor.actor.root;
        if (age < duration) {
          const scale = emerge(visitor.actor, body, pot, use, age);
          canvas.dataset.officeArrivalScale = scale.toFixed(2);
        } else {
          const walk = age - duration;
          if (canvas.dataset.officeArrivalPhase === "growing") emerge(visitor.actor, body, pot, use, growthSeconds);
          const door = traffic.doors[kind];
          const stride = T.MathUtils.clamp((walk - 0.66) / 1.25, 0, 1);
          actor.position.lerpVectors(use, approach, stride);
          actor.position.y = use.y * T.MathUtils.smoothstep(1 - stride, 0.12, 0.59);
          visitor.actor.reach(visitor.actor.bodyPoint(new T.Vector3(-0.22, 0.24, 0.555)),
            visitor.actor.bodyPoint(new T.Vector3(0.22, 0.24, 0.555)));
          actor.rotation.y = Math.atan2(approach.x - use.x, approach.z - use.z);
          if (walk > 1.87) {
            const greet = Math.sin(Math.PI * T.MathUtils.smoothstep(walk, 1.87, 3.2));
            visitor.actor.setExpression("happy");
            visitor.actor.swaySprout(0.16 * greet);
            visitor.actor.reach(null, visitor.actor.bodyPoint(new T.Vector3(0.6, 0.24 + 0.44 * greet, 0.21)));
            actor.rotation.y -= 0.48 * greet;
          }
          canvas.dataset.officeArrivalPhase = "walking";
          if (door.openness > 0.8) canvas.dataset.officeArrivalDoor = "open";
          if (walk > 3.35) {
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
          (!current.active || (current.phase === "using" &&
            current.occupied === traffic.floor.visits.greenhouse)) &&
          seats.finishDeparture(departure)
        )
          syncSeats();
      }
      director?.tick(dt, daypart);
      if (roomState?.synchronized && !reduced.matches && director) {
        idleHabit();
        for (const r of director.views()) {
          if (r.phase !== "using") continue;
          if (r.key === "massage" && r.seconds >= 2.4 && lastMassage !== r.id) {
            lastMassage = r.id;
            notice(r.actors[0], "startled");
          }
          if ((r.key === "nap" || r.key === "massage") && r.progress > 0.97) {
            const id = seatIds[r.actors[0]];
            if (!reactions.has(id)) reactions.set(id, { kind: "wake", expires: elapsed + 19 });
          }
        }
      }
      traffic.members.forEach((m, i) => {
        cast[i].root.position.copy(m.position);
        cast[i].root.rotation.y = m.heading;
        if (traffic && m.active && !growing.has(seatIds[i])) passagePose(traffic, i, dt);
        const since = growing.get(seatIds[i]);
        if (since !== undefined) {
          const progress = Math.min((elapsed - since) / growthSeconds, 1);
          const shape = bodyDimensions(fittedShapes[i]);
          const employee = cast[i];
          if (!("setAppearance" in employee)) return;
          const scale = emerge(employee, shape, pot, m.position, progress * growthSeconds);
          if (canvas.dataset.officeArrivalId === seatIds[i]) canvas.dataset.officeArrivalScale = scale.toFixed(2);
          if (progress >= 1) {
            growing.delete(seatIds[i]);
            m.heading = employee.root.rotation.y;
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
          if (arriving.size === 0) pendingArrival = true;
        }
      });
    }
    const birthId = growing.keys().next().value;
    const shadowRoot = visitor?.kind === "greenhouse" ? visitor.actor.root
      : birthId ? cast[seatIds.indexOf(birthId)]?.root : undefined;
    room.landingShadow.visible = !!shadowRoot &&
      shadowRoot.position.x > pot.x + 0.39 && shadowRoot.position.x < -14.4;
    if (shadowRoot && room.landingShadow.visible) {
      room.landingShadow.position.set(shadowRoot.position.x, 0.164, shadowRoot.position.z);
      room.landingShadow.scale.setScalar(1.46 * shadowRoot.scale.x);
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
      c.update(reduced.matches ? 0.5 : elapsed + i * 0.71),
    );
    if (roomState && traffic) {
      for (const [i, actor] of cast.entries()) {
        if (!("setAppearance" in actor)) continue;
        const work = employees.get(seatIds[i])?.work ?? "unknown";
        const m = traffic.members[i];
        const arrival = reception?.arrivalFor(i, elapsed) ?? null;
        const id = seatIds[i];
        const cue = reactions.get(id);
        if (cue) {
          const available = m.phase === "using" && m.occupied === traffic.floor.desks[i] &&
            !collaboration?.owns(i) && !editingSlots.has(i) && arrival === null &&
            !director?.views().some(r => r.actors.includes(i));
          const current = employees.get(id)?.assignments;
          const changed = cue.key ? current?.length && !current.some(a => a.id === cue.key) : work !== "idle";
          const duration = cue.gearDuration ?? (cue.kind === "answered" ? 0.92 : 1.48);
          if (reduced.matches || !roomState.synchronized || changed || endings.has(id) ||
              (cue.gearSlot && (!autoEnabled || mannerFor(id) === "off")) ||
              (cue.start === undefined ? elapsed > cue.expires : !available || elapsed >= cue.start + duration)) {
            stopReaction(id);
          } else if (available) {
            cue.start ??= elapsed;
            if (workingPose.delete(i)) clearRoomWorkPose(actor);
            if (cue.gearSlot) {
              if (!cue.gearDuration) {
                const kind = actor.gearHabit(cue.gearSlot);
                if (kind) cue.gearDuration = HABIT_DURATION[kind];
                else stopReaction(id);
              }
              continue;
            }
            const phase = (elapsed - cue.start) / duration;
            if (cue.kind === "habit" && filed.has(id) && mannerFor(id) === "tidy")
              files[i].file.rotation.y = -0.08 + 0.09 * Math.sin(phase * Math.PI) ** 2;
            deskReaction(actor, id, cue.kind, phase, cue.target);
            continue;
          }
        }
        if (
          !collaboration?.owns(i) &&
          (sceneWork(work) === "busy" || (work === "idle" && arrival !== null && !endings.has(seatIds[i]))) &&
          m.phase === "using" &&
          m.occupied === traffic.floor.desks[i]
        ) {
          applyRoomWorkPose(
            actor,
            work,
            reduced.matches || !roomState.synchronized ? 0.5 : elapsed,
            room.workstations[i],
            arrival,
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
        const slot = seatIds.indexOf(id);
        const m = traffic.members[slot];
        if (m.phase !== "using" || m.occupied !== traffic.floor.desks[slot]) continue;
        const phase = 1 - (ending.until - elapsed) / endingDuration;
        const report = files[slot];
        if (report.file.visible) report.open(phase, mannerFor(id) === "tidy");
        deskReaction(actor, id, ending.status, phase,
          report.file.visible ? report.file.getWorldPosition(rightPalm) : undefined);
      }
    }
    drawLeisure();
    soloArt?.settle(dt, reduced.matches);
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
    followArrival(dt);
    if (watching) followBreak(dt);
    else if (roomState?.followWork || workOrigin) followWork(dt);
    const age = (ms - pressSince) / 1000;
    if (reduced.matches || arrivalCamera || age > 2.75) pressSince = -Infinity;
    showingPress = Number.isFinite(pressSince);
    if (showingPress) {
      const reveal = T.MathUtils.smoothstep(age, 1.05, 1.85);
      pressCamera.aspect = camera.aspect;
      pressCamera.fov = 32 - 6 * reveal;
      pressCamera.updateProjectionMatrix();
      const scale = Math.max(1, 1.12 / camera.aspect);
      pressCamera.position.copy(pressTarget).addScaledVector(pressOffset, scale);
      pressCamera.position.y += 0.46 * reveal * scale;
      pressCamera.position.z -= 0.43 * reveal * scale;
      pressCamera.lookAt(pressTarget.x + 0.16 * reveal, pressTarget.y - 0.21 * reveal, pressTarget.z);
    }
    const shot = showingPress ? pressCamera : camera;
    room.entryView.visible = shot.position.x > room.entryView.position.x &&
      Math.abs(shot.position.z) < 0.43 * (shot.position.x - room.entryView.position.x) &&
      shot.position.y < 5.2;
    room.walls.forEach((wall, index) => {
      const normal = wallNormals[index];
      wall.visible = normal.dot(shot.position) >= normal.dot(wall.position);
    });
    const timer = renderTiming?.recording ? renderTiming.timer : undefined;
    const query = timer?.gl.createQuery();
    if (timer && query) timer.gl.beginQuery(timer.ext.TIME_ELAPSED_EXT, query);
    renderer.render(scene, shot);
    if (timer && query) {
      timer.gl.endQuery(timer.ext.TIME_ELAPSED_EXT);
      renderTiming?.pending.push(query);
    }
    if (renderTiming?.recording) renderTiming.cpu.push(performance.now() - frameStart);
    collectGpuTimes(renderTiming);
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
      const transfer = collaboration?.handoffState();
      const meeting = collaboration?.meetingState().active;
      for (const [slot, member] of traffic.members.entries()) {
        const person = employees.get(seatIds[slot]);
        const work = person?.work;
        let action = member.phase !== "using" ? "moving" : hobbies.get(slot) ??
          (work === "running" ? "thinking" : work === "queued" ? "queued" :
            work === "waiting" && !person?.question ? (person?.waitingForPeer ? "peer" : "waiting") : undefined);
        if (director?.pending(slot)) action = "breakPending";
        if (endings.get(seatIds[slot])?.status === "completed") action = "done";
        if (meeting && (slot === meeting.senderSlot || slot === meeting.recipientSlot)) {
          const asking = meeting.phase === "asking";
          const speaker = asking ? meeting.senderSlot : meeting.recipientSlot;
          action = meeting.phase === "walking" ? "meetingWalk" :
            slot !== speaker ? "listening" : asking ? "question" : "explaining";
        }
        if (transfer && (slot === transfer.fromSlot || slot === transfer.toSlot)) {
          const giver = slot === transfer.fromSlot;
          const filing = transfer.phase === "return" || transfer.phase === "file";
          action = transfer.phase === "approach" ? "handoffWalk" :
            filing ? (giver ? "returning" : "filing") : giver ? "handoff" : "receiving";
        }
        cast[slot].root.userData.officeActivity = commute.stage(slot) ?? action;
      }
    }
    labels?.draw(shot, roomState);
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
    stopFollowing();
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
  function entranceOffset() { return new T.Vector3(7.12, 1.75, 0.7); }
  function focusEntrance() {
    focus(room.doors.entrance.group.position.clone().setY(1.08), entranceOffset());
  }
  function focusGreenhouse(arrival = false) {
    const direction = arrival
      ? new T.Vector3(5.85, 1.05, -1.18)
      : new T.Vector3(3.26, 4.05, 9.8).multiplyScalar(camera.aspect < 1.15 ? 1.16 : 1);
    focus(arrival ? pot.clone().add(new T.Vector3(0.42, 0.58, 0)) : room.glasshouse.point("closeup"), direction);
  }
  function focusDispenser(side: boolean, place = focus) {
    const offset = side
      ? new T.Vector3(-4.86, 1.82, -1.25)
      : new T.Vector3(1.8, 1.65, 4.5);
    offset.applyQuaternion(room.water.group.quaternion);
    place(room.water.group.localToWorld(new T.Vector3(0, 0.87, 1.05)), offset);
  }
  function followBreak(dt: number) {
    const watch = watching;
    if (!watch) return;
    const i = seatIds.indexOf(watch.id);
    const run = i === -1 ? undefined : director?.views().find(r => r.actors.includes(i));
    const pending = !run && i >= 0 && director?.pending(i);
    const continuing = run && employees.get(watch.id)?.continueBreak;
    if ((!roomState?.synchronized && !continuing) || reduced.matches || (!run && !pending)) {
      stopFollowing();
      overview = watch.overview;
      if (reduced.matches || !roomState?.synchronized) {
        camera.position.copy(watch.eye);
        controls.target.copy(watch.target);
        controls.update();
      } else {
        pullBack = { start: elapsed, eye: camera.position.clone(), target: controls.target.clone(),
          endEye: watch.eye, endTarget: watch.target };
      }
      return;
    }
    const activity = run ? [run.key, run.phase, run.step].join("/") : pending + "/pending";
    if (canvas.dataset.officeFollowing !== activity) canvas.dataset.officeFollowing = activity;
    const actor = cast[i].root;
    const place = (point: T.Vector3, offset = new T.Vector3(2, 6, 5)) => {
      const blend = 1 - Math.exp(-dt * 6.2);
      controls.target.lerp(point, blend);
      camera.position.lerp(point.clone().addScaledVector(offset, Math.max(1, 0.92 / camera.aspect)), blend);
      camera.lookAt(controls.target);
    };
    if (run && focusActivity(i, place)) return;
    place(actor.position.clone().add(new T.Vector3(0, 0.86, 0)), new T.Vector3(2.9, 7.4, 5.4));
  }

  let deskShot: (ReturnType<typeof employeeFocus> & { run: number; aspect: number }) | undefined;
  function focusActivity(index: number, place = focus) {
    const run = director
      ?.views()
      .find((r) => r.phase === "using" && r.actors.includes(index));
    if (!run) return false;
    const actor = cast[index].root.position;
    if (run.key === "water") {
      const offset = run.step === "filling"
        ? new T.Vector3(-4.31, 2.53, -1.1)
        : new T.Vector3(-2.9, 1.28, 5.42);
      place(room.water.group.localToWorld(new T.Vector3(0, 0.8, 1.04)),
        offset.applyQuaternion(room.water.group.quaternion));
    } else if (run.key === "stretch" || run.key === "nap") {
      const employee = cast[index];
      if (!("handPoint" in employee)) return false;
      if (deskShot?.run !== run.id || deskShot.aspect !== camera.aspect) {
        deskShot = { ...employeeFocus(employee, room.root, camera.aspect, run.key === "nap"),
          run: run.id, aspect: camera.aspect };
      }
      place(deskShot.target, deskShot.direction);
    } else if (run.key === "pingpong") {
      const target = room.pingPong.group.localToWorld(new T.Vector3(0, 1.1, 0));
      const direction = new T.Vector3(-0.12, 0.76, -1).normalize();
      const distance = Math.max(
        4.8,
        3.56 /
          (Math.tan(T.MathUtils.degToRad(camera.fov / 2)) *
            Math.max(1, camera.aspect)),
      );
      place(target, direction.multiplyScalar(distance));
    } else if (run.key === "sofaChat" || run.key === "pantryChat" || run.key === "visit") {
      const target = cast[run.actors[0]].root.position.clone().lerp(cast[run.actors[1]].root.position, 0.5);
      target.y += 0.78;
      place(target, run.key === "sofaChat" ? new T.Vector3(0.18, 1.7, 5.85)
        : run.key === "pantryChat" ? new T.Vector3(4.05, 1.92, 1.84)
        : new T.Vector3(1.2, 3.22, 4.8));
    } else if (run.key === "window") {
      const pair = run.actors.length === 2;
      const target = pair ? cast[run.actors[0]].root.position.clone().lerp(cast[run.actors[1]].root.position, 0.5)
        : actor.clone().lerp(room.westWindow.point("pane"), 0.38);
      target.y = pair ? 0.94 : 1.02;
      place(target, pair ? new T.Vector3(4.52, 1.77, -0.12) : new T.Vector3(3.7, 1.58, 4.19));
    } else if (run.key === "fishtank" || run.key === "jukebox") {
      const target = actor.clone().add(new T.Vector3(0.61, 0.94, 0));
      place(target, run.key === "fishtank" ? new T.Vector3(0.7, 2.05, -5.56)
        : new T.Vector3(-2.65, 1.96, 4.39));
    } else if (run.key === "massage") {
      place(actor.clone().add(new T.Vector3(0, 0.74, 0)), new T.Vector3(1.15, 1.25, 4.04));
    } else if (run.key === "arcade") {
      const cabinet = room.arcade.group;
      place(
        cabinet.localToWorld(new T.Vector3(0, 1.18, 0.85)),
        new T.Vector3(0.85, 2.9, 5.6).applyQuaternion(cabinet.quaternion),
      );
    } else if (run.key === "read" && run.step === "collecting") {
      const target = actor.clone().lerp(room.bookcase.point("book"), 0.47);
      place(target.setY(1.01), new T.Vector3(4.4, 1.6, 0.5).applyQuaternion(room.bookcase.group.quaternion));
    } else if (
      (run.key === "read" || run.key === "magazine") &&
      run.step === "reading"
    ) {
      place(
        actor.clone().add(new T.Vector3(0, 0.48, 0.28)),
        new T.Vector3(2.6, 3.1, 3.95),
      );
    } else if (run.key === "coffee" && run.step === "brewing") {
      const target = actor.clone().lerp(room.coffee.point("cup"), 0.47);
      target.y = 0.98;
      place(target, new T.Vector3(-3.78, 2.22, -0.56));
    } else if (run.key === "coffee" && run.step === "sipping") {
      place(
        actor.clone().add(new T.Vector3(0, 0.77, 0)),
        new T.Vector3(3.5, 2.2, 4.12),
      );
    } else if (run.key === "plant") {
      if (run.step === "filling") focusDispenser(true, place);
      else {
        const soil = room.loungePlant.point("soil");
        const forward = soil.clone().sub(actor).setY(0).normalize();
        const offset = new T.Vector3(forward.z, 0, -forward.x)
          .multiplyScalar(4.6)
          .addScaledVector(forward, 0.72)
          .setY(2.35);
        place(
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
    requestFailed() {
      if (roomState?.synchronized && !reduced.matches) room.reception.react("failed");
    },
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
    respond(id: string, key: string, kind: "approved" | "answered" | "rejected") {
      if (reduced.matches || !roomState?.synchronized ||
          !employees.get(id)?.assignments?.some(a => a.id === key && a.canDecide)) return;
      stopReaction(id);
      reactions.set(id, { key, kind, expires: elapsed + 12 });
    },
    finish(
      assignmentId: string,
      id: string,
      status: "completed" | "failed" | "canceled" | "rejected",
    ) {
      const i = seatIds.indexOf(id);
      if (i < 0 || !roomState?.synchronized || employees.get(id)?.work !== "idle" ||
          endings.get(id)?.key === assignmentId) return;
      stopReaction(id);
      if (status === "completed" && readable(id, assignmentId)) {
        filed.set(id, assignmentId);
        files[i].file.visible = true;
        files[i].open(1, false);
      }
      if (reduced.matches || collaboration?.owns(i)) return;
      leisureDirector().updateWork(i, "unknown");
      drawLeisure();
      endings.set(id, { key: assignmentId, status, until: elapsed + endingDuration });
    },
    getCameraPose(): RoomCameraPose {
      return {
        position: (workOrigin?.eye ?? pullBack?.endEye ?? camera.position).toArray(),
        target: (workOrigin?.target ?? pullBack?.endTarget ?? controls.target).toArray(),
        overview,
      };
    },
    frameAbovePanel(width: number, height: number, offset: number) {
      if (offset > 0 && width > 0 && height > 0) {
        camera.setViewOffset(width, height, 0, offset, width, height);
      } else if (camera.view?.enabled) {
        camera.clearViewOffset();
      }
    },
    setCameraPose(pose: RoomCameraPose) {
      if (![...pose.position, ...pose.target].every(Number.isFinite)) return;
      overview = pose.overview ?? false;
      stopFollowing();
      camera.position.fromArray(pose.position);
      controls.target.fromArray(pose.target);
      controls.update();
    },
    setEmployeeAppearance(slotId: string, appearance: Appearance) {
      changeAppearance(seatIds.indexOf(slotId), appearance);
    },
    playEmployeeHabit(slotId: string, slot: GearSlot) {
      const actor = cast[seatIds.indexOf(slotId)];
      if (!actor || !("gearHabit" in actor) || reduced.matches) return null;
      return actor.gearHabit(slot);
    },
    setEmployeeYoung(slotId: string, on: boolean) {
      const actor = cast[seatIds.indexOf(slotId)];
      if (!actor || !("setYoung" in actor)) throw new Error("Missing studio employee");
      actor.setYoung(on);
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
    suggestBreak(id: string, action: LeisureKey | "return", partner?: string) {
      const slot = seatIds.indexOf(id);
      if (slot < 0 || !roomState?.synchronized || roomState.afterHours || reduced.matches ||
        arriving.has(id) || growing.has(id) || employees.get(id)?.work !== "idle") return false;
      const manager = leisureDirector();
      if (action === "return") manager.cancel(slot);
      else if (!manager.suggest(action, slot, partner ? seatIds.indexOf(partner) : undefined)) return false;
      moving = true;
      drawLeisure();
      return true;
    },
    followBreak(id: string) {
      if (reduced.matches || !roomState?.synchronized || !seatIds.includes(id) || arrivalCamera) return;
      stopFollowing();
      watching = { id, eye: camera.position.clone(), target: controls.target.clone(), overview };
      overview = false;
    },
    leisureState,
    setLeisureAutomatic(enabled: boolean) {
      leisureDirector().setAutomatic(enabled);
      moving = true;
    },
    setEmployeeEditing(id: string, editing: boolean) {
      const index = seatIds.indexOf(id);
      if (index < 0) return;
      if (editing) editingSlots.add(index);
      else {
        editingSlots.delete(index);
        gear.sync(id, mannerFor(id));
      }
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
    startRenderTiming() {
      const gl = renderer.getContext();
      const ext = gl instanceof WebGL2RenderingContext
        ? (gl.getExtension("EXT_disjoint_timer_query_webgl2") as TimerQueryExtension | null)
        : null;
      renderTiming = {
        recording: true, cpu: [], gpu: [], gpuDropped: 0, pending: [],
        timer: ext ? { gl: gl as WebGL2RenderingContext, ext } : undefined,
      };
    },
    stopRenderTiming() {
      if (renderTiming) renderTiming.recording = false;
    },
    renderTimes() {
      collectGpuTimes(renderTiming);
      return {
        cpu: [...(renderTiming?.cpu ?? [])],
        gpu: [...(renderTiming?.gpu ?? [])],
        gpuSupported: Boolean(renderTiming?.timer),
        gpuDropped: renderTiming?.gpuDropped ?? 0,
        gpuPending: renderTiming?.pending.length ?? 0,
      };
    },
    diagnostics() {
      return {
        contextsIntact: !renderer.getContext().isContextLost(),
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
      if (i >= 0 && focusActivity(i)) return;
      const actor = cast[i];
      if (actor && "handPoint" in actor) {
        if (employees.get(id)?.work === "running" && traffic?.members[i].phase === "using") {
          const target = actor.root.position.clone().add(new T.Vector3(0, 0.7, 0));
          focus(target, new T.Vector3(-0.24, actor.root.scale.y < 1.2 ? 4.2 : 3.85, 4).applyQuaternion(actor.root.quaternion));
          return;
        }
        const shot = employeeFocus(actor, room.root, camera.aspect);
        focus(shot.target, shot.direction);
      } else if (actor) focus(actor.root.position.clone().add(new T.Vector3(0, 0.7, 0)));
    },
    board() {
      focus(room.whiteboard.point("closeup").add(new T.Vector3(-0.56, 0, 1.35)),
        new T.Vector3(-7.9, 5.0, 6.2));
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
      center.z -= 0.42;
      const direction = new T.Vector3(-3.65, 8.9, -7.4).normalize();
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
    entrance() { focusEntrance(); },
    windowView() {
      focus(room.westWindow.point("pane").setY(2.02), new T.Vector3(5.63, 0.87, 0.58));
    },
    clock() {
      focus(room.clock.getWorldPosition(new T.Vector3()), new T.Vector3(1.28, 1.23, 3.94));
    },
    greenhouse() { focusGreenhouse(); },
    server() {
      focus(room.server.point("closeup"), new T.Vector3(1.9, 1.35, 5.4));
    },
    restore() {
      stopFollowing();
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
      stopFollowing();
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
      for (const query of renderTiming?.pending.splice(0) ?? []) renderTiming?.timer?.gl.deleteQuery(query);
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
      for (const texture of seasonalSkies.values()) texture.dispose();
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
