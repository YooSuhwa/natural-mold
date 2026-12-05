import * as T from "three";
import { OrbitControls } from "three/addons/controls/OrbitControls.js";
import { createEmployee } from "../characters/moldy/model";
import { bodyDimensions, type MoldyShape } from "../characters/moldy/shape";
import { ModelKit } from "./model";
import { createRoom, desks } from "./room";

import { WaterBreak, type WorkState } from "./water-break";
import { waterProps } from "./water-props";
import { studioBackdrop } from "./interior";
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
  scene.background = backdrop;
  const kit = new ModelKit();
  const room = createRoom(kit, dispatcherLabel);
  scene.add(room.root);
  const cast: Array<
    ReturnType<typeof createEmployee> | ReturnType<NonNullable<typeof portrait>>
  > = [];
  try {
    for (const [i, id] of staff.entries()) {
      const member =
        portrait && (!compare || i % 2 === 1)
          ? portrait(room.root, id)
          : createEmployee(kit, room.root, id);
      member.root.position.copy(room.workstations[i].point("seat"));
      const { widthScale, heightScale } = bodyDimensions(studioShapes[i]);
      member.root.scale.set(widthScale, heightScale, widthScale);
      if (pose === "reception" && i === 0) {
        member.root.position.copy(room.reception.point("visitor"));
        member.root.rotation.y = -1.25;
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
    renderer.dispose();
    renderer.forceContextLoss();
    throw error;
  }
  let traffic: OfficeTraffic | undefined;
  let overlay: ReturnType<typeof trafficOverlay> | undefined;
  let water: WaterBreak | undefined;
  let props: ReturnType<typeof waterProps> | undefined;
  function waterAction() {
    const traffic = simulation();
    water ??= new WaterBreak(traffic);
    props ??= waterProps(room, cast);
    return water;
  }
  let moving = false;
  function simulation() {
    if (!traffic) {
      traffic = new OfficeTraffic(
        officeFloor(room),
        staff.map((id, i) => ({
          id,
          radius: bodyDimensions(studioShapes[i]).radius,
        })),
      );
      overlay = trafficOverlay(traffic);
      scene.add(overlay.mesh);
    }
    return traffic;
  }
  const sky = new T.HemisphereLight(0xfff7e9, 0xbd9780, 1.75);
  const sun = new T.DirectionalLight(0xffe5c5, 2.48);
  sun.position.set(-9, 19, 9);
  sun.castShadow = true;
  sun.shadow.camera.left = -23;
  sun.shadow.camera.right = 23;
  sun.shadow.camera.top = 20;
  sun.shadow.camera.bottom = -20;
  sun.shadow.camera.far = 65;
  sun.shadow.mapSize.set(2048, 2048);
  sun.shadow.normalBias = 0.02;
  sun.shadow.bias = -0.00018;
  sun.shadow.radius = 3.6;
  sun.shadow.blurSamples = 8;
  scene.add(sun, sky);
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
  const tick = (ms: number) => {
    const dt = last ? Math.min(0.05, (ms - last) / 1000) : 0;
    last = ms;
    elapsed += dt;
    if (moving && traffic) {
      traffic.tick(dt);
      water?.tick(dt);
      traffic.members.forEach((m, i) => {
        cast[i].root.position.copy(m.position);
        cast[i].root.rotation.y = m.heading;
      });
    }
    overlay?.draw();
    cast.forEach((c, i) =>
      c.update(reduced.matches ? 0.5 : elapsed + i * 0.71, camera),
    );
    if (water) props?.draw(water);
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
  return {
    updateWork(id: string, state: WorkState) {
      const i = staff.indexOf(id);
      if (i < 0) return;
      const action = waterAction();
      action.updateWork(i, state);
      props?.draw(action);
    },
    waterBreak(id: string) {
      const i = staff.indexOf(id);
      if (i < 0) return false;
      moving = true;
      return waterAction().request(i);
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
      water?.reset();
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
        memory: { ...renderer.info.memory },
        frames: renderer.info.render.frame,
        camera: camera.position.toArray(),
        target: controls.target.toArray(),
        staffCount: cast.length,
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
        focus(room.water.point("button"), new T.Vector3(-1.9, 1.1, -3.6));
        return;
      }
      if (i >= 0)
        focus(cast[i].root.position.clone().add(new T.Vector3(0, 0.7, 0)));
    },
    board() {
      focus(room.whiteboard.point("closeup"), new T.Vector3(-5.9, 3.8, 7));
    },
    dispenser(side: boolean) {
      focus(
        room.water.point("tray").lerp(room.water.point("button"), 0.5),
        side
          ? new T.Vector3(-0.8, 1.35, -3.7)
          : new T.Vector3(-3.7, 1.75, -2.2),
      );
    },
    reception() {
      focus(room.reception.point("closeup"), new T.Vector3(-1.0, 1.75, 6.9));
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
    night(enabled: boolean) {
      room.setNight(enabled);
      sky.intensity = enabled ? 1.15 : 1.75;
      sky.color.set(enabled ? 0xb3c8ec : 0xfff7e9);
      sun.intensity = enabled ? 1.35 : 2.48;
      sun.color.set(enabled ? 0xffb16b : 0xffe5c5);
      scene.background = enabled ? new T.Color("#384856") : backdrop;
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
      cast.forEach((c) => c.dispose());
      room.dispose();
      kit.dispose();
      backdrop.dispose();
      props?.dispose();
      overlay?.dispose();
      sun.shadow.dispose();
      scene.clear();
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
}
