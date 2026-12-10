import { useEffect, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { measureScene } from "./scene/measure";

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
      for (const mode of ["mesh", "portrait"] as const) {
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
            : results.length === 2
              ? "measureDone"
              : "measureRunning",
          { mode: results.length === 0 ? "mesh" : "portrait" },
        )}
      </p>
      <div
        className="measure-stage"
        ref={host}
        hidden={failed || results.length === 2}
      />
      {(failed || results.length === 2) && results.length > 0 && (
        <pre>{JSON.stringify(results, null, 2)}</pre>
      )}
    </article>
  );
}
