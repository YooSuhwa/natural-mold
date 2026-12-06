import {
  Box3,
  Mesh,
  Raycaster,
  Vector3,
  type Intersection,
  type Object3D,
  type PerspectiveCamera,
} from "three";
import "./room-labels.css";

interface EmployeeAnchor {
  id: string;
  name: string;
  root: Object3D;
}

interface Marker {
  root: Object3D;
  hand?: Object3D;
  appearance?: unknown;
  button: HTMLButtonElement;
  name: HTMLSpanElement;
  activity: HTMLSpanElement;
  decision: HTMLButtonElement;
  covered: boolean;
  left: number;
  top: number;
  width: number;
  height: number;
  depth: number;
}

function visible(object: Object3D | null): boolean {
  for (let current = object; current; current = current.parent)
    if (!current.visible) return false;
  return true;
}

// Walls, screens and tall cabinets can hide an employee. Test their actual faces
// without traversing the room's decorative meshes once per person and frame.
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
        observer.unobserve(marker.button);
        marker.decision.remove();
        marker.button.remove();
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
        button.style.visibility = "hidden";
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
            button.style.visibility === "visible" &&
            (event.detail === 0 || press)
          )
            onSelect(id);
          press = undefined;
        });
        layer.append(button, decision);
        observer.observe(button);
        marker = {
          root,
          hand: root.getObjectByName("wardrobe-hand"),
          button,
          name,
          activity,
          decision,
          covered: false,
          left: 0,
          top: 0,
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
    for (const marker of markers.values()) {
      const { root, button } = marker;
      const data = button.dataset;
      const approval: unknown = root.userData.officeApprovalPose;
      const approvalPose = typeof approval === "string" ? approval : undefined;
      if (approvalPose) data.officeApprovalPose = approvalPose;
      else delete data.officeApprovalPose;
      const active: unknown = root.userData.officeActivity;
      const status = typeof active === "string" ? labels?.activityLabels?.[active] ?? labels?.activityLabels?.idle : undefined;
      if (marker.activity.textContent !== (status ?? "")) {
        marker.activity.textContent = status ?? "";
        marker.activity.hidden = !status;
        sizesChanged = true;
      }
      const lead = root.userData.officeTeamLead === true;
      if (lead) data.officeTeamLead = "true";
      else delete data.officeTeamLead;
      if (lead && labels?.teamLeadLabel) button.setAttribute("aria-label", marker.name.textContent + " · " + labels.teamLeadLabel);
      else button.removeAttribute("aria-label");
      const kind = approvalPose === "raised" ? "approval" : root.userData.officeQuestion === true ? "question" : undefined;
      const decisionLabel = kind === "approval" ? labels?.approvalLabel : labels?.questionLabel;
      if (kind && decisionLabel && onDecision) {
        marker.decision.dataset.officeWait = kind;
        const value = (kind === "approval" ? "! " : "? ") + decisionLabel;
        if (marker.decision.textContent !== value) marker.decision.textContent = value;
        const label = marker.name.textContent + " · " + decisionLabel;
        if (marker.decision.getAttribute("aria-label") !== label) marker.decision.setAttribute("aria-label", label);
      } else {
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
      if (sizesChanged) {
        marker.width = button.offsetWidth;
        marker.height = button.offsetHeight;
      }
      root.localToWorld(position.set(0, 1.38, 0)).project(camera);
      marker.depth = position.z;
      if (
        !width ||
        !height ||
        !visible(root) ||
        Math.abs(position.x) >= 1 ||
        Math.abs(position.y) >= 1 ||
        Math.abs(position.z) >= 1 ||
        marker.width + 4 > width ||
        marker.height + 4 > height
      ) {
        button.style.visibility = "hidden";
        marker.decision.hidden = true;
        continue;
      }
      marker.left = Math.round(
        Math.max(
          2,
          Math.min(
            width - marker.width - 2,
            ((position.x + 1) * width) / 2 - marker.width / 2,
          ),
        ),
      );
      marker.top = Math.round(
        Math.max(
          2,
          Math.min(
            height - marker.height - 2,
            ((1 - position.y) * height) / 2 - marker.height,
          ),
        ),
      );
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
      if (marker.covered) { button.style.visibility = "hidden"; marker.decision.hidden = true; }
      else candidates.push(marker);
    }
    sizesChanged = false;
    if (checkOcclusion) lastOcclusion = now;
    // A focused label stays reachable while another employee walks past it.
    const focused = document.activeElement;
    candidates.sort(
      (a, b) =>
        Number(b.button === focused) - Number(a.button === focused) ||
        Number(b.button.dataset.officeApprovalPose === "raised") - Number(a.button.dataset.officeApprovalPose === "raised") ||
        a.depth - b.depth,
    );
    const placed: Marker[] = [];
    for (const marker of candidates) {
      const collides = placed.some(
        (other) =>
          marker.left < other.left + other.width + 2 &&
          other.left < marker.left + marker.width + 2 &&
          marker.top < other.top + other.height + 2 &&
          other.top < marker.top + marker.height + 2,
      );
      if (collides) { marker.button.style.visibility = "hidden"; marker.decision.hidden = true; }
      else {
        placed.push(marker);
        marker.button.style.transform = `translate(${marker.left}px, ${marker.top}px)`;
        marker.button.style.visibility = "visible";
        if (marker.decision.dataset.officeWait) {
          marker.decision.hidden = false;
          marker.decision.style.transform = `translate(${marker.left + marker.width / 2}px, ${Math.max(0, marker.top - 31)}px) translateX(-50%)`;
        }
      }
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
