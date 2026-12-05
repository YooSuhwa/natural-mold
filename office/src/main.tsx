import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { IntlProvider, useTranslations } from "use-intl";
import { mountOffice, staff } from "./scene/view";
import ko from "./messages/ko.json";
import en from "./messages/en.json";
import "./style.css";

function Studio() {
  const t = useTranslations();
  const canvas = useRef<HTMLCanvasElement>(null);
  const office = useRef<ReturnType<typeof mountOffice> | null>(null);
  const [night, setNight] = useState(false);
  const [selected, select] = useState("");
  const [failed, setFailed] = useState(false);
  function focus(id: string) {
    select(id);
    office.current?.focus(id);
  }
  useEffect(() => {
    if (!canvas.current) return;
    try {
      office.current = mountOffice(canvas.current, focus);
    } catch (e) {
      console.error(e);
      setFailed(true);
    }
    return () => {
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
      <section aria-label={t("scene")}>
        <canvas ref={canvas} aria-label={t("scene")} />
        {failed && <p role="status">{t("failed")}</p>}
        <nav aria-label={t("scene")}>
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
            aria-pressed={selected === id}
          >
            {t("person", { n: i + 1 })}
          </button>
        ))}
      </aside>
    </main>
  );
}
const locale = navigator.language.startsWith("en") ? "en" : "ko";
document.documentElement.lang = locale;
createRoot(document.getElementById("root")!).render(
  <IntlProvider locale={locale} messages={locale === "ko" ? ko : en}>
    <Studio />
  </IntlProvider>,
);
