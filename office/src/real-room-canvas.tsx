import { useImperativeHandle, useLayoutEffect, useRef, type Ref } from "react";
import {
  mountRealRoomScene,
  type OfficeWorkplace,
  type RoomCameraPose,
  type RoomSceneState,
} from "./scene/view";
import type { Daypart } from "./scene/daypart";
import type { LeisureKey } from "./scene/leisure";
import type { Weather } from "./scene/window-rain";
import type { OfficeSkin } from "./scene/office-skin";
import type { OfficeRoomObject } from "./room-collaboration";
import { pickRoomObject } from "./scene/room-collaboration-scene";

export interface RealRoomCameraControls {
  home(): void;
  respond(id: string, key: string, kind: "approved" | "answered" | "rejected"): void;
  requestFailed(): void;
  suggestBreak(id: string, action: LeisureKey | "return", partner?: string, follow?: boolean): boolean;
  restore(): void;
  orbit(angle: number, scale: number): void;
  focus(id: string): void;
  focusLocation(location: "reception" | "board" | "approvals" | "shelf" | "server" | "greenhouse" | "entrance" | "clock" | "windowView"): void;
}

export interface RealRoomCanvasProps {
  ref?: Ref<RealRoomCameraControls>;
  scope: string | null;
  membershipVerified?: boolean;
  sceneState: RoomSceneState;
  selectedId: string | null;
  selectedObject?: OfficeRoomObject | null;
  editingId: string | null;
  endings?: readonly {
    key: string;
    agentId: string;
    status: "completed" | "failed" | "canceled" | "rejected";
  }[];
  daypart: Daypart | null;
  weather: Weather;
  skin: OfficeSkin;
  dispatcherLabel: string;
  label: string;
  onAvailable(available: boolean): void;
  onSeats(seats: readonly (string | null)[]): void;
  onSelect(id: string, key?: string): void;
  onDecision(id: string, kind: "approval" | "question"): void;
  onLeisure(ids: readonly string[]): void;
  onArrival(id: string): void;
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
      respond(id, key, kind) { scene.current?.respond(id, key, kind); },
      requestFailed() { scene.current?.requestFailed(); },
      suggestBreak(id, action, partner, follow) {
        const current = scene.current;
        if (!current?.suggestBreak(id, action, partner)) return false;
        if (follow && action !== "return") {
          if (focused.current) restore();
          current.followBreak(id);
        }
        return true;
      },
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
    const canvas = document.createElement("canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", latest.current.label);
    element.append(canvas);
    let current: Scene;
    try {
      current = mountRealRoomScene(
        canvas,
        latest.current.sceneState,
        (id, key) => {
          if (focused.current === id) focus(id);
          latest.current.onSelect(id, key);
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
        (id, kind) => {
          const state = latest.current;
          if (state.membershipVerified && scope.current === state.scope) state.onDecision(id, kind);
        },
        (ids) => latest.current.onLeisure(ids),
        (id) => latest.current.onArrival(id),
      );
    } catch {
      canvas.remove();
      latest.current.onAvailable(false);
      return;
    }
    scene.current = current;
    current.setDaypart(latest.current.daypart);
    current.setWeather(latest.current.weather);
    current.setSkin(latest.current.skin);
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

  // Keep the employee in the visible part of the scene above a bottom sheet.
  // Shift the projection so labels and hit testing still follow the same camera.
  useLayoutEffect(() => {
    const current = scene.current, canvas = host.current;
    const room = canvas?.closest(".real-office");
    const card = room?.querySelector(".office-staff-card");
    if (!props.selectedId || !current || !canvas || !card) return;
    const counts = room?.querySelector(".office-room-counts");
    const frame = () => {
      const view = canvas.getBoundingClientRect(), panel = card.getBoundingClientRect();
      const top = counts?.getBoundingClientRect().bottom ?? view.top;
      const offset = panel.width > view.width * .75
        ? Math.max(0, (view.bottom - panel.top - (top - view.top)) / 2) : 0;
      current.frameAbovePanel(view.width, view.height, offset);
    };
    const observer = new ResizeObserver(frame);
    observer.observe(canvas);
    observer.observe(card);
    if (counts) observer.observe(counts);
    frame();
    return () => {
      observer.disconnect();
      current.frameAbovePanel(0, 0, 0);
    };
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
    const employees = new Set(props.sceneState.employees.map(({ id }) => id));
    const verified = !!props.scope && props.sceneState.synchronized;
    for (const { key, agentId, status } of props.endings ?? []) {
      if (finished.current.has(key)) continue;
      finished.current.add(key);
      if (verified && employees.has(agentId))
        current.finish(key, agentId, status);
    }
  }, [props.sceneState, props.endings, props.scope]);
  useLayoutEffect(() => {
    scene.current?.setDaypart(props.daypart);
  }, [props.daypart]);
  useLayoutEffect(() => {
    scene.current?.setWeather(props.weather);
  }, [props.weather]);
  useLayoutEffect(() => {
    scene.current?.setSkin(props.skin);
  }, [props.skin]);

  return <div className="real-room-canvas" ref={host} />;
}
