import {
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { useTranslations } from "use-intl";
import { defaultAppearance } from "@moldy/room-client/appearance";
import AppearanceEditor from "./appearance-editor";
import { StudioStaff } from "./studio-staff";
import { StudioRoomPicker } from "./studio-room-picker";
import { LeisureControls } from "./leisure-controls";
import { PassageControls } from "./passage-controls";
import { mountOffice, staff } from "./scene/view";
import type { Weather } from "./scene/window-rain";
import { dayparts, type Daypart } from "./scene/daypart";

export default function Studio() {
  const t = useTranslations();
  const canvas = useRef<HTMLCanvasElement>(null);
  const office = useRef<ReturnType<typeof mountOffice> | null>(null);
  const [ready, setReady] = useState(false);
  const [weather, selectWeather] = useState<Weather>("clear");
  const [daypart, selectDaypart] = useState<Daypart>("noon");
  const [selected, select] = useState("");
  const [roomId] = useState(() => {
    const value = new URLSearchParams(window.location.search).get("studioRoom");
    return value && /^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value)
      ? value
      : null;
  });
  const linked = useMemo(() => new StudioStaff(roomId, staff.length), [roomId]);
  const employees = useSyncExternalStore(linked.subscribe, linked.getSnapshot);
  useEffect(linked.open, [linked]);
  const [editing, edit] = useState<string | null>(null);
  const selectedIndex = staff.indexOf(selected);
  const current = employees.slots[selectedIndex];
  const applied = useRef(new Map<string, string>());
  useLayoutEffect(() => {
    if (!ready || !office.current) return;
    staff.forEach((slot, index) => {
      const agent = employees.slots[index];
      if (!agent) {
        if (applied.current.delete(slot))
          office.current?.resetEmployeeAppearance(slot);
        return;
      }
      const key = agent.id + ":" + agent.record.version;
      if (applied.current.get(slot) === key) return;
      office.current?.setEmployeeAppearance(
        slot,
        agent.record.appearance ?? defaultAppearance(agent.id),
      );
      applied.current.set(slot, key);
    });
  }, [ready, employees]);
  useEffect(() => {
    if (editing && (current?.id !== editing || !current.record.can_edit))
      edit(null);
  }, [editing, current]);
  const verified = !roomId || employees.status === "ready";
  const identities = useRef<(string | null)[]>([]);
  useLayoutEffect(() => {
    if (!ready || !roomId || !office.current) return;
    if (!verified) office.current.resyncLeisure();
    const slots = staff.map((_, i) => employees.slots[i]?.id ?? null);
    slots.forEach((id, i) => {
      if (identities.current[i] && identities.current[i] !== id)
        office.current?.updateWork(staff[i], "unknown");
    });
    identities.current = slots;
  }, [ready, verified, roomId, employees]);
  useEffect(() => {
    if (!editing || selectedIndex < 0 || !office.current) return;
    const scene = office.current;
    scene.setEmployeeEditing(staff[selectedIndex], true);
    return () => scene.setEmployeeEditing(staff[selectedIndex], false);
  }, [editing, selectedIndex]);
  function resyncLeisure() {
    office.current?.resyncLeisure();
    if (roomId) void linked.resync();
  }
  function employeeName(i: number) {
    return (
      employees.slots[i]?.name ??
      t(roomId ? "studioRoster.fixture" : "person", { n: i + 1 })
    );
  }
  const [failed, setFailed] = useState(false);
  const [debug, setDebug] = useState(false);
  const [places, setPlaces] = useState<
    ReturnType<ReturnType<typeof mountOffice>["trafficState"]>
  >([]);
  useEffect(() => {
    if (!debug) return;
    const timer = window.setInterval(
      () => setPlaces(office.current?.trafficState() ?? []),
      250,
    );
    return () => window.clearInterval(timer);
  }, [debug]);
  const [waterOpen, setWaterOpen] = useState(false);
  const [water, setWater] =
    useState<ReturnType<ReturnType<typeof mountOffice>["waterState"]>>();
  const [employee, setEmployee] = useState(0);
  useEffect(() => {
    if (!waterOpen) return;
    const sample = () => setWater(office.current?.waterState());
    sample();
    const timer = window.setInterval(sample, 100);
    return () => window.clearInterval(timer);
  }, [waterOpen]);
  function placeName(id?: string) {
    if (!id) return "—";
    if (id === "entrance" || id === "greenhouse") return t("visits." + id);
    if (id === "water" || id === "water-wait")
      return t(id === "water" ? "waterStation" : "waterWait");
    if (id.startsWith("leisure-")) {
      const key = id.slice(8).replace(/\d+$/, "");
      return t("leisure.places." + key);
    }
    const split = id.lastIndexOf("-");
    return t("place_" + id.slice(0, split).replace("-", "_"), {
      n: Number(id.slice(split + 1)) + 1,
    });
  }
  function focus(id: string) {
    select(id);
    edit(null);
    office.current?.focus(id);
  }
  useEffect(() => {
    if (!canvas.current) return;
    let active = true;
    const mode = new URLSearchParams(window.location.search).get("render");
    async function start() {
      const portrait =
        mode === "portrait" || mode === "compare"
          ? (await import("./characters/portrait/actor")).createPortrait
          : undefined;
      if (active && canvas.current) {
        office.current = mountOffice(
          canvas.current,
          focus,
          portrait,
          mode === "compare",
          t("dispatcher"),
          new URLSearchParams(window.location.search).get("pose"),
        );
        setReady(true);
      }
    }
    void start().catch((e) => {
      console.error(e);
      if (active) setFailed(true);
    });
    return () => {
      active = false;
      office.current?.dispose();
      office.current = null;
      applied.current.clear();
    };
  }, []);
  return (
    <main className="office-studio">
      <header>
        <h1>{t("title")}</h1>
        <div className="studio-period">
          <span>{t("studio")}</span>
          <div role="group" aria-label={t("dayparts.label")}>
            {dayparts.map((period) => (
              <button
                key={period}
                disabled={!ready}
                aria-label={
                  period === "night" ? t("night") : t("dayparts." + period)
                }
                aria-pressed={daypart === period}
                onClick={() => {
                  const next =
                    period === "night" && daypart === "night" ? "noon" : period;
                  office.current?.setDaypart(next);
                  selectDaypart(next);
                }}
              >
                {t("dayparts." + period)}
              </button>
            ))}
          </div>
          <div
            role="group"
            aria-label={t("weather.label")}
            className="weather-controls"
          >
            {(["clear", "rain"] as const).map((condition) => (
              <button
                key={condition}
                disabled={!ready}
                aria-pressed={weather === condition}
                onClick={() => {
                  office.current?.setWeather(condition);
                  selectWeather(condition);
                }}
              >
                {t("weather." + condition)}
              </button>
            ))}
          </div>
        </div>
      </header>
      <section aria-label={t("scene")} aria-busy={!ready && !failed}>
        <canvas ref={canvas} aria-label={t("scene")} />
        {failed && <p role="status">{t("failed")}</p>}
        <nav aria-label={t("scene")} inert={!ready}>
          <button
            onClick={() => {
              office.current?.home();
              select("");
            }}
          >
            {t("home")}
          </button>
          <button onClick={() => office.current?.reception()}>
            {t("reception")}
          </button>
          <button onClick={() => office.current?.board()}>{t("board")}</button>
          <button onClick={() => office.current?.restore()}>{t("back")}</button>
          {(
            [
              ["left", "↶", -0.3, 1],
              ["right", "↷", 0.3, 1],
              ["in", "＋", 0, 0.78],
              ["out", "−", 0, 1.28],
            ] as const
          ).map(([key, label, angle, scale]) => (
            <button
              key={key}
              aria-label={t(key)}
              onClick={() => office.current?.orbit(angle, scale)}
            >
              {label}
            </button>
          ))}
        </nav>
      </section>
      <aside>
        <StudioRoomPicker linked={!!roomId} />
        {roomId && employees.status !== "ready" && (
          <p role="status">
            {t("studioRoster." + employees.status)}
            {employees.status !== "loading" && (
              <button onClick={() => void linked.refresh()}>
                {t("studioRoster.retry")}
              </button>
            )}
          </p>
        )}
        {roomId &&
          employees.status === "ready" &&
          employees.roster.length === 0 && <p>{t("studioRoster.empty")}</p>}
        <h2>{t("people")}</h2>
        {staff.map((id, i) => (
          <button
            key={id}
            onClick={() => focus(id)}
            disabled={!ready && !failed}
            aria-pressed={selected === id}
          >
            {employeeName(i)}
          </button>
        ))}
        {roomId &&
          selectedIndex >= 0 &&
          employees.roster.length > staff.length && (
            <label>
              {t("studioRoster.replaceSlot")}{" "}
              <select
                disabled={employees.status !== "ready"}
                value={current?.id ?? ""}
                onChange={(event) => {
                  edit(null);
                  linked.replaceSlot(selectedIndex, event.currentTarget.value);
                }}
              >
                {employees.roster.map((agent) => (
                  <option key={agent.id} value={agent.id}>
                    {agent.name}
                  </option>
                ))}
              </select>
            </label>
          )}
        {roomId && current?.record.can_edit && (
          <button
            disabled={employees.status !== "ready"}
            onClick={() => edit(current.id)}
          >
            {t("studioRoster.wardrobe")}
          </button>
        )}
        {roomId && current?.record.can_edit && editing === current.id && (
          <AppearanceEditor
            key={roomId + current.id}
            roomId={roomId}
            agentId={current.id}
            name={current.name}
            initial={current.record}
            verified={employees.status === "ready"}
            onClose={() => edit(null)}
            onDenied={() => {
              edit(null);
              linked.deny();
              void linked.refresh();
            }}
            onSaved={(record) => {
              linked.saved(record);
              edit(null);
            }}
          />
        )}
        {selected && office.current && (
          <PassageControls
            key={selected}
            employee={selected}
            office={office.current}
          />
        )}
        <details className="traffic-panel">
          <summary>{t("movement")}</summary>
          <fieldset disabled={!ready}>
            {(["meeting", "approval", "desks"] as const).map((at) => (
              <button key={at} onClick={() => office.current?.gather(at)}>
                {t("gather_" + at)}
              </button>
            ))}
            <button onClick={() => office.current?.release()}>
              {t("release")}
            </button>
            <button
              aria-pressed={debug}
              onClick={() => {
                office.current?.debug(!debug);
                setDebug(!debug);
              }}
            >
              {t("debug")}
            </button>
            {debug && (
              <ul>
                {places.map((p, i) => (
                  <li
                    key={p.id}
                    data-place={p.occupied}
                    data-phase={p.phase}
                    data-target={p.target}
                  >
                    {employeeName(i)} · {placeName(p.occupied)} →{" "}
                    {placeName(p.target)} ·{" "}
                    {t(p.yielding ? "yielding" : p.phase)}
                  </li>
                ))}
              </ul>
            )}
          </fieldset>
        </details>
        {ready && office.current && (
          <LeisureControls
            office={office.current}
            names={staff.map((_, i) =>
              !roomId || employees.slots[i] ? employeeName(i) : null,
            )}
            verified={verified}
            onResync={resyncLeisure}
          />
        )}
        <details
          className="traffic-panel water-trial"
          onToggle={(e) => setWaterOpen(e.currentTarget.open)}
        >
          <summary>{t("waterTrial")}</summary>
          <fieldset disabled={!ready || !verified}>
            <label>
              {t("employee")}{" "}
              <select
                value={employee}
                onChange={(e) => setEmployee(Number(e.target.value))}
              >
                {staff.map((id, i) => (
                  <option key={id} value={i}>
                    {employeeName(i)}
                  </option>
                ))}
              </select>
            </label>
            {(["idle", "busy", "unknown"] as const).map((s) => (
              <button
                key={s}
                onClick={() => office.current?.updateWork(staff[employee], s)}
              >
                {t("setWork_" + s)}
              </button>
            ))}
            <button
              disabled={water?.work[employee] !== "idle"}
              onClick={() => office.current?.waterBreak(staff[employee])}
            >
              {t("waterRequest")}
            </button>
            <button onClick={() => office.current?.dispenser(false)}>
              {t("waterFront")}
            </button>
            <button onClick={() => office.current?.dispenser(true)}>
              {t("waterSide")}
            </button>
            <output
              data-work={water?.work[employee]}
              data-owner={water?.owner ?? ""}
              data-phase={water?.phase}
              data-cup={!!water?.props?.cup}
              data-stream={!!water?.props?.stream}
            >
              {t("state_" + (water?.work[employee] ?? "unknown"))} ·{" "}
              {t("water_" + (water?.phase ?? "off"))}
              {water?.owner != null && " · " + employeeName(water.owner)}
            </output>
          </fieldset>
        </details>
      </aside>
    </main>
  );
}
