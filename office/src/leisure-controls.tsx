import { useEffect, useState } from "react";
import { useTranslations } from "use-intl";
import { leisureKeys, pairKeys, type LeisureKey } from "./scene/leisure";
import { staff, type mountOffice } from "./scene/view";

type Scene = ReturnType<typeof mountOffice>;

export function LeisureControls({
  office,
  names,
  verified,
  onResync,
}: {
  office: Scene;
  names: (string | null)[];
  verified: boolean;
  onResync(): void;
}) {
  const t = useTranslations();
  const [open, setOpen] = useState(false);
  const [actor, setActor] = useState(0);
  const [second, setSecond] = useState(1);
  const [key, setKey] = useState<LeisureKey>("coffee");
  const [blocked, setBlocked] = useState(false);
  const [state, setState] = useState(office.leisureState);
  const employee = names[actor] ? actor : names.findIndex(Boolean);
  const partner =
    second !== employee && names[second]
      ? second
      : names.findIndex((name, i) => name && i !== employee);
  const paired = (pairKeys as readonly LeisureKey[]).includes(key);
  useEffect(() => {
    if (!open) return;
    const sample = () => setState(office.leisureState());
    sample();
    const timer = window.setInterval(sample, 160);
    return () => window.clearInterval(timer);
  }, [office, open]);
  const refresh = () => setState(office.leisureState());
  const active = state.runs.find((run) => run.actors.includes(employee));
  const work = state.work[employee] ?? "unknown";
  return (
    <details
      className="traffic-panel leisure-trial"
      data-leisure-panel
      onToggle={(e) => setOpen(e.currentTarget.open)}
    >
      <summary>{t("leisure.title")}</summary>
      {open && (
        <fieldset disabled={!verified || employee < 0}>
          <label>
            {t("employee")}{" "}
            <select
              data-leisure-employee
              value={employee}
              onChange={(e) => {
                setActor(Number(e.currentTarget.value));
                setBlocked(false);
              }}
            >
              {names.map(
                (name, i) =>
                  name && (
                    <option key={i} value={i}>
                      {name}
                    </option>
                  ),
              )}
            </select>
          </label>
          {(["idle", "busy", "unknown"] as const).map((next) => (
            <button
              key={next}
              data-leisure-work={next}
              onClick={() => {
                office.updateWork(staff[employee], next);
                setBlocked(false);
                refresh();
              }}
            >
              {t("setWork_" + next)}
            </button>
          ))}
          <label>
            {t("leisure.activity")}{" "}
            <select
              data-leisure-recipe
              value={key}
              onChange={(e) => {
                const next = leisureKeys.find(
                  (item) => item === e.currentTarget.value,
                );
                if (next) setKey(next);
                setBlocked(false);
              }}
            >
              {leisureKeys.map((item) => (
                <option key={item} value={item}>
                  {t("leisure.names." + item)}
                </option>
              ))}
            </select>
          </label>
          {paired && (
            <label>
              {t("leisure.partner")}{" "}
              <select
                data-leisure-partner
                value={partner}
                onChange={(e) => {
                  setSecond(Number(e.currentTarget.value));
                  setBlocked(false);
                }}
              >
                {names.map(
                  (name, i) =>
                    name &&
                    employee !== i && (
                      <option key={i} value={i}>
                        {name}
                      </option>
                    ),
                )}
              </select>
            </label>
          )}
          <button
            data-leisure-start
            disabled={
              work !== "idle" ||
              !!active ||
              (paired && state.work[partner] !== "idle")
            }
            onClick={() => {
              setBlocked(
                !office.requestLeisure(
                  staff[employee],
                  key,
                  paired ? staff[partner] : undefined,
                ),
              );
              refresh();
            }}
          >
            {t("leisure.start")}
          </button>
          <label>
            <input
              type="checkbox"
              data-leisure-auto
              checked={state.automatic}
              onChange={(e) => {
                office.setLeisureAutomatic(e.currentTarget.checked);
                refresh();
              }}
            />{" "}
            {t("leisure.auto")}
          </label>
          <button
            data-leisure-resync
            onClick={() => {
              onResync();
              setBlocked(false);
              refresh();
            }}
          >
            {t("leisure.resync")}
          </button>
          <output data-leisure-state={JSON.stringify(state)}>
            {t("state_" + work)}
            {active &&
              " · " +
                t("leisure.names." + active.key) +
                " · " +
                t("leisure.phase." + active.phase)}
            {blocked && " · " + t("leisure.blocked")}
          </output>
        </fieldset>
      )}
    </details>
  );
}
