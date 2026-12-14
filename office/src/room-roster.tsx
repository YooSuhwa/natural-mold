import {
  lazy,
  Suspense,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { flushSync } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import { useTranslations } from "use-intl";
import { defaultAppearance } from "@moldy/room-client/appearance";
import { representativeWork } from "./room-work";
import { OfficeRoomReader } from "./room-reader";
import RealRoomPeople from "./real-room-people";
import RealRoomCollaboration from "./real-room-collaboration";
import { useRoomObject } from "./use-room-object";
import type { RealRoomCameraControls } from "./real-room-canvas";
import type { RoomSceneEmployee, RoomSceneState } from "./scene/view";
import type { Weather } from "./scene/window-rain";
import { officeSkins, type OfficeSkin } from "./scene/office-skin";
import { dayparts, type Daypart } from "./scene/daypart";
import { WorkDecision, type DecisionTarget } from "./office-work-actions";
import { RoomConsole, RoomNews, type ConsoleTarget } from "./room-console";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import { readOfficeCreationAccess } from "@moldy/room-client/office-staff";
import StaffEntry, { type StaffArrival } from "./office-staff-entry";
import OfficeGreenhouseBuilder from "./office-greenhouse-builder";
import "./real-room.css";

const RealRoomCanvas = lazy(() => import("./real-room-canvas"));
const AppearanceEditor = lazy(() => import("./appearance-editor"));
const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
const skinStorageKey = "moldy.office.skin";
function subscribeMotion(listener: () => void) {
  reduced.addEventListener("change", listener);
  return () => reduced.removeEventListener("change", listener);
}
interface RoomProps {
  roomId: string;
  identityKey: string;
  archived?: boolean;
  accessSuspended?: boolean;
  textCommandsAvailable?: boolean;
  onAccessRetry?: () => void;
}
function viewLink(list: boolean, reducedMotion: boolean) {
  const url = new URL(location.href);
  if (list) url.searchParams.set("view", "list");
  else if (reducedMotion) url.searchParams.set("view", "scene");
  else url.searchParams.delete("view");
  return url.pathname + url.search + url.hash;
}

function createdEmployee() {
  const answer = new URLSearchParams(location.search).get("createdAgent");
  return answer && /^[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}$/i.test(answer) ? answer.toLowerCase() : null;
}

function RoomOffice({
  roomId,
  identityKey,
  archived,
  accessSuspended = false,
  textCommandsAvailable = false,
  onAccessRetry,
}: RoomProps) {
  const t = useTranslations();
  const rt = useTranslations("realRoom");
  const scope = identityKey + "/" + roomId;
  const reader = useMemo(
    () => new OfficeRoomReader(roomId),
    [roomId, accessSuspended],
  );
  const state = useSyncExternalStore(reader.subscribe, reader.getSnapshot);
  useEffect(() => {
    if (!accessSuspended) return reader.open();
  }, [reader, accessSuspended]);
  const { staff, workKnown, deliveries, endings, receiptIds, approvedIds } = state;
  const status = accessSuspended ? "retrying" : state.status;
  const [drawer, setDrawer] = useState<"roster" | "menu" | null>(null);
  const rosterButton = useRef<HTMLButtonElement>(null);
  const menuButton = useRef<HTMLButtonElement>(null);
  const [selected, select] = useState<string | null>(() => {
    const prior = history.state?.officeSelection;
    return prior?.scope === scope && typeof prior.id === "string"
      ? prior.id
      : null;
  });
  const [editing, edit] = useState<string | null>(null);
  const [consoleTarget, setConsoleTarget] = useState<ConsoleTarget | null>(null);
  const [newsCollapsed, setNewsCollapsed] = useState(true);
  const [sceneLeisure, setSceneLeisure] = useState<readonly string[]>([]);
  const [deciding, decideWork] = useState<DecisionTarget | null>(null);
  const [confirmedApprovals, setConfirmedApprovals] = useState<readonly string[]>([]);
  const [entry, setEntry] = useState<{ created: string | null } | null>(() => {
    const created = createdEmployee();
    return created ? { created } : null;
  });
  const [joining, setJoining] = useState<StaffArrival | null>(null);
  const [arrivals, setArrivals] = useState<readonly StaffArrival[]>([]);
  const [welcome, setWelcome] = useState<string | null>(null);
  const [greenhouse, setGreenhouse] = useState(false);
  const [building, setBuilding] = useState(false);
  const [previewingArrival, setPreviewingArrival] = useState<string | null>(null);
  const actionOpener = useRef<HTMLElement | null>(null);
  const [seats, setSeats] = useState<readonly (string | null)[] | null>(null);
  const [available, setAvailable] = useState<boolean | null>(null);
  const [daypart, setDaypart] = useState<Daypart | null>(null);
  const [requestsOnly, setRequestsOnly] = useState(false);
  const [report, setReport] = useState<{ employee: string; key: string }>();
  const [weather, setWeather] = useState<Weather>("clear");
  const [skin, setSkin] = useState<OfficeSkin>(() => {
    try {
      const stored = localStorage.getItem(skinStorageKey);
      return officeSkins.find((choice) => choice === stored) ?? "default";
    } catch {
      return "default";
    }
  });
  function chooseSkin(next: OfficeSkin) {
    setSkin(next);
    try { localStorage.setItem(skinStorageKey, next); } catch {   }
  }
  const [muted, setMuted] = useState(() => {
    try { return localStorage.getItem("moldy.office.mute-reception") === "yes"; }
    catch { return false; }
  });
  const [opened, setOpened] = useState(false);
  const [departed, setDeparted] = useState(false);
  const roomObject = useRoomObject(
    reader,
    state,
    scope,
    accessSuspended,
    departed,
  );
  const returning = useRef(false);
  const resuming = useRef(false);
  const root = useRef<HTMLElement>(null);
  const camera = useRef<RealRoomCameraControls>(null);
  const opener = useRef<HTMLElement | null>(null);
  const reducedMotion = useSyncExternalStore(
    subscribeMotion,
    () => reduced.matches,
  );
  const view = new URLSearchParams(location.search).get("view");
  const listOnly = view === "list" || (reducedMotion && view !== "scene");
  const denied = status === "denied" || status === "error";
  const useScene =
    !denied && !listOnly && available !== false;
  const showScene = !departed && useScene && (opened || !!staff);
  const verified = status === "ready";
  const rosterPending =
    !staff && (status === "retrying" || status === "loading");
  const readOnly = !!archived || !!staff?.readOnly;
  const current = staff?.employees.find(
    (employee) => employee.agentId === selected,
  );
  const edited = staff?.employees.find(
    (employee) => employee.agentId === editing && employee.record.can_edit,
  );
  const name = staff
    ? staff.roomName || t("studioRoster.unnamedRoom")
    : t("title");
  const permissions = staff?.permissions ?? [];
  const canPost = verified && !readOnly && textCommandsAvailable && permissions.includes("can_post");
  const canRequest = canPost && permissions.includes("can_request");
  const canAdd = verified && !readOnly && permissions.includes("can_manage_agents");
  const creationAccess = useQuery({
    queryKey: ["office-agent-creation-access", identityKey],
    queryFn: ({ signal }) => readOfficeCreationAccess(signal),
    enabled: canAdd,
    refetchInterval: 15000,
    retry: false,
  });
  const canBuild = canAdd && creationAccess.data === true;
  const members = new Set(staff?.employees.map((employee) => employee.agentId));
  const hasScene = showScene && available === true;
  const welcomed = (!hasScene || reducedMotion || welcome !== previewingArrival)
    ? staff?.employees.find((employee) => employee.agentId === welcome) : undefined;
  const panelOpen = !!(current || roomObject.selected || edited || deciding || entry || welcomed || greenhouse || building);
  const directoryVisible = !hasScene || (drawer === "roster" && !panelOpen);
  const menuVisible = drawer === "menu" && !panelOpen;
  const decisionRow = deciding && staff?.assignments.find((row) =>
    row.assignment_id === deciding.assignmentId && row.detail_allowed && row.status === "waiting" && row.can_decide);
  const decisionAllowed = verified && !readOnly && !!decisionRow;
  const manages = [
    "can_edit_room",
    "can_manage_agents",
    "can_archive",
    "can_delete",
  ].some((permission) => permissions.some((item) => item === permission));
  const mailboxLabel = rt("receptionWaiting");
  const sharedMailboxLabel = rt("receptionUnassigned");
  const approvalLabel = rt("approvalNotice");
  const questionLabel = rt("questionNotice");
  const teamLeadLabel = rt("teamLead");
  const activityLabels = useMemo(() => {
    const keys = ["coffee", "water", "read", "window", "stretch", "nap", "fishtank", "massage", "jukebox", "plant", "magazine", "sofaChat", "arcade", "pingpong", "visit", "pantryChat"];
    return {
      ...Object.fromEntries(keys.filter((key) => t.has("leisure.names." + key))
        .map((key) => [key, t("leisure.names." + key)])),
      moving: rt("moving"), thinking: rt("thinking"), queued: rt("queued"),
      idle: rt("leisure"),
    };
  }, [rt, t]);
  const scene = useMemo<RoomSceneState>(() => {
    const active = staff?.assignments ?? [];
    const byAgent = new Map<string, typeof active>();
    for (const row of active) {
      if (row.assignee.kind !== "agent" || !row.assignee.id) continue;
      const existing = byAgent.get(row.assignee.id);
      if (existing) existing.push(row);
      else byAgent.set(row.assignee.id, [row]);
    }
    const collaboration = roomObject.projection;
    const requests = new Map(
      [
        ...(collaboration?.board ?? []),
        ...(collaboration?.handoffs ?? []),
        ...(collaboration?.steps ?? []),
      ].map((item) => [item.assignmentId, item.requestId]),
    );

    const employees: RoomSceneEmployee[] = (staff?.employees ?? []).map(
      (employee) => ({
        id: employee.agentId,
        name: employee.name,
        teamLead: employee.author.isTeamLead === true,
        question: verified && (byAgent.get(employee.agentId) ?? []).some((row) =>
          row.status === "waiting" && row.wait_reason === "question" && row.can_decide === true),
        appearance:
          employee.record.appearance ?? defaultAppearance(employee.agentId),
        work: representativeWork(
          byAgent.get(employee.agentId) ?? [],
          employee.agentId,
          workKnown,
        ),
        assignments:
          verified && workKnown
            ? (byAgent.get(employee.agentId) ?? []).map((row) => ({
                id: row.assignment_id,
                messageId: row.message_id,
                requestId: requests.get(row.assignment_id),
                status: row.status,
                canDecide: row.detail_allowed && row.can_decide === true,
              }))
            : [],
      }),
    );
    const visible = new Set(employees.map((member) => member.id));
    return {
      employees,
      requestsOnly,
      reports: verified && workKnown ? (state.activity?.assignments ?? []).flatMap(row =>
        row.status === "completed" && row.detailAllowed && row.assignee.kind === "agent" && row.assignee.id
          ? [{ employee: row.assignee.id, key: row.id, attempt: row.attemptNo }] : []) : [],
      arrivals: joining && verified && visible.has(joining.id) && !arrivals.some(({ id }) => id === joining.id)
        ? [...arrivals, joining] : arrivals,
      rosterPending,
      replacingRoster: !accessSuspended && !departed && state.replacingRoster,
      synchronized: verified && workKnown,
      collaboration: roomObject.projection,
      approvalLabel,
      questionLabel,
      teamLeadLabel,
      activityLabels,
      readingApproval: decisionAllowed && deciding?.kind === "approval" ? deciding : undefined,
      localApproval: verified && !readOnly ? confirmedApprovals.at(-1) : undefined,
      approvedIds: verified && !readOnly ? [...(approvedIds ?? []), ...confirmedApprovals] : undefined,
      reception: {
        pending: (staff?.pendingRequests ?? []).filter(({ message_id }) =>
          !active.some((row) => row.message_id === message_id)).map(({ message_id }) => message_id),
        receipts: receiptIds ?? [],
        deliveries: deliveries.filter(({ agentId }) => visible.has(agentId)),
        assigned: active.flatMap((row) =>
          row.attempt_no === 1 && row.thread_id !== undefined && row.assignee.kind === "agent" &&
          row.assignee.id && visible.has(row.assignee.id)
            ? [{ key: row.assignment_id, agentId: row.assignee.id }] : []),
        label: mailboxLabel,
        sharedLabel: sharedMailboxLabel,
        muted,
      },
    };
  }, [requestsOnly, state.activity?.assignments, staff, verified, workKnown, rosterPending, roomObject.projection, accessSuspended, departed, state.replacingRoster, arrivals, joining, deliveries, receiptIds, mailboxLabel, sharedMailboxLabel, muted, approvalLabel, questionLabel, teamLeadLabel, activityLabels, decisionAllowed, deciding, approvedIds, confirmedApprovals, readOnly]);

  useLayoutEffect(() => {
    const hide = () => {
      returning.current = true;
      resuming.current = false;
      opener.current = null;
      flushSync(() => {
        setReport(undefined);
        setDeparted(true);
        setDrawer(null);
        setSeats(null);
        setAvailable(null);
        edit(null);
        setConsoleTarget(null);
        decideWork(null);
        setConfirmedApprovals([]);
        setEntry(null);
        setJoining(null);
        setWelcome(null);
        setArrivals([]);
      });
    };
    const show = (event: PageTransitionEvent) => {
      if (event.persisted) resuming.current = true;
    };
    window.addEventListener("pagehide", hide, true);
    window.addEventListener("pageshow", show, true);
    return () => {
      window.removeEventListener("pagehide", hide, true);
      window.removeEventListener("pageshow", show, true);
    };
  }, []);
  useLayoutEffect(() => {
    if (resuming.current && (staff || denied || status === "retrying")) {
      resuming.current = false;
      setDeparted(false);
    }
  }, [staff, denied, status]);
  useLayoutEffect(() => {
    if (denied || readOnly) setConfirmedApprovals([]);
    if (deciding && !decisionAllowed) decideWork(null);
    if (!editing && actionOpener.current) {
      if (actionOpener.current.isConnected && !actionOpener.current.closest("[hidden]"))
        actionOpener.current.focus({ preventScroll: true });
      actionOpener.current = null;
    }
  }, [editing, deciding, decisionAllowed, denied, readOnly]);
  useEffect(() => {
    if (!joining) return;
    const timer = window.setInterval(() => void reader.refresh(), 1500);
    return () => window.clearInterval(timer);
  }, [joining, reader]);
  useLayoutEffect(() => {
    if (denied || (verified && !canAdd)) {
      setEntry(null);
      setJoining(null);
      setWelcome(null);
      setGreenhouse(false);
      setBuilding(false);
      setPreviewingArrival(null);
      return;
    }
    if (!joining || !canAdd || !staff?.employees.some((employee) => employee.agentId === joining.id)) return;
    setJoining(null);
    setEntry(null);
    setWelcome(joining.id);
    setArrivals((seen) => seen.some(({ id }) => id === joining.id) ? seen : [...seen, joining]);
  }, [canAdd, denied, joining, staff, verified]);
  useLayoutEffect(() => {
    if (staff) setOpened(true);
    if (departed && !resuming.current) return;
    if (editing && (!edited || readOnly)) edit(null);
    if (!current) opener.current = null;
    if (returning.current && !staff && status === "loading") return;
    returning.current = false;
    if (state.replacingRoster && !staff) {
      return;
    }
    if (selected && !current && (opened || staff || denied)) select(null);
  }, [
    staff,
    opened,
    editing,
    edited,
    readOnly,
    selected,
    current,
    denied,
    departed,
    status,
    state.replacingRoster,
  ]);
  useLayoutEffect(() => {
    if (returning.current && !staff && status === "loading") return;
    if (!staff && !denied && !opened) return;
    history.replaceState(
      {
        ...history.state,
        ...(denied ? { officeRoomCamera: null } : {}),
        officeSelection: current ? { scope, id: current.agentId } : null,
      },
      "",
    );
  }, [current?.agentId, scope, opened, denied, !!staff, status]);
  useLayoutEffect(() => {
    if ((!current && !roomObject.selected) || departed) return;
    const heading = root.current?.querySelector<HTMLElement>(
      roomObject.selected
        ? "[data-office-collaboration-heading]"
        : "[data-office-panel-title]",
    );
    if (!heading) return;
    if (heading.getClientRects().length && !heading.closest("[inert]")) {
      heading.focus();
      return;
    }
    const observer = new ResizeObserver(() => {
      if (heading.getClientRects().length && !heading.closest("[inert]")) {
        heading.focus();
        observer.disconnect();
      }
    });
    observer.observe(heading);
    return () => observer.disconnect();
  }, [current?.agentId, roomObject.selected, departed]);

  function choose(id: string, button?: HTMLElement, key?: string) {
    if (!staff?.employees.some((employee) => employee.agentId === id)) return;
    setReport(key ? { employee: id, key } : undefined);
    if (id !== selected) {
      actionOpener.current = null;
      edit(null);
    }
    setGreenhouse(false);
    roomObject.clear();
    opener.current =
      button ??
      root.current?.querySelector<HTMLElement>(
        `[data-office-agent-id="${CSS.escape(id)}"]`,
      ) ??
      null;
    if (selected === id)
      root.current
        ?.querySelector<HTMLElement>("[data-office-panel-title]")
        ?.focus();
    select(id);
  }
  function closePanel() {
    setReport(undefined);
    const previous = opener.current;
    select(null);
    requestAnimationFrame(() => {
      const fallback =
        selected &&
        root.current?.querySelector<HTMLElement>(
          `[data-office-roster-id="${CSS.escape(selected)}"]`,
        );
      if (previous?.isConnected) previous.focus();
      else if (fallback) fallback.focus();
    });
  }

  function captureAction() {
    actionOpener.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  }

  function openReception(focus: boolean) {
    if (!canRequest || entry || welcome) return;
    captureAction();
    if (actionOpener.current?.closest("#office-room-menu")) actionOpener.current = menuButton.current;
    setDrawer(null);
    select(null);
    roomObject.clear();
    edit(null);
    setGreenhouse(false);
    if (focus) camera.current?.focusLocation("reception");
    setNewsCollapsed(true);
    setConsoleTarget({ kind: "auto" });
  }

  function openInvitation() {
    if (!canAdd || joining || previewingArrival) return;
    closeEntry();
    edit(null);
    setWelcome(null);
    setGreenhouse(false);
    setEntry({ created: null });
  }

  function openBuilder() {
    if (!canBuild || joining || previewingArrival) return;
    captureAction();
    setDrawer(null);
    select(null);
    roomObject.clear();
    setGreenhouse(false);
    setBuilding(true);
  }

  function joined(arrival: StaffArrival) {
    setBuilding(false);
    setJoining(arrival);
    if (arrival.kind === "greenhouse") setPreviewingArrival(arrival.id);
    const url = new URL(location.href);
    if (url.searchParams.has("createdAgent")) {
      url.searchParams.delete("createdAgent");
      history.replaceState(history.state, "", url);
    }
    void reader.refresh();
  }

  function closeEntry() {
    const url = new URL(location.href);
    if (url.searchParams.has("createdAgent")) {
      url.searchParams.delete("createdAgent");
      history.replaceState(history.state, "", url);
    }
    setEntry(null);
    setJoining(null);
  }

  function openDecision(row: ActiveAssignment) {
    const kind = row.wait_reason;
    if (!verified || readOnly || !row.detail_allowed || !row.can_decide ||
      (kind !== "question" && kind !== "approval" && kind !== "connection")) return;
    decideWork({ kind, assignmentId: row.assignment_id, name: row.assignee.displayName ?? "" });
  }

  function openSceneApproval(target?: { id?: string; agentId?: string }) {
    if (!verified || !staff || readOnly || deciding || !roomObject.projection?.approvals.complete)
      return false;
    for (const approval of roomObject.projection.approvals.items) {
      if (!approval.canOpen || (target?.id && target.id !== approval.id) ||
          (target?.agentId && target.agentId !== approval.agentId)) continue;
      const assignment = staff.assignments.find((row) =>
        row.assignment_id === approval.assignmentId && row.status === "waiting" &&
        row.detail_allowed && row.can_decide);
      if (!assignment) continue;
      setDrawer(null);
      decideWork({ kind: "approval", assignmentId: approval.assignmentId, waitId: approval.id,
        name: assignment.assignee.displayName ?? "" });
      return true;
    }
    return false;
  }

  function toggleDrawer(next: "roster" | "menu") {
    if (drawer === next && !panelOpen) {
      setDrawer(null);
      return;
    }
    select(null);
    roomObject.clear();
    edit(null);
    setGreenhouse(false);
    setDrawer(next);
  }

  function closeDrawer() {
    (drawer === "roster" ? rosterButton : menuButton).current?.focus();
    setDrawer(null);
  }

  function showOverview() {
    select(null);
    roomObject.clear();
    setDrawer(null);
    camera.current?.home();
  }

  const working = new Set<string>(), waiting = new Set<string>();
  for (const row of verified ? staff?.assignments ?? [] : []) {
    if (!row.assignee.id) continue;
    if (row.status === "waiting" && row.detail_allowed && row.can_decide && row.wait_reason) waiting.add(row.assignee.id);
    else if (row.status === "queued" || row.status === "running") working.add(row.assignee.id);
  }
  const leisure = (hasScene ? sceneLeisure : []).filter((id) => !working.has(id) && !waiting.has(id));
  if (departed) return <main className="real-office" aria-busy="true" />;
  return (
    <main ref={root} className="real-office" data-office-room-status={status} data-office-scene={hasScene ? "on" : undefined}>
      <header className="real-office-header">
        <div className="real-office-heading">
          <h1>{denied ? t("title") : name}</h1>
          {!denied && staff && readOnly && <span>{rt(archived ? "archived" : "readOnly")}</span>}
        </div>
        <div className="real-office-tools">
          {hasScene && (
            <button type="button" onClick={showOverview}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M9 4H4v5m11-5h5v5M4 15v5h5m11-5v5h-5"/><rect x="9" y="9" width="6" height="6" rx="1"/></svg>
              <span>{t("home")}</span>
            </button>
          )}
          {hasScene && (
            <button type="button" ref={rosterButton} data-office-directory-toggle
              aria-controls="office-room-roster" aria-expanded={directoryVisible}
              onClick={() => toggleDrawer("roster")}>
              <svg aria-hidden="true" viewBox="0 0 24 24"><circle cx="9" cy="8" r="3"/><path d="M3 20v-2a4 4 0 0 1 4-4h4a4 4 0 0 1 4 4v2M16 5a3 3 0 0 1 0 6m2 3a4 4 0 0 1 3 4v2"/></svg>
              <span>{rt("roster")}</span>
            </button>
          )}
          <button type="button" ref={menuButton} data-office-menu-toggle
            aria-controls="office-room-menu" aria-expanded={menuVisible}
            onClick={() => toggleDrawer("menu")}>
            <svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 6h16M4 12h16M4 18h16"/><path d="M8 4v4m8 2v4m-6 2v4" strokeWidth="2.8"/></svg>
            <span>{rt("menu")}</span>
          </button>
        </div>
      </header>
      {verified && hasScene && <div className="office-room-counts" aria-label={rt("staffStatus")} data-office-status-counts>
        <span>{rt("workingCount", { count: [...working].filter((id) => !waiting.has(id)).length })}</span>
        <span>{rt("waitingCount", { count: waiting.size })}</span>
        <span>{rt("leisureCount", { count: leisure.length })}</span>
      </div>}
      <section id="office-room-menu" className="real-office-menu" aria-label={rt("menu")}
        hidden={!menuVisible} onKeyDown={(event) => { if (event.key === "Escape") closeDrawer(); }}>
        <div className="real-office-links">
          <a href="/office/rooms">{rt("change")}</a>
          {verified && staff && <a href={`/projects/${roomId}`}>{rt(manages ? "manage" : "roomDetails")}</a>}
          {!denied && available !== false && <a href={viewLink(!listOnly, reducedMotion)}>
            {rt(listOnly ? "showScene" : "showList")}
          </a>}
          {canAdd && <button type="button" disabled={!!(joining || previewingArrival)} onClick={openInvitation}>{rt("addExisting")}</button>}
          {canBuild && <button type="button" disabled={!!(joining || previewingArrival)} data-office-greenhouse-builder onClick={openBuilder}>{rt("greenhouseBuilder")}</button>}
        </div>
        {available && (
          <>
            <div
              className="real-office-view-controls"
              role="group"
              aria-label={rt("viewControls")}
            >
              <button
                type="button"
                onClick={() => {
                  select(null);
                  camera.current?.restore();
                }}
              >
                {t("back")}
              </button>
              {(["reception", "board", "approvals", "shelf", "server", "greenhouse"] as const).map(
                (place) => (
                  <button
                    type="button"
                    key={place}
                    onClick={() => {
                      select(null);
                      camera.current?.focusLocation(place);
                    }}
                  >
                    {place === "server" || place === "greenhouse" ? rt(place) : t(
                      place === "approvals"
                        ? "collaboration.viewApprovals"
                        : place === "shelf"
                          ? "collaboration.viewShelf"
                          : place === "board" ? "collaboration.focusBoard" : place,
                    )}
                  </button>
                ),
              )}
              {canRequest && <button type="button" data-office-reception-request onClick={() => openReception(false)}>{rt("requestAtReception")}</button>}
              {!readOnly && verified && roomObject.projection?.approvals.items.some((item) => item.canOpen) && (
                <button type="button" onClick={() => openSceneApproval()}>{t("collaboration.openApproval")}</button>
              )}
              {(
                [
                  ["left", "↶", -0.32, 1],
                  ["right", "↷", 0.32, 1],
                  ["in", "＋", 0, 0.78],
                  ["out", "−", 0, 1.28],
                ] as const
              ).map(([key, label, angle, scale]) => (
                <button
                  key={key}
                  type="button"
                  aria-label={t(key)}
                  onClick={() => camera.current?.orbit(angle, scale)}
                >
                  {label}
                </button>
              ))}
            </div>
            <div className="real-office-skin real-office-environment">
              <div role="group" aria-label={rt("requestsOnly")}>
                <button type="button" aria-pressed={requestsOnly} onClick={() => setRequestsOnly(value => !value)}>
                  {rt("requestsOnly")}
                </button>
              </div>
              <div role="group" aria-label={rt("skins.label")}>
                <span>{rt("skins.label")}</span>
                {officeSkins.map((choice) => (
                  <button
                    type="button"
                    key={choice}
                    aria-pressed={skin === choice}
                    onClick={() => chooseSkin(choice)}
                  >
                    {rt("skins." + choice)}
                  </button>
                ))}
              </div>
            </div>
            <details className="real-office-environment">
              <summary>{rt("environment")}</summary>
              <div role="group" aria-label={t("dayparts.label")}>
                <span>{t("dayparts.label")}</span>
                <button
                  type="button"
                  aria-pressed={!daypart}
                  onClick={() => setDaypart(null)}
                >
                  {rt("localTime")}
                </button>
                {dayparts.map((part) => (
                  <button
                    type="button"
                    key={part}
                    aria-pressed={daypart === part}
                    onClick={() => setDaypart(part)}
                  >
                    {t("dayparts." + part)}
                  </button>
                ))}
              </div>
              <div role="group" aria-label={t("weather.label")}>
                <span>{t("weather.label")}</span>
                {skin === "christmas" ? <span>{rt("skins.snowing")}</span> : (["clear", "rain"] as const).map((value) => (
                  <button
                    type="button"
                    key={value}
                    aria-pressed={value === weather}
                    onClick={() => setWeather(value)}
                  >
                    {t("weather." + value)}
                  </button>
                ))}
              </div>
              <label className="real-office-reception-sound">
                <input type="checkbox" checked={muted} onChange={(event) => {
                  const value = event.target.checked;
                  setMuted(value);
                  try { localStorage.setItem("moldy.office.mute-reception", value ? "yes" : "no"); } catch {   }
                }} />
                {rt("muteReception")}
              </label>
            </details>
          </>
        )}
      </section>
      <div className={showScene ? "real-office-body" : "real-office-body list-only"}>
        {showScene && (
          <section className="real-office-room" aria-label={rt("overview")}>
            <Suspense>
              <RealRoomCanvas
                ref={camera}
                scope={scope}
                sceneState={scene}
                membershipVerified={verified && !!staff}
                selectedId={current?.agentId ?? null}
                selectedObject={roomObject.selected}
                editingId={edited?.agentId ?? null}
                endings={endings}
                daypart={daypart}
                weather={weather}
                skin={skin}
                dispatcherLabel={t("dispatcher")}
                label={t("scene")}
                onSelect={(id, key) => choose(id, undefined, key)}
                onDecision={(id, kind) => {
                  if (kind === "approval" && openSceneApproval({ agentId: id })) return;
                  const row = staff?.assignments.find((entry) => entry.assignee.id === id && entry.wait_reason === kind && entry.can_decide);
                  if (row) openDecision(row);
                }}
                onLeisure={setSceneLeisure}
                onSelectObject={(item) => {
                  if (item.kind === "approval" && openSceneApproval({ id: item.id })) return;
                  setDrawer(null);
                  roomObject.choose(item);
                }}
                onSelectWorkplace={(place) => {
                  if (place === "reception") openReception(true);
                  if (place === "approval" && !openSceneApproval()) toggleDrawer("roster");
                  if (place === "board" || place === "shelf") {
                    const latest = place === "board"
                      ? roomObject.projection?.board.find((row) => row.canOpen)
                      : roomObject.projection?.publications.find((row) => row.kind === "file" && row.canOpen);
                    if (latest) { setDrawer(null); roomObject.choose({ kind: place === "board" ? "board" : "published", id: latest.id }); }
                    else toggleDrawer("roster");
                  }
                  if (place === "greenhouse" && canAdd && !entry && !welcome && !edited && !building) {
                    setGreenhouse(true);
                  }
                }}
                onArrival={(id) => setPreviewingArrival((current) => current === id ? null : current)}
                onSeats={setSeats}
                onAvailable={setAvailable}
              />
            </Suspense>
          </section>
        )}
        <div id="office-room-roster" className="real-office-roster"
          data-directory-open={directoryVisible || undefined}
          aria-busy={status === "loading"} onKeyDown={(event) => {
            if (hasScene && directoryVisible && event.key === "Escape" && !event.defaultPrevented) closeDrawer();
          }}>
          {available === false ? (
            <p className="real-office-notice" role="status">
              {t("failed")}
            </p>
          ) : (
            reducedMotion && view !== "list" && view !== "scene" &&
            <p className="real-office-notice">{rt("reduced")}</p>
          )}
          {status !== "ready" && (
            <div className="real-office-notice" role="status">
              {t(status)}
              {status === "retrying" && (
                <button
                  type="button"
                  onClick={() => {
                    onAccessRetry?.();
                    void reader.refresh();
                  }}
                >
                  {rt("retry")}
                </button>
              )}
            </div>
          )}
          {verified && !workKnown && (
            <p className="real-office-notice" role="status">
              {rt("workPending")}
            </p>
          )}
          {canRequest && (!showScene || !available) && <button type="button" data-office-reception-request onClick={() => openReception(false)}>{rt("requestAtReception")}</button>}
          {staff && (
            <RealRoomPeople
              report={report && report.employee === current?.agentId
                ? scene.reports?.find(r => r.employee === report.employee && r.key === report.key) : undefined}
              clearReport={() => setReport(undefined)}
              roomId={roomId}
              staff={staff}
              selectedId={
                roomObject.selected ? null : (current?.agentId ?? null)
              }
              seats={showScene && available ? seats : null}
              workKnown={workKnown}
              verified={verified}
              panelHidden={!!edited || (!!entry && canAdd) || !!welcomed || greenhouse || building}
              canRequest={canRequest}
              directoryVisible={directoryVisible}
              onSelect={choose}
              onClose={closePanel}
              onEdit={(id) => {
                if (!readOnly && verified) { captureAction(); edit(id); }
              }}
              onRequest={({ agentId }) => {
                if (canRequest) {
                  setNewsCollapsed(true);
                  setDrawer(null);
                  select(null);
                  setConsoleTarget({ kind: "agent", id: agentId });
                }
              }}
              onDecide={!readOnly ? openDecision : undefined}
            />
          )}
          {staff && roomObject.projection && (
            <RealRoomCollaboration
              collaboration={roomObject.projection}
              employees={staff.employees}
              directoryVisible={directoryVisible}
              verified={roomObject.ready}
              selected={roomObject.selected}
              onSelect={roomObject.choose}
              onClose={roomObject.close}
              onOpen={roomObject.open}
              onLoadMore={() => reader.loadMoreApprovals()}
              onDecideApproval={!readOnly && verified ? (id) => { openSceneApproval({ id }); } : undefined}
              opening={roomObject.opening}
              openError={roomObject.openError}
            />
          )}
        </div>
      </div>
      {edited && !readOnly && (
        <Suspense>
          <AppearanceEditor
            roomId={roomId}
            agentId={edited.agentId}
            name={edited.name}
            initial={edited.record}
            verified={verified}
            showPreview={useScene}
            sidePanel
            onDenied={() => {
              edit(null);
              reader.deny();
            }}
            onSaved={(record) => {
              reader.saved(record);
              edit(null);
            }}
            onClose={() => edit(null)}
          />
        </Suspense>
      )}
      {staff && <RoomNews activity={verified ? state.activity : undefined} collapsed={newsCollapsed}
        toggle={() => { setNewsCollapsed(!newsCollapsed); if (newsCollapsed) setDrawer(null); }}
        hidden={panelOpen || menuVisible || (hasScene && directoryVisible)} />}
      {!denied && <RoomConsole roomId={roomId} authors={staff?.authors ?? []} activity={verified ? state.activity : undefined}
        onRequestFailed={() => camera.current?.requestFailed()}
        target={consoleTarget} onTargetUsed={() => setConsoleTarget(null)} canPost={canPost} canRequest={canRequest} connected={verified}
        hidden={!staff || !!(edited || entry || welcomed || greenhouse || building)} loadOlder={reader.loadOlder} />}
      {deciding && decisionAllowed && <WorkDecision key={deciding.assignmentId + "/" + deciding.kind + "/" + (deciding.waitId ?? "")}
        look={decisionRow?.assignee.kind === "agent" ? scene.employees.find((person) => person.id === decisionRow.assignee.id)?.appearance : undefined}
        roomId={roomId} target={deciding} onClose={() => decideWork(null)} onChanged={() => void reader.refresh()}
        onResolved={(kind) => {
          if (decisionRow?.assignee.kind === "agent" && decisionRow.assignee.id && deciding)
            camera.current?.respond(decisionRow.assignee.id, deciding.assignmentId, kind);
        }}
        onApprovalConfirmed={(id) => setConfirmedApprovals((ids) => ids.includes(id) ? ids : [...ids, id])} />}
      {greenhouse && canAdd && !edited && !entry && !welcome && !building &&
        <section className="office-side-panel office-paper" data-office-panel="greenhouse" aria-label={t("visits.greenhouse")}
          onKeyDown={(event) => { if (event.key === "Escape") setGreenhouse(false); }}>
          <header className="office-paper-heading">
            <h2>{t("visits.greenhouse")}</h2>
            <button type="button" aria-label={t("realRoomPeople.close")} onClick={() => setGreenhouse(false)}>×</button>
          </header>
          <div className="office-paper-body">
            {canBuild && <button type="button" onClick={openBuilder}>{rt("greenhouseBuilder")}</button>}
            <button autoFocus type="button" onClick={openInvitation}>{rt("addExisting")}</button>
          </div>
        </section>}
      {building && canAdd && <OfficeGreenhouseBuilder roomId={roomId} canCreate={canBuild} close={() => {
        setBuilding(false);
        requestAnimationFrame(() => menuButton.current?.focus());
      }} onJoined={(arrival) => {
        if (arrival) { joined(arrival); return; }
        setBuilding(false);
        void reader.refresh();
        requestAnimationFrame(() => menuButton.current?.focus());
      }} onCreationDenied={() => void creationAccess.refetch()} />}
      {joining?.kind === "greenhouse" && !entry && <p className="office-greenhouse-status" role="status">{rt("creationJoining")}</p>}
      {entry && !denied && <StaffEntry roomId={roomId} created={entry.created} members={members} authorized={canAdd} waiting={!!joining}
        close={closeEntry} onInvited={(arrival) => {
          if (!arrival) { closeEntry(); void reader.refresh(); return; }
          joined(arrival);
        }} />}
      {welcomed && verified && <section className="office-side-panel office-paper" data-office-panel="new-employee" aria-label={rt("welcomeNew", { name: welcomed.name })}>
        <header className="office-paper-heading"><h2>{rt("welcomeNew", { name: welcomed.name })}</h2></header>
        <div className="office-paper-actions">
          <button type="button" onClick={() => setWelcome(null)}>{rt("decorateLater")}</button>
          {welcomed.record.can_edit && !readOnly && <button type="button" className="office-primary" onClick={() => {
            choose(welcomed.agentId);
            edit(welcomed.agentId);
            setWelcome(null);
          }}>{rt("decorateNow")}</button>}
        </div>
      </section>}
    </main>
  );
}
export default function RoomRoster(props: RoomProps) {
  return <RoomOffice key={props.identityKey + "/" + props.roomId} {...props} />;
}
