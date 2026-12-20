import type { Appearance, Expression } from "@moldy/room-client/appearance";
import { useEffect, useRef, useState } from "react";
import { createStage, type MoldyStage } from "./characters/moldy";
import { reflectedInterior } from "./scene/finishes";
import { ModelKit } from "./scene/model";

interface PreviewProps {
  agentId: string;
  appearance: Appearance;
  expression: Expression;
  label: string;
  errorLabel: string;
}

export default function AppearancePreview({
  agentId,
  appearance,
  expression,
  label,
  errorLabel,
}: PreviewProps) {
  const preview = useRef<MoldyStage | null>(null);
  const host = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!host.current) return;
    const canvas = document.createElement("canvas");
    host.current.append(canvas);
    const kit = new ModelKit();
    const environment = reflectedInterior();
    function release() {
      kit.dispose();
      environment.dispose();
      canvas.remove();
    }
    try {
      const stage = createStage("editor", canvas, {
        kit,
        environment,
        onContextLoss: setFailed,
      });
      stage.show(agentId);
      preview.current = stage;
      setFailed(false);
      return () => {
        preview.current = null;
        stage.dispose();
        release();
      };
    } catch {
      release();
      setFailed(true);
    }
  }, [agentId]);
  useEffect(() => preview.current?.setAppearance(appearance), [appearance, agentId]);
  useEffect(() => preview.current?.setExpression(expression), [expression, agentId]);
  return (
    <div
      className="appearance-preview"
      data-preview-agent={agentId}
      data-expression={expression}
      data-shape={appearance.shape}
    >
      <div
        ref={host}
        role="img"
        aria-label={label}
        aria-hidden={failed}
      />
      {failed && <p role="status">{errorLabel}</p>}
    </div>
  );
}
