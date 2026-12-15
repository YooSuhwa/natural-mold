import { useEffect, useState } from "react";
import { useTranslations } from "use-intl";
import { onShift, validShift, type Shift } from "./scene/commute";

export function useOfficeHours(scope: string) {
  const key = "moldy.office.hours/" + scope;
  const [shift, setShift] = useState<Shift | null>(() => {
    try {
      const stored: unknown = JSON.parse(localStorage.getItem(key) ?? "null");
      return validShift(stored) ? stored : null;
    } catch { return null; }
  });
  const [working, setWorking] = useState(() => onShift(shift, new Date()));
  useEffect(() => {
    if (!shift) return;
    const update = () => setWorking(onShift(shift, new Date()));
    update();
    const timer = window.setInterval(update, 1000);
    document.addEventListener("visibilitychange", update);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", update);
    };
  }, [shift]);
  function save(next: Shift | null) {
    setShift(next);
    setWorking(onShift(next, new Date()));
    try {
      if (next) localStorage.setItem(key, JSON.stringify(next));
      else localStorage.removeItem(key);
    } catch { /* Keep the schedule in memory if local storage is unavailable. */ }
  }
  return { shift, working, save };
}

export function OfficeHours({ shift, working, save }: ReturnType<typeof useOfficeHours>) {
  const t = useTranslations("realRoom.hours");
  const [draft, setDraft] = useState(shift ?? { start: "09:00", end: "18:00" });
  return <details className="office-hours">
    <summary>{t("title")} · {t(!shift ? "always" : working ? "on" : "off")}</summary>
    <p>{t("help")}</p>
    <div>
      {(["start", "end"] as const).map(field => <label key={field}>
        {t(field)}
        <input type="time" value={draft[field]} onChange={event =>
          setDraft({ ...draft, [field]: event.target.value })}/>
      </label>)}
    </div>
    {!validShift(draft) && <p role="alert">{t("invalid")}</p>}
    <div>
      <button type="button" disabled={!validShift(draft)} onClick={() => save(draft)}>{t("apply")}</button>
      {shift && <button type="button" onClick={() => save(null)}>{t("disable")}</button>}
    </div>
    {shift && <p role="status">{t("schedule", { ...shift })}</p>}
  </details>;
}
