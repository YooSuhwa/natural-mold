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
import { dayparts, type Daypart } from "./scene/daypart";
import "./real-room.css";

const RealRoomCanvas = lazy(() => import("./real-room-canvas"));
const AppearanceEditor = lazy(() => import("./appearance-editor"));
const reduced = window.matchMedia("(prefers-reduced-motion: reduce)");
function subscribeMotion(listener: () => void) {
  reduced.addEventListener("change", listener);
  return () => reduced.removeEventListener("change", listener);
}
interface RoomProps {
  roomId: string;
  identityKey: string;
  archived?: boolean;
  accessSuspended?: boolean;
  onAccessRetry?: () => void;
}
function viewLink(list: boolean) {
  const url = new URL(location.href);
  if (list) url.searchParams.set("view", "list");
  else url.searchParams.delete("view");
  return url.pathname + url.search + url.hash;
}

function RoomOffice({
  roomId,
  identityKey,
  archived,
  accessSuspended = false,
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
  const { staff, workKnown, deliveries, endings } = state;
  const status = accessSuspended ? "retrying" : state.status;
  const [selected, select] = useState<string | null>(() => {
    const prior = history.state?.officeSelection;
    return prior?.scope === scope && typeof prior.id === "string"
      ? prior.id
      : null;
  });
  const [editing, edit] = useState<string | null>(null);
  const [seats, setSeats] = useState<readonly (string | null)[] | null>(null);
  const [available, setAvailable] = useState<boolean | null>(null);
  const [daypart, setDaypart] = useState<Daypart | null>(null);
  const [weather, setWeather] = useState<Weather>("clear");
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
  const listOnly = new URLSearchParams(location.search).get("view") === "list";
  const denied = status === "denied" || status === "error";
  const useScene =
    !denied && !listOnly && !reducedMotion && available !== false;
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
  const manages = [
    "can_edit_room",
    "can_manage_agents",
    "can_archive",
    "can_delete",
  ].some((permission) => permissions.some((item) => item === permission));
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
      rosterPending,
      replacingRoster: !accessSuspended && !departed && state.replacingRoster,
      synchronized: verified && workKnown,
      collaboration: roomObject.projection,
      activeAssignmentIds: active
        .filter(
          (row) =>
            row.assignee.kind === "agent" &&
            row.assignee.id &&
            visible.has(row.assignee.id),
        )
        .map((row) => row.assignment_id),
    };
  }, [staff, verified, workKnown, rosterPending, roomObject.projection, accessSuspended, departed, state.replacingRoster]);

  useLayoutEffect(() => {
    // The reader clears its projection on pagehide. Keep this entry's selection
    // until a fresh roster confirms the employee after browser Back.
    const hide = () => {
      returning.current = true;
      resuming.current = false;
      opener.current = null;
      // BFCache freezes a mounted document. Release its GPU resources before
      // it freezes, and keep the personal projection off the cached screen.
      flushSync(() => {
        setDeparted(true);
        setSeats(null);
        setAvailable(null);
        edit(null);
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
    if (staff) setOpened(true);
    if (departed && !resuming.current) return;
    if (editing && (!edited || readOnly)) edit(null);
    if (!current) opener.current = null;
    if (returning.current && !staff && status === "loading") return;
    returning.current = false;
    if (state.replacingRoster && !staff) {
      // Keep only the selection ID in this scoped component. All displayed
      // data, the editor and the detached opener belong to the old projection.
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
    // On history restoration the access boundary can remain hidden until its
    // own room permission check finishes, after the reader has supplied staff.
    const observer = new ResizeObserver(() => {
      if (heading.getClientRects().length && !heading.closest("[inert]")) {
        heading.focus();
        observer.disconnect();
      }
    });
    observer.observe(heading);
    return () => observer.disconnect();
  }, [current?.agentId, roomObject.selected, departed]);

  function choose(id: string, button?: HTMLElement) {
    if (!staff?.employees.some((employee) => employee.agentId === id)) return;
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

  if (departed) return <main className="real-office" aria-busy="true" />;
  return (
    <main ref={root} className="real-office" data-office-room-status={status}>
      <header className="real-office-header">
        <div className="real-office-heading">
          {!denied && staff && (
            <p>
              {t("title")}
              {readOnly ? ` · ${rt(archived ? "archived" : "readOnly")}` : ""}
            </p>
          )}
          <h1>{denied ? t("title") : name}</h1>
        </div>
        <div className="real-office-links">
          <a href="/office/rooms">{rt("change")}</a>
          {verified && staff && (
            <a href={`/projects/${roomId}`}>
              {rt(manages ? "manage" : "roomDetails")}
            </a>
          )}
          {!denied && !reducedMotion && available !== false && (
            <a href={viewLink(!listOnly)}>
              {rt(listOnly ? "showScene" : "showList")}
            </a>
          )}
        </div>
      </header>
      <div
        className={
          showScene ? "real-office-body" : "real-office-body list-only"
        }
      >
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
                deliveries={deliveries}
                endings={endings}
                daypart={daypart}
                weather={weather}
                dispatcherLabel={t("dispatcher")}
                label={t("scene")}
                onSelect={choose}
                onSelectObject={roomObject.choose}
                onSeats={setSeats}
                onAvailable={setAvailable}
              />
            </Suspense>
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
                      camera.current?.home();
                    }}
                  >
                    {t("home")}
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      select(null);
                      camera.current?.restore();
                    }}
                  >
                    {t("back")}
                  </button>
                  {(["reception", "board", "approvals", "shelf"] as const).map(
                    (place) => (
                      <button
                        type="button"
                        key={place}
                        onClick={() => {
                          select(null);
                          camera.current?.focusLocation(place);
                        }}
                      >
                        {t(
                          place === "approvals"
                            ? "collaboration.viewApprovals"
                            : place === "shelf"
                              ? "collaboration.viewShelf"
                              : place,
                        )}
                      </button>
                    ),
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
                    {(["clear", "rain"] as const).map((value) => (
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
                </details>
              </>
            )}
          </section>
        )}
        <div className="real-office-roster" aria-busy={status === "loading"}>
          {available === false ? (
            <p className="real-office-notice" role="status">
              {t("failed")}
            </p>
          ) : (
            reducedMotion &&
            !listOnly && <p className="real-office-notice">{rt("reduced")}</p>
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
          {staff && (
            <RealRoomPeople
              roomId={roomId}
              staff={staff}
              selectedId={
                roomObject.selected ? null : (current?.agentId ?? null)
              }
              seats={showScene && available ? seats : null}
              workKnown={workKnown}
              verified={verified}
              onSelect={choose}
              onClose={closePanel}
              onEdit={(id) => {
                if (!readOnly && verified) edit(id);
              }}
            />
          )}
          {staff && roomObject.projection && (
            <RealRoomCollaboration
              collaboration={roomObject.projection}
              employees={staff.employees}
              verified={roomObject.ready}
              selected={roomObject.selected}
              onSelect={roomObject.choose}
              onClose={roomObject.close}
              onOpen={roomObject.open}
              onLoadMore={() => reader.loadMoreApprovals()}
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
    </main>
  );
}
export default function RoomRoster(props: RoomProps) {
  return <RoomOffice key={props.identityKey + "/" + props.roomId} {...props} />;
}
