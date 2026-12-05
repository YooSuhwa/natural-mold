import { useEffect, useRef, useState } from "react";
import { useTranslations } from "use-intl";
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
    const split = id.lastIndexOf("-");
    return t("place_" + id.slice(0, split).replace("-", "_"), {
      n: Number(id.slice(split + 1)) + 1,
    });
  }
  function focus(id: string) {
    select(id);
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
        <h2>{t("people")}</h2>
        {staff.map((id, i) => (
          <button
            key={id}
            onClick={() => focus(id)}
            disabled={!ready && !failed}
            aria-pressed={selected === id}
          >
            {t("person", { n: i + 1 })}
          </button>
        ))}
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
                    {t("person", { n: i + 1 })} · {placeName(p.occupied)} →{" "}
                    {placeName(p.target)} ·{" "}
                    {t(p.yielding ? "yielding" : p.phase)}
                  </li>
                ))}
              </ul>
            )}
          </fieldset>
        </details>
        <details
          className="traffic-panel water-trial"
          onToggle={(e) => setWaterOpen(e.currentTarget.open)}
        >
          <summary>{t("waterTrial")}</summary>
          <fieldset disabled={!ready}>
            <label>
              {t("employee")}{" "}
              <select
                value={employee}
                onChange={(e) => setEmployee(Number(e.target.value))}
              >
                {staff.map((id, i) => (
                  <option key={id} value={i}>
                    {t("person", { n: i + 1 })}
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
              {water?.owner != null &&
                " · " + t("person", { n: water.owner + 1 })}
            </output>
          </fieldset>
        </details>
      </aside>
    </main>
  );
}
