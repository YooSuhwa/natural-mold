import { useImperativeHandle, useLayoutEffect, useRef, type Ref } from "react";
import {
  mountRealRoomScene,
  type OfficeWorkplace,
  type RoomCameraPose,
  type RoomSceneState,
} from "./scene/view";
import type { Daypart } from "./scene/daypart";
import type { Weather } from "./scene/window-rain";
import type { OfficeRoomObject } from "./room-collaboration";
import { pickRoomObject } from "./scene/room-collaboration-scene";

export interface RealRoomCameraControls {
  home(): void;
  restore(): void;
  orbit(angle: number, scale: number): void;
  focus(id: string): void;
  focusLocation(location: "reception" | "board" | "approvals" | "shelf" | "server" | "greenhouse"): void;
}

export interface RealRoomCanvasProps {
  ref?: Ref<RealRoomCameraControls>;
  scope: string | null;
  membershipVerified?: boolean;
  sceneState: RoomSceneState;
  selectedId: string | null;
  selectedObject?: OfficeRoomObject | null;
  editingId: string | null;
  deliveries: readonly { key: string; agentId: string }[];
  endings?: readonly {
    key: string;
    agentId: string;
    status: "completed" | "failed" | "canceled" | "rejected";
  }[];
  daypart: Daypart | null;
  weather: Weather;
  dispatcherLabel: string;
  label: string;
  onAvailable(available: boolean): void;
  onSeats(seats: readonly (string | null)[]): void;
  onSelect(id: string): void;
  onSelectObject(selection: OfficeRoomObject): void;
  onSelectWorkplace(target: OfficeWorkplace): void;
}

interface CameraMemory {
  scope: string;
  pose: RoomCameraPose;
  selectedId: string | null;
  beforeFocus: RoomCameraPose | null;
}

function validPose(value: unknown): value is RoomCameraPose {
  const vector = (v: unknown) =>
    Array.isArray(v) && v.length === 3 && v.every(Number.isFinite);
  return (
    typeof value === "object" &&
    value !== null &&
    "position" in value &&
    vector(value.position) &&
    "target" in value &&
    vector(value.target)
  );
}

function rememberedCamera(scope: string): CameraMemory | null {
  const value = window.history.state?.officeRoomCamera;
  if (value?.scope !== scope || !validPose(value.pose)) return null;
  if (value.selectedId !== null && typeof value.selectedId !== "string")
    return null;
  return {
    ...value,
    beforeFocus: validPose(value.beforeFocus) ? value.beforeFocus : null,
  };
}

type Scene = ReturnType<typeof mountRealRoomScene>;

export default function RealRoomCanvas(props: RealRoomCanvasProps) {
  const membershipVerified =
    props.membershipVerified ?? props.sceneState.synchronized;
  const host = useRef<HTMLDivElement>(null);
  const scene = useRef<Scene | null>(null);
  const latest = useRef(props);
  const scope = useRef<string | null>(null);
  const focused = useRef<string | null>(null);
  const beforeFocus = useRef<RoomCameraPose | null>(null);
  const seen = useRef(new Set<string>());
  const finished = useRef(new Set<string>());
  useLayoutEffect(() => {
    latest.current = props;
  });

  function restore() {
    const current = scene.current;
    if (!current) return;
    current.restore();
    if (beforeFocus.current) current.setCameraPose(beforeFocus.current);
    focused.current = null;
    beforeFocus.current = null;
  }

  function focus(id: string) {
    const current = scene.current;
    if (!current || !current.getSeats().includes(id)) return;
    beforeFocus.current ??= current.getCameraPose();
    focused.current = id;
    current.focus(id);
  }

  useImperativeHandle(
    props.ref,
    () => ({
      home() {
        focused.current = null;
        beforeFocus.current = null;
        scene.current?.home();
      },
      restore,
      orbit(angle, scale) {
        scene.current?.orbit(angle, scale);
      },
      focus,
      focusLocation(location) {
        const current = scene.current;
        if (!current) return;
        beforeFocus.current ??= current.getCameraPose();
        focused.current = null;
        if (location === "approvals") current.reviewDesk();
        else current[location]();
      },
    }),
    [],
  );

  useLayoutEffect(() => {
    const element = host.current;
    if (!element) return;
    // Each effect lifetime gets a fresh WebGL context, including StrictMode replay.
    const canvas = document.createElement("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", latest.current.label);
    element.append(canvas);
    let current: Scene;
    try {
      current = mountRealRoomScene(
        canvas,
        latest.current.sceneState,
        (id) => {
          if (focused.current === id) focus(id);
          latest.current.onSelect(id);
        },
        latest.current.dispatcherLabel,
        (selection) => {
          const state = latest.current;
          const room = state.sceneState;
          if (
            scene.current === current &&
            scope.current !== null &&
            scope.current === state.scope &&
            state.membershipVerified !== false &&
            room.synchronized &&
            pickRoomObject(room.collaboration, selection)
          )
            state.onSelectObject(selection);
        },
        (target) => {
          const state = latest.current;
          if (state.membershipVerified && scope.current === state.scope)
            state.onSelectWorkplace(target);
        },
      );
    } catch {
      canvas.remove();
      latest.current.onAvailable(false);
      return;
    }
    scene.current = current;
    seen.current = new Set(latest.current.deliveries.map(({ key }) => key));
    finished.current = new Set(latest.current.endings?.map(({ key }) => key));
    function seatsChanged() {
      const seats = current.getSeats();
      if (focused.current && !seats.includes(focused.current)) restore();
      latest.current.onSeats(seats);
    }
    const unsubscribe = current.subscribeSeats(seatsChanged);
    seatsChanged();
    latest.current.onAvailable(true);

    function remember() {
      const state = latest.current;
      if (
        !scope.current ||
        !(state.membershipVerified ?? state.sceneState.synchronized)
      )
        return;
      const entry: CameraMemory = {
        scope: scope.current,
        pose: current.getCameraPose(),
        selectedId: focused.current,
        beforeFocus: beforeFocus.current,
      };
      window.history.replaceState(
        { ...window.history.state, officeRoomCamera: entry },
        "",
      );
    }
    function lost(event: Event) {
      event.preventDefault();
      latest.current.onAvailable(false);
    }
    // The reader drops its snapshot on pagehide. Save the camera before that
    // invalidates the cast, then require a fresh membership check on Back.
    function leave() {
      remember();
      scope.current = null;
    }
    function followLink(event: MouseEvent) {
      if (event.target instanceof Element && event.target.closest("a[href]"))
        remember();
    }
    document.addEventListener("click", followLink, true);
    window.addEventListener("pagehide", leave, true);
    canvas.addEventListener("webglcontextlost", lost);
    return () => {
      remember();
      canvas.removeEventListener("webglcontextlost", lost);
      document.removeEventListener("click", followLink, true);
      window.removeEventListener("pagehide", leave, true);
      unsubscribe();
      scene.current = null;
      scope.current = null;
      focused.current = null;
      beforeFocus.current = null;
      current.dispose();
      canvas.remove();
    };
  }, []);

  useLayoutEffect(() => {
    host.current
      ?.querySelector("canvas")
      ?.setAttribute("aria-label", props.label);
  }, [props.label]);

  useLayoutEffect(() => {
    scene.current?.setRoomState(props.sceneState);
  }, [props.sceneState]);

  useLayoutEffect(() => {
    const selected = props.selectedObject;
    scene.current?.setSelectedObject(
      selected &&
        membershipVerified &&
        props.scope &&
        props.sceneState.synchronized &&
        pickRoomObject(props.sceneState.collaboration, selected)
        ? selected
        : null,
    );
  }, [props.selectedObject, props.sceneState, props.scope, membershipVerified]);

  useLayoutEffect(() => {
    const current = scene.current;
    if (!current) return;
    if (scope.current !== props.scope && scope.current) {
      current.home();
      scope.current = null;
      focused.current = null;
      beforeFocus.current = null;
      seen.current = new Set(props.deliveries.map(({ key }) => key));
      finished.current = new Set(props.endings?.map(({ key }) => key));
    }
    if (!props.scope) {
      scope.current = null;
      return;
    }
    if (!membershipVerified || scope.current === props.scope) return;
    scope.current = props.scope;
    const entry = rememberedCamera(props.scope);
    if (!entry) return;
    if (
      entry.selectedId &&
      (!current.getSeats().includes(entry.selectedId) ||
        props.selectedId !== entry.selectedId)
    ) {
      if (entry.beforeFocus) current.setCameraPose(entry.beforeFocus);
      return;
    }
    focused.current = entry.selectedId;
    beforeFocus.current = entry.beforeFocus;
    current.setCameraPose(entry.pose);
  }, [
    props.scope,
    membershipVerified,
    props.selectedId,
    props.deliveries,
    props.endings,
  ]);

  useLayoutEffect(() => {
    if (props.selectedId && props.selectedId !== focused.current) {
      if (scene.current?.getSeats().includes(props.selectedId))
        focus(props.selectedId);
      else if (focused.current) restore();
    } else if (!props.selectedId && focused.current) {
      restore();
    }
  }, [props.selectedId, props.scope]);

  useLayoutEffect(() => {
    const current = scene.current;
    if (!current || !props.editingId) return;
    const id = props.editingId;
    current.setEmployeeEditing(id, true);
    return () => {
      if (scene.current === current) current.setEmployeeEditing(id, false);
    };
  }, [props.editingId]);

  useLayoutEffect(() => {
    const current = scene.current;
    if (!current) return;
    const active = new Set(props.sceneState.deliveryIds ?? props.sceneState.activeAssignmentIds);
    const employees = new Set(props.sceneState.employees.map(({ id }) => id));
    const verified = !!props.scope && props.sceneState.synchronized;
    for (const { key, agentId } of props.deliveries) {
      if (seen.current.has(key)) continue;
      seen.current.add(key);
      if (verified && active.has(key) && employees.has(agentId))
        current.deliver(key, agentId);
    }
    for (const { key, agentId, status } of props.endings ?? []) {
      if (finished.current.has(key)) continue;
      finished.current.add(key);
      if (verified && employees.has(agentId))
        current.finish(key, agentId, status);
    }
    // An empty resync projection does not retire assignments in the server room.
    if (!props.sceneState.synchronized) return;
    const incoming = new Set(props.deliveries.map((event) => event.key));
    for (const key of seen.current) {
      if (!active.has(key) && !incoming.has(key)) seen.current.delete(key);
    }
  }, [props.sceneState, props.deliveries, props.endings, props.scope]);
  useLayoutEffect(() => {
    scene.current?.setDaypart(props.daypart);
  }, [props.daypart]);
  useLayoutEffect(() => {
    scene.current?.setWeather(props.weather);
  }, [props.weather]);

  return <div className="real-room-canvas" ref={host} />;
}
