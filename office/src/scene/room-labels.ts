import {
  Box3,
  Mesh,
  Raycaster,
  Vector3,
  type Intersection,
  type Object3D,
  type PerspectiveCamera,
} from "three";
import { arrangeLabels, type LabelBox } from "./label-placement";
import "./room-labels.css";

interface EmployeeAnchor {
  id: string;
  name: string;
  root: Object3D;
}

interface Marker {
  root: Object3D;
  hand?: Object3D;
  crown?: Object3D;
  bubble: HTMLDivElement;
  appearance?: unknown;
  button: HTMLButtonElement;
  name: HTMLSpanElement;
  activity: HTMLSpanElement;
  decision: HTMLButtonElement;
  covered: boolean;
  x: number;
  y: number;
  face: LabelBox;
  width: number;
  height: number;
  depth: number;
}

function visible(object: Object3D | null): boolean {
  for (let current = object; current; current = current.parent)
    if (!current.visible) return false;
  return true;
}

function furniture(root: Object3D): Mesh[] {
  const meshes: Mesh[] = [];
  const size = new Vector3();
  const box = new Box3();
  root.updateWorldMatrix(true, true);
  root.traverse((object) => {
    if (!(object instanceof Mesh)) return;
    for (let ancestor = object.parent; ancestor; ancestor = ancestor.parent)
      if (typeof ancestor.userData.employeeId === "string") return;
    if (!["BoxGeometry", "RoundedBoxGeometry"].includes(object.geometry.type))
      return;
    const paints = Array.isArray(object.material)
      ? object.material
      : [object.material];
    if (paints.every((paint) => !paint.visible || paint.transparent)) return;
    if (!object.geometry.boundingBox) object.geometry.computeBoundingBox();
    box
      .copy(object.geometry.boundingBox!)
      .applyMatrix4(object.matrixWorld)
      .getSize(size);
    if (size.y >= 0.4 && Math.max(size.x, size.z) >= 0.6) meshes.push(object);
  });
  return meshes;
}

export function createRoomLabels(
  parent: HTMLElement,
  onSelect: (id: string) => void,
  onDecision?: (id: string, kind: "approval" | "question") => void,
) {
  const layer = document.createElement("div");
  layer.className = "office-room-labels";
  parent.appendChild(layer);
  const office = parent.closest(".real-office");
  const controls: LabelBox[] = [];
  const markers = new Map<string, Marker>();
  const position = new Vector3();
  const eye = new Vector3();
  const direction = new Vector3();
  const ray = new Raycaster();
  const hits: Intersection[] = [];
  let room: Object3D | null = null;
  let obstacles: Mesh[] = [];
  let lastOcclusion = -Infinity;
  let sizesChanged = true;
  const observer = new ResizeObserver(() => {
    sizesChanged = true;
  });
  observer.observe(layer);

  function updateEmployees(active: readonly EmployeeAnchor[]) {
    const ids = new Set(active.map((employee) => employee.id));
    for (const [id, marker] of markers) {
      if (!ids.has(id)) {
        observer.unobserve(marker.bubble);
        marker.bubble.remove();
        markers.delete(id);
      }
    }
    const nextRoom = active[0]?.root.parent ?? null;
    if (nextRoom !== room) {
      room = nextRoom;
      obstacles = room ? furniture(room) : [];
      lastOcclusion = -Infinity;
    }
    for (const { id, name, root } of active) {
      let marker = markers.get(id);
      if (!marker) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "office-room-label";
        button.dataset.officeAgentId = id;
        const bubble = document.createElement("div");
        bubble.className = "office-room-bubble";
        bubble.style.visibility = "hidden";
        const name = document.createElement("span");
        const activity = document.createElement("span");
        activity.className = "office-room-activity";
        activity.hidden = true;
        button.append(name, activity);
        const decision = document.createElement("button");
        decision.type = "button";
        decision.className = "office-room-decision-badge";
        decision.hidden = true;
        decision.addEventListener("click", () => {
          const kind = decision.dataset.officeWait;
          if (kind === "approval" || kind === "question") onDecision?.(id, kind);
        });
        let press: { x: number; y: number } | undefined;
        button.addEventListener("pointerdown", (event) => {
          press = event.isPrimary
            ? { x: event.clientX, y: event.clientY }
            : undefined;
        });
        button.addEventListener("pointermove", (event) => {
          if (
            press &&
            Math.hypot(event.clientX - press.x, event.clientY - press.y) > 5
          )
            press = undefined;
        });
        button.addEventListener("pointercancel", () => {
          press = undefined;
        });
        button.addEventListener("click", (event) => {
          if (
            markers.get(id)?.button === button &&
            bubble.style.visibility === "visible" &&
            (event.detail === 0 || press)
          )
            onSelect(id);
          press = undefined;
        });
        bubble.append(decision, button);
        layer.append(bubble);
        observer.observe(bubble);
        marker = {
          root,
          hand: root.getObjectByName("wardrobe-hand"),
          crown: root.getObjectByName("wardrobe-top"),
          bubble,
          button,
          name,
          activity,
          decision,
          covered: false,
          x: 0,
          y: 0,
          face: { left: 0, top: 0, width: 0, height: 0 },
          width: 0,
          height: 0,
          depth: 0,
        };
        markers.set(id, marker);
        sizesChanged = true;
        lastOcclusion = -Infinity;
      }
      if (marker.root !== root) {
        marker.root = root;
        marker.crown = root.getObjectByName("wardrobe-top");
        marker.hand = root.getObjectByName("wardrobe-hand");
        lastOcclusion = -Infinity;
      }
      if (marker.name.textContent !== name) {
        marker.name.textContent = name;
        marker.button.title = name;
        sizesChanged = true;
      }
    }
  }

  function draw(camera: PerspectiveCamera, labels?: {
    requestsOnly?: boolean;
    approvalLabel?: string; questionLabel?: string; teamLeadLabel?: string;
    activityLabels?: Readonly<Record<string, string>>;
  }) {
    if (!markers.size) return;
    camera.updateWorldMatrix(true, false);
    camera.getWorldPosition(eye);
    const width = layer.clientWidth;
    const height = layer.clientHeight;
    const candidates: Marker[] = [];
    const now = performance.now();
    const checkOcclusion = now - lastOcclusion >= 175;
    if (office && (sizesChanged || checkOcclusion)) {
      const origin = layer.getBoundingClientRect();
      controls.length = 0;
      for (const element of office.querySelectorAll(
        ".real-office-heading, .real-office-tools, .office-room-counts, .office-room-news, " +
        ".office-room-console, .office-chat-history, .office-side-panel, .office-collaboration-panel",
      )) {
        const rect = element.getBoundingClientRect();
        if (rect.width && rect.height) controls.push({
          left: rect.left - origin.left, top: rect.top - origin.top, width: rect.width, height: rect.height,
        });
      }
    }
    const blocked = [...controls];
    for (const marker of markers.values()) {
      const { root, button } = marker;
      const data = button.dataset;
      const approval: unknown = root.userData.officeApprovalPose;
      const approvalPose = typeof approval === "string" ? approval : undefined;
      if (approvalPose !== data.officeApprovalPose) {
        if (approvalPose) data.officeApprovalPose = approvalPose;
        else delete data.officeApprovalPose;
      }
      const active: unknown = root.userData.officeActivity;
      const status = typeof active === "string" ? labels?.activityLabels?.[active] ?? labels?.activityLabels?.idle : undefined;
      if (marker.activity.textContent !== (status ?? "")) {
        marker.activity.textContent = status ?? "";
        marker.activity.hidden = !status;
        sizesChanged = true;
      }
      const lead = root.userData.officeTeamLead === true;
      if (lead !== !!data.officeTeamLead) {
        if (lead) data.officeTeamLead = "true";
        else delete data.officeTeamLead;
      }
      const description = [marker.name.textContent, lead && labels?.teamLeadLabel, status]
        .filter(Boolean).join(" · ");
      if (button.getAttribute("aria-label") !== description) button.setAttribute("aria-label", description);
      const kind = approvalPose === "raised" ? "approval" : root.userData.officeQuestion === true ? "question" : undefined;
      const decisionLabel = kind === "approval" ? labels?.approvalLabel : labels?.questionLabel;
      if (kind && decisionLabel && onDecision) {
        if (marker.decision.dataset.officeWait !== kind || marker.decision.textContent !== decisionLabel) {
          marker.decision.dataset.officeWait = kind;
          marker.decision.textContent = decisionLabel;
          marker.decision.hidden = false;
          sizesChanged = true;
        }
        const label = marker.name.textContent + " · " + decisionLabel;
        if (marker.decision.getAttribute("aria-label") !== label) marker.decision.setAttribute("aria-label", label);
      } else if (!marker.decision.hidden) {
        sizesChanged = true;
        delete marker.decision.dataset.officeWait;
        marker.decision.hidden = true;
      }
      const appearance: unknown = root.userData.officeAppearance;
      if (marker.appearance !== appearance) {
        marker.appearance = appearance;
        if (appearance) data.officeAppearance = JSON.stringify(appearance);
        else delete data.officeAppearance;
      }
      const pose: unknown = root.userData.officeWorkPose;
      if (pose !== data.officeWorkPose) {
        if (typeof pose === "string") data.officeWorkPose = pose;
        else if (data.officeWorkPose !== undefined) delete data.officeWorkPose;
      }
      const seat: unknown = root.userData.officeSeat;
      const nextSeat = typeof seat === "number" ? String(seat) : undefined;
      if (nextSeat !== data.officeSeat) {
        if (nextSeat === undefined) delete data.officeSeat;
        else data.officeSeat = nextSeat;
      }
      const handVisible = String(
        !!marker.hand?.visible && marker.hand.children.length > 0,
      );
      if (data.officeHandVisible !== handVisible)
        data.officeHandVisible = handVisible;
      // Wardrobe mounts already include the character's scale, hat and posture.
      const crown = marker.crown;
      if (crown) crown.localToWorld(position.set(0, crown.children.length ? 0.34 : 0.1, 0));
      else root.localToWorld(position.set(0, 1.38, 0));
      position.project(camera);
      marker.depth = position.z;
      if (!width || !height || !visible(root) || Math.abs(position.x) >= 1 ||
          Math.abs(position.y) >= 1 || Math.abs(position.z) >= 1) {
        marker.bubble.style.visibility = "hidden";
        continue;
      }
      marker.x = (position.x + 1) * width / 2;
      marker.y = (1 - position.y) * height / 2 - 3;
      if (checkOcclusion) {
        root.localToWorld(position.set(0, 0.94, 0));
        direction.subVectors(position, eye);
        ray.far = Math.max(0, direction.length() - 0.06);
        ray.set(eye, direction.normalize());
        marker.covered = obstacles.some((object) => {
          if (!visible(object)) return false;
          hits.length = 0;
          object.raycast(ray, hits);
          return hits.length > 0;
        });
      }
      if (marker.covered) {
        marker.bubble.style.visibility = "hidden";
        continue;
      }
      const body = crown?.parent ?? root;
      body.localToWorld(position.set(0, 0.55, 0)).applyMatrix4(camera.matrixWorldInverse);
      const distance = -position.z;
      position.applyMatrix4(camera.projectionMatrix);
      const radius = Math.abs(camera.projectionMatrix.elements[5] * height * root.scale.x /
        (2 * distance)) * 0.46;
      marker.face = {
        left: (position.x + 1) * width / 2 - radius,
        top: (1 - position.y) * height / 2 - radius,
        width: 2 * radius, height: 2 * radius,
      };
      blocked.push(marker.face);
      if (labels?.requestsOnly && marker.decision.hidden) {
        marker.bubble.style.visibility = "hidden";
        continue;
      }
      candidates.push(marker);
    }
    // Batch layout reads after all text updates, including previously occluded labels.
    if (sizesChanged) {
      for (const marker of markers.values()) {
        marker.width = marker.bubble.offsetWidth;
        marker.height = marker.bubble.offsetHeight;
      }
      sizesChanged = false;
    }
    if (checkOcclusion) lastOcclusion = now;
    const focused = document.activeElement;
    candidates.sort(
      (a, b) =>
        Number(b.button === focused || b.decision === focused) - Number(a.button === focused || a.decision === focused) ||
        Number(a.decision.hidden) - Number(b.decision.hidden) ||
        Number(b.button.dataset.officeApprovalPose === "raised") - Number(a.button.dataset.officeApprovalPose === "raised") ||
        a.depth - b.depth,
    );
    const layout = arrangeLabels(candidates, { width, height }, blocked);
    for (const marker of candidates) {
      const { bubble } = marker;
      const box = layout.get(marker);
      bubble.style.visibility = box ? "visible" : "hidden";
      if (!box) continue;
      bubble.style.transform = `translate(${box.left}px, ${box.top}px)`;
      if (bubble.dataset.side !== box.side) bubble.dataset.side = box.side;
      bubble.style.setProperty("--tip", box.tip + "px");
    }
  }

  function dispose() {
    observer.disconnect();
    markers.clear();
    obstacles.length = 0;
    room = null;
    layer.remove();
  }
  return { updateEmployees, draw, dispose };
}
