import type { Appearance, Expression } from "@moldy/room-client/appearance";
import { useEffect, useRef, useState } from "react";
import * as T from "three";
import { createEmployee } from "./characters/moldy/model";
import { bodyDimensions } from "./characters/moldy/shape";
import { reflectedInterior } from "./scene/finishes";
import { ModelKit } from "./scene/model";

interface PreviewProps {
  agentId: string;
  appearance: Appearance;
  expression: Expression;
  label: string;
  errorLabel: string;
}

function mountPreview(
  canvas: HTMLCanvasElement,
  agentId: string,
  onContextLoss: (lost: boolean) => void,
) {
  const renderer = new T.WebGLRenderer({
    canvas,
    antialias: true,
    alpha: true,
  });
  renderer.setClearColor(0x000000, 0);
  renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
  renderer.toneMapping = T.ACESFilmicToneMapping;
  renderer.toneMappingExposure = 1.05;
  renderer.shadowMap.enabled = true;
  renderer.shadowMap.type = T.VSMShadowMap;

  const scene = new T.Scene();
  const kit = new ModelKit();
  const stage = kit.group(scene);
  const reflection = reflectedInterior();
  scene.environment = reflection;
  scene.environmentIntensity = 0.45;

  const key = new T.DirectionalLight(0xfff4de, 2.6);
  key.position.set(-2.2, 4, 3.5);
  key.castShadow = true;
  key.shadow.mapSize.set(512, 512);
  Object.assign(key.shadow.camera, {
    left: -2,
    right: 2,
    top: 2.4,
    bottom: -2,
    near: 0.2,
    far: 10,
  });
  key.shadow.camera.updateProjectionMatrix();
  key.shadow.bias = -0.001;
  key.shadow.normalBias = 0.014;
  key.shadow.radius = 4;
  const rim = new T.DirectionalLight(0xf7e6c6, 1.4);
  rim.position.set(2, 3, -2);
  scene.add(new T.HemisphereLight(0xfff7e7, 0xd5ba99, 1.45), key, rim);

  kit.cylinder(stage, "#bb9671", 1.12, 1.07, 0.09, 0, -0.105, 0);
  kit.cylinder(stage, "#e7cbaa", 1.14, 1.14, 0.075, 0, -0.038, 0);
  const actor = createEmployee(kit, stage, agentId);
  const camera = new T.OrthographicCamera(-1, 1, 1, -1, 0.1, 20);
  camera.position.set(0.85, 1.86, 4.2);
  camera.lookAt(0, 1.07, 0);
  // A fixed scale makes the difference between the four bodies visible as you edit.
  function resize() {
    const { width, height } = canvas.getBoundingClientRect();
    if (!width || !height) return;
    const aspect = width / height;
    const halfHeight = Math.max(1.52, 1.3 / aspect);
    camera.left = -halfHeight * aspect;
    camera.right = halfHeight * aspect;
    camera.top = halfHeight;
    camera.bottom = -halfHeight;
    camera.updateProjectionMatrix();
    renderer.setSize(width, height, false);
    draw(performance.now());
  }

  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  let lost = false;
  function draw(milliseconds: number) {
    if (lost || document.hidden) return;
    actor.update(motion.matches ? 0.5 : milliseconds / 1000);
    renderer.render(scene, camera);
  }
  function schedule() {
    const animate = !lost && !document.hidden && !motion.matches;
    renderer.setAnimationLoop(animate ? draw : null);
    draw(performance.now());
  }
  function onLost(event: Event) {
    event.preventDefault();
    lost = true;
    renderer.setAnimationLoop(null);
    onContextLoss(true);
  }
  function onRestored() {
    lost = false;
    onContextLoss(false);
    resize();
    schedule();
  }
  canvas.addEventListener("webglcontextlost", onLost);
  canvas.addEventListener("webglcontextrestored", onRestored);
  const observer = new ResizeObserver(resize);
  observer.observe(canvas);
  document.addEventListener("visibilitychange", schedule);
  motion.addEventListener("change", schedule);
  resize();
  schedule();

  return {
    look(appearance: Appearance) {
      const { widthScale, heightScale } = bodyDimensions(appearance.shape);
      actor.root.scale.set(widthScale, heightScale, widthScale);
      actor.setAppearance(appearance);
      draw(performance.now());
    },
    express(expression: Expression) {
      actor.setExpression(expression);
      draw(performance.now());
    },
    dispose() {
      observer.disconnect();
      document.removeEventListener("visibilitychange", schedule);
      motion.removeEventListener("change", schedule);
      canvas.removeEventListener("webglcontextlost", onLost);
      canvas.removeEventListener("webglcontextrestored", onRestored);
      renderer.setAnimationLoop(null);
      actor.dispose();
      kit.dispose();
      key.shadow.dispose();
      reflection.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
}

export default function AppearancePreview({
  agentId,
  appearance,
  expression,
  label,
  errorLabel,
}: PreviewProps) {
  const preview = useRef<ReturnType<typeof mountPreview> | null>(null);
  const host = useRef<HTMLDivElement>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (!host.current) return;
    // Disposing a renderer loses its WebGL context, including on an effect replay.
    const canvas = document.createElement("canvas");
    host.current.append(canvas);
    try {
      const stage = mountPreview(canvas, agentId, setFailed);
      preview.current = stage;
      setFailed(false);
      return () => {
        preview.current = null;
        stage.dispose();
        canvas.remove();
      };
    } catch {
      canvas.remove();
      setFailed(true);
    }
  }, [agentId]);
  useEffect(() => preview.current?.look(appearance), [appearance, agentId]);
  useEffect(() => preview.current?.express(expression), [expression, agentId]);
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
