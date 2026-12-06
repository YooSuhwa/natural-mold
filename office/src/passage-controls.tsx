import { useEffect, useState } from "react";
import { useTranslations } from "use-intl";
import type { mountOffice } from "./scene/view";

interface Props {
  office: ReturnType<typeof mountOffice>;
  employee: string;
}

export function PassageControls({ office, employee }: Props) {
  const t = useTranslations("visits");
  const [state, setState] = useState(() => office.doorState(employee));
  useEffect(() => {
    const timer = window.setInterval(
      () => setState(office.doorState(employee)),
      100,
    );
    return () => window.clearInterval(timer);
  }, [office, employee]);
  if (!state) return null;
  const location =
    state.place === "entrance" || state.place === "greenhouse"
      ? t(state.place)
      : state.place?.startsWith("desk-")
        ? t("desk")
        : "";
  return (
    <div className="passage-controls" role="group" aria-label={t("label")}>
      <button
        disabled={!state.canExit}
        onClick={() => office.visit(employee, "entrance")}
      >
        {t("goOutside")}
      </button>
      <button
        disabled={!state.canVisit}
        onClick={() => office.visit(employee, "greenhouse")}
      >
        {t("goGreenhouse")}
      </button>
      <button
        disabled={!state.canReturn}
        onClick={() => office.visit(employee, "desk")}
      >
        {t("return")}
      </button>
      <output
        data-door-employee={employee}
        data-entrance-open={state.entranceOpen}
        data-greenhouse-open={state.greenhouseOpen}
        data-x={state.x}
        data-z={state.z}
        data-moving={state.moving}
        data-place={state.place}
      >
        {state.moving ? t("moving") : location}
      </output>
    </div>
  );
}
