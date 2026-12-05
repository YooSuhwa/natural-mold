import * as T from "three";
import {
  defaultAppearance,
  type Appearance,
} from "@moldy/room-client/appearance";
import type { DoorKind } from "./automatic-door";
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
import { officeFloor } from "./office-floor";
import { OfficeTraffic } from "./traffic";
import { trafficOverlay } from "./traffic-overlay";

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
) {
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
  const samples = staff.map((id, index) => ({
    ...defaultAppearance(id),
    shape: studioShapes[index],
  }));
  const fittedShapes = [...studioShapes];
  const fittedAppearances = samples.map((appearance) => ({ ...appearance }));
  const pendingFits = new Map<number, Appearance>();
  const cast: Array<
    ReturnType<typeof createEmployee> | ReturnType<NonNullable<typeof portrait>>
  > = [];
  try {
    for (const [i, id] of staff.entries()) {
      const member =
        portrait && (!compare || i % 2 === 1)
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
      director = new LeisureDirector(sim, water);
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
      work: snapshot?.work ?? staff.map(() => "unknown" as WorkState),
      runs: snapshot?.runs ?? [],
      claims: snapshot?.claims ?? [],
      automatic: snapshot?.automatic ?? false,
      members: cast.map((member, i) => {
        const trafficMember = traffic?.members[i];
        const hand = member.root.getObjectByName("wardrobe-hand");
        return {
          id: staff[i],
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
    const i = staff.indexOf(id);
    const partner =
      partnerId === undefined ? undefined : staff.indexOf(partnerId);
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
        staff.map((id, i) => ({
          id,
          radius: bodyDimensions(fittedShapes[i]).radius,
        })),
      );
      overlay = trafficOverlay(traffic);
      scene.add(overlay.mesh);
    }
    return traffic;
  }
  function fitShape(index: number, shape: MoldyShape) {
    if (shape === fittedShapes[index]) return true;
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
    } else {
      // Color and accessories can change now. Only the unsafe silhouette waits.
      pendingFits.set(index, appearance);
      fittedAppearances[index] = { ...appearance, shape: fittedShapes[index] };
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
  let daypart: Daypart = "noon";
  const backgroundWash = new T.Color();
  const cloudLight = new T.Color(0xc6d8e5);
  function illuminate(period: Daypart) {
    const light = lighting[period];
    const wet = weather === "rain";
    room.setSky(period, weather);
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
    scene.background = light.background
      ? backgroundWash.set(light.background)
      : backdrop;
  }
  function setDaypart(period: Daypart) {
    daypart = period;
    room.setDaypart(period);
    illuminate(period);
  }
  function setWeather(next: Weather) {
    weather = next;
    illuminate(daypart);
  }
  setDaypart("noon");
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
  controls.enableDamping = true;
  controls.minDistance = 2.6;
  controls.maxDistance = 72;
  controls.minPolarAngle = 0.16;
  controls.maxPolarAngle = Math.PI * 0.474;
  const wallNormals = room.walls.map((w) =>
    new T.Vector3(0, 0, 1).applyQuaternion(w.quaternion),
  );
  let overview = true;
  function home() {
    overview = true;
    const direction = new T.Vector3(0.74, 0.9, 1).normalize();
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
    const hit = ray.intersectObjects(
      room.root.children.filter((x) => x.visible),
      true,
    )[0];
    let obj: T.Object3D | null = hit?.object ?? null;
    while (obj) {
      if (typeof obj.userData.employeeId === "string") {
        onSelect(obj.userData.employeeId);
        break;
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
  const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
  let nextFitCheck = 0;
  const tick = (ms: number) => {
    const dt = last ? Math.min(0.05, (ms - last) / 1000) : 0;
    last = ms;
    elapsed += dt;
    room.tickClock(ms);
    room.reception.tick(reduced.matches ? 0.5 : elapsed);
    if (!reduced.matches) room.tickRain(dt);
    if (moving && traffic) {
      traffic.tick(dt);
      room.doors.entrance.setOpen(traffic.doors.entrance.openness);
      room.doors.greenhouse.setOpen(traffic.doors.greenhouse.openness);
      director?.tick(dt, daypart);
      traffic.members.forEach((m, i) => {
        cast[i].root.position.copy(m.position);
        cast[i].root.rotation.y = m.heading;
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
          }
          pendingFits.delete(index);
        }
      }
    }
    overlay?.draw();
    cast.forEach((c, i) =>
      c.update(reduced.matches ? 0.5 : elapsed + i * 0.71, camera),
    );
    drawLeisure();
    controls.update();
    room.walls.forEach((wall, index) => {
      const normal = wallNormals[index];
      wall.visible = normal.dot(camera.position) >= normal.dot(wall.position);
    });
    renderer.render(scene, camera);
  };
  function visibility() {
    last = 0;
    renderer.setAnimationLoop(document.hidden ? null : tick);
  }
  visibility();
  document.addEventListener("visibilitychange", visibility);
  let saved: { position: T.Vector3; target: T.Vector3 } | null = null;
  function focus(point: T.Vector3, direction = new T.Vector3(0.9, 2, 5.6)) {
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
    const i = staff.indexOf(id);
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

  return {
    setEmployeeAppearance(slotId: string, appearance: Appearance) {
      changeAppearance(staff.indexOf(slotId), appearance);
    },
    resetEmployeeAppearance(slotId: string) {
      const index = staff.indexOf(slotId);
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
      const i = staff.indexOf(id);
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
      const i = staff.indexOf(id);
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
      const index = staff.indexOf(id);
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
      const index = staff.indexOf(id);
      if (index < 0) return;
      leisureDirector().setEditing(index, editing);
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
        work: water?.work.slice() ?? staff.map(() => "unknown"),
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
        staffCount: cast.length,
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
      const i = staff.indexOf(id);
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
    dispenser: focusDispenser,
    reception() {
      focus(room.reception.point("closeup"), new T.Vector3(4.35, 2.75, 6.7));
    },
    restore() {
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
      controls.dispose();
      director?.reset();
      drawLeisure();
      soloArt?.dispose();
      pairArt?.dispose();
      props?.dispose();
      cast.forEach((c) => c.dispose());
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
