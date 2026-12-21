import { useEffect, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { measureScene, type MeasureMode } from "./scene/measure";

const MODES: readonly MeasureMode[] = ["mesh", "props-office", "props", "young", "habits"];

export default function Measurement() {
  const t = useTranslations();
  const host = useRef<HTMLDivElement>(null);
  const [results, setResults] = useState<
    Awaited<ReturnType<typeof measureScene>>[]
  >([]);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const container = host.current!;
    const controller = new AbortController();
    async function run() {
      for (const mode of MODES) {
        const canvas = document.createElement("canvas");
        container.replaceChildren(canvas);
        const result = await measureScene(
          canvas,
          mode,
          controller.signal,
          t("dispatcher"),
        );
        if (controller.signal.aborted) return;
        setResults((previous) => [...previous, result]);
      }
      container.replaceChildren();
    }
    void run().catch(() => {
      if (!controller.signal.aborted) setFailed(true);
    });
    return () => controller.abort();
  }, []);
  return (
    <article className="measurement">
      <h1>{t("measureTitle")}</h1>
      <p role="status">
        {t(
          failed
            ? "measureFailed"
            : results.length === MODES.length
              ? "measureDone"
              : "measureRunning",
          { mode: MODES[Math.min(results.length, MODES.length - 1)].replaceAll("-", "_") },
        )}
      </p>
      <div
        className="measure-stage"
        ref={host}
        hidden={failed || results.length === MODES.length}
      />
      {(failed || results.length === MODES.length) && results.length > 0 && (
        <pre>{JSON.stringify(results, null, 2)}</pre>
      )}
    </article>
  );
}
