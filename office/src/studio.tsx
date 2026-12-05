import { useEffect, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { mountOffice, staff } from "./scene/view";

export default function Studio() {
  const t = useTranslations();
  const canvas = useRef<HTMLCanvasElement>(null);
  const office = useRef<ReturnType<typeof mountOffice> | null>(null);
  const [ready, setReady] = useState(false);
  const [night, setNight] = useState(false);
  const [selected, select] = useState("");
  const [failed, setFailed] = useState(false);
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
    <main>
      <header>
        <h1>{t("title")}</h1>
        <span>{t("studio")}</span>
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
          <button
            aria-pressed={night}
            onClick={() => {
              office.current?.night(!night);
              setNight(!night);
            }}
          >
            {t("night")}
          </button>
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
      </aside>
    </main>
  );
}
