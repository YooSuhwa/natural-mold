import * as T from "three";
import type {
  OfficeRoomCollaboration,
  OfficeRoomObject,
} from "../room-collaboration";
import type { ModelKit } from "./model";
import type { officeFloor } from "./office-floor";
type Room = {
  root: T.Group;
  bookcase: { group: T.Group };
  approvals: { group: T.Group };
};
type Floor = Pick<ReturnType<typeof officeFloor>, "approval">;
type Kind = Exclude<OfficeRoomObject["kind"], "board">;
interface Prop {
  node: T.Group;
  key: { kind: Kind; id: string };
  dock: T.Vector3;
  width: number;
  selection: T.Mesh;
  revision: string;
}

const brass = "#b89453",
  cream = "#f8edce",
  ink = "#38544e";

// A wide, front-facing stationery envelope. Its origin is also the handoff grip.
function sealedEnvelope(kit: ModelKit, group: T.Group) {
  kit.box(group, "#deba84", 0.46, 0.3, 0.06, 0, 0, 0, 0.012);
  kit.shape(
    group,
    "review-envelope-flap",
    () => {
      const flap = new T.Shape();
      flap.moveTo(-0.215, 0.125);
      flap.lineTo(0, -0.042);
      flap.lineTo(0.215, 0.125);
      flap.closePath();
      return new T.ShapeGeometry(flap);
    },
    cream,
    0,
    0,
    0.031,
  );
  const wax = kit.cylinder(
    group,
    "#ac5446",
    0.046,
    0.051,
    0.014,
    0,
    -0.026,
    0.038,
  );
  wax.rotation.x = Math.PI / 2;
}

function publishedBinder(kit: ModelKit, group: T.Group, file: boolean) {
  const cover = file ? "#35786e" : "#ad6450";
  kit.box(group, cream, 0.31, 0.49, 0.29, 0, 0, 0, 0.012);
  kit.box(group, cover, 0.34, 0.52, 0.046, 0, 0, 0.157, 0.015);
  kit.box(group, cover, 0.34, 0.52, 0.03, 0, 0, -0.157, 0.012);
  kit.box(group, cover, 0.045, 0.52, 0.33, -0.154, 0, 0, 0.013);
  kit.box(group, "#e9d5a3", 0.224, 0.106, 0.012, 0, 0.1, 0.186, 0.005);
  kit.box(group, ink, 0.128, 0.012, 0.008, 0, 0.103, 0.196, 0);
  if (file) {
    // Brass finger pull and index tab distinguish file binders from result folios.
    const pull = kit.shape(
      group,
      "review-binder-pull",
      () => new T.TorusGeometry(0.032, 0.007, 7, 18),
      brass,
      0,
      -0.124,
      0.185,
    );
    pull.castShadow = false;
    kit.box(group, brass, 0.092, 0.042, 0.037, 0.079, 0.26, 0.15, 0.006);
  } else {
    kit.box(group, "#dcbb7d", 0.048, 0.51, 0.011, -0.1, 0, 0.186, 0.002);
  }
}

function approvalDocket(kit: ModelKit, group: T.Group) {
  const ring = kit.shape(
    group,
    "approval-queue-inlay",
    () => new T.RingGeometry(0.69, 0.72, 48),
    brass,
    0,
    0,
    0,
  );
  ring.rotation.x = -Math.PI / 2;
  ring.castShadow = false;
  // Allow a tap anywhere inside the brass outline, even on the exposed rug.
  const face = kit.shape(
    group,
    "approval-queue-face",
    () => new T.CircleGeometry(0.69, 48),
    brass,
    0,
    0,
    0,
  );
  face.material = kit.surface(
    "approval-queue-face",
    () =>
      new T.MeshStandardMaterial({
        color: "#e2bd7a",
        transparent: true,
        opacity: 0.14,
        depthWrite: false,
        roughness: 1,
      }),
  );
  face.rotation.x = ring.rotation.x;
  face.castShadow = face.receiveShadow = false;
  const slip = kit.group(group, 0.51, 0.028, 0.5);
  slip.rotation.x = -Math.PI / 2;
  slip.rotation.z = 0.17;
  kit.box(slip, "#76523b", 0.33, 0.43, 0.035, 0, 0, 0, 0.015);
  kit.box(slip, cream, 0.277, 0.36, 0.016, 0, -0.008, 0.025, 0.008);
  kit.box(slip, brass, 0.13, 0.045, 0.025, 0, 0.177, 0.044, 0.008);
  for (const y of [0.043, -0.006, -0.055])
    kit.box(slip, ink, 0.16, 0.012, 0.006, 0, y, 0.039, 0);
}

function overflowPlacard(kit: ModelKit, parent: T.Group) {
  const group = kit.group(parent);
  group.name = "review-approval-overflow";
  kit.box(group, "#664c35", 0.82, 0.09, 0.31, 0, 0.045, 0, 0.035);
  const paper = kit.box(group, brass, 0.72, 0.4, 0.06, 0, 0.265, 0, 0.023);
  const canvas = document.createElement("canvas");
  canvas.width = 256;
  canvas.height = 120;
  const texture = new T.CanvasTexture(canvas);
  texture.colorSpace = T.SRGBColorSpace;
  const material = new T.MeshBasicMaterial({ map: texture, toneMapped: false });
  const geom = new T.PlaneGeometry(0.68, 0.35);
  const face = new T.Mesh(geom, material);
  face.position.set(0, 0.265, 0.033);
  // Mark both faces so the count also reads when looking across the queue.
  const back = face.clone();
  back.position.z = -0.033;
  back.rotation.y = Math.PI;
  group.add(face, back);
  paper.castShadow = false;
  return {
    group,
    set(count: number) {
      if (count === group.userData.count) return;
      group.userData.count = count;
      const c = canvas.getContext("2d")!;
      c.fillStyle = ink;
      c.fillRect(0, 0, canvas.width, canvas.height);
      c.font = "700 82px system-ui";
      c.textAlign = "center";
      c.textBaseline = "middle";
      c.fillStyle = cream;
      c.fillText("+" + count, 128, 62, 233);
      texture.needsUpdate = true;
    },
    dispose() {
      geom.dispose();
      material.dispose();
      texture.dispose();
      group.removeFromParent();
    },
  };
}

/** Only recipient-scoped, canonical rows materialize here. Meshes contain no message or filename text. */
export function createReviewStations(kit: ModelKit, room: Room, floor: Floor) {
  const container = kit.group(room.root);
  container.name = "room-review-stations";
  const props = new Map<string, Prop>();
  const volumes = new Map<string, T.Object3D>();
  for (const volume of room.bookcase.group.children) {
    if (volume.name.startsWith("bookcase-volume-"))
      volumes.set(volume.name, volume);
  }
  const hiddenVolumes = new Set<T.Object3D>();
  let overflow: ReturnType<typeof overflowPlacard> | undefined;
  let selectedKey: string | null = null;
  const slotKey = (kind: Kind, id: string) => kind + ":" + id;

  function withdraw(key: string, prop: Prop) {
    prop.node.removeFromParent();
    delete prop.node.userData.officeRoomObject;
    prop.selection.visible = false;
    if (selectedKey === key) selectedKey = null;
    props.delete(key);
  }
  function mount(
    kind: Kind,
    id: string,
    revision: string,
    draw: (group: T.Group) => void,
  ) {
    const key = slotKey(kind, id);
    const existing = props.get(key);
    if (existing?.revision === revision) return existing;
    if (existing) withdraw(key, existing);
    const node = kit.group(container);
    node.name = "review-" + kind + "-" + id;
    const target = { kind, id };
    node.userData.officeRoomObject = target;
    draw(node);
    const selected = kit.oval(
      node,
      "#ffe7a1",
      0.052,
      0.052,
      0.024,
      0,
      kind === "approval" ? 0.14 : 0.16,
      kind === "approval" ? 0.69 : 0.193,
    );
    selected.visible = selectedKey === key;
    const row: Prop = {
      node,
      key: target,
      dock: new T.Vector3(),
      width: 1,
      selection: selected,
      revision,
    };
    props.set(key, row);
    return row;
  }
  function dock(prop: Prop) {
    container.worldToLocal(prop.node.position.copy(prop.dock));
    prop.node.quaternion.identity();
    prop.node.scale.set(prop.width, 1, 1);
  }
  function occupied(row: number, column: number, next: Set<T.Object3D>) {
    const book = volumes.get(`bookcase-volume-${row}-${column}`);
    if (book) {
      next.add(book);
      book.visible = false;
    }
  }

  function sync(data?: OfficeRoomCollaboration, visibleLine?: Pick<OfficeRoomCollaboration["approvals"], "items" | "total">) {
    const live = new Set<string>();
    const nextHidden = new Set<T.Object3D>();
    const approvals = visibleLine ?? (data?.approvals.complete ? data.approvals : undefined);
    for (const [i, entry] of (
      approvals?.items.slice(0, floor.approval.length) ?? []
    ).entries()) {
      const prop = mount("approval", entry.id, "approval", (g) =>
        approvalDocket(kit, g),
      );
      live.add(slotKey("approval", entry.id));
      prop.dock.copy(floor.approval[i].use);
      // The queue crosses a woven rug whose picking surface is 0.04 above the floor.
      prop.dock.y += 0.058;
      dock(prop);
    }
    const extra = Math.max(0, (approvals?.total ?? 0) - floor.approval.length);
    if (extra && !overflow) {
      overflow = overflowPlacard(kit, container);
      container.worldToLocal(
        overflow.group.position.copy(
          room.approvals.group.localToWorld(new T.Vector3(0.98, 1.205, -0.57)),
        ),
      );
    }
    if (extra) overflow!.set(extra);
    else if (overflow) {
      overflow.dispose();
      overflow = undefined;
    }

    // Middle-right letter rack. Hide only the volumes displaced by actual documents.
    const letters = data?.handoffs.filter((row) => row.canOpen) ?? [];
    const letterColumns = Math.max(2, letters.length);
    for (const [i, entry] of letters.entries()) {
      const prop = mount(
        "handoff",
        entry.id,
        entry.resultId + ":" + entry.resultVersion,
        (g) => sealedEnvelope(kit, g),
      );
      live.add(slotKey("handoff", entry.id));
      const pitch = 0.99 / letterColumns,
        x = 0.39 + (i + 0.5) * pitch;
      prop.dock.set(x, 1.14, 0.212);
      room.bookcase.group.localToWorld(prop.dock);
      prop.width = Math.min(1, pitch / 0.48);
      if (prop.node.parent === container) dock(prop);
      for (let n = 9; n < 14; n++)
        if (Math.abs(-1.32 + n * 0.203 - x) < 0.09 + 0.23 * prop.width)
          occupied(1, n, nextHidden);
    }

    // Display each published version in one of the two shelf rows clear of the reading books.
    const publications = data?.publications.filter((row) => row.canOpen) ?? [];
    const columns = Math.max(7, Math.ceil(publications.length / 2)),
      pitch = 2.84 / columns;
    for (const [i, entry] of publications.entries()) {
      const row = i < columns ? 2 : 0,
        x = -1.42 + ((i % columns) + 0.5) * pitch;
      const prop = mount("published", entry.id, entry.kind, (g) =>
        publishedBinder(kit, g, entry.kind === "file"),
      );
      live.add(slotKey("published", entry.id));
      prop.dock.set(x, 0.14 + row * 0.77 + 0.06 + 0.26, 0.115);
      room.bookcase.group.localToWorld(prop.dock);
      prop.width = Math.min(1, pitch / 0.36);
      dock(prop);
      for (let n = 0; n < 14; n++)
        if (Math.abs(-1.32 + n * 0.203 - x) < 0.09 + 0.17 * prop.width)
          occupied(row, n, nextHidden);
    }
    for (const [key, prop] of props) {
      if (live.has(key)) continue;
      withdraw(key, prop);
    }
    for (const volume of hiddenVolumes)
      if (!nextHidden.has(volume)) volume.visible = true;
    hiddenVolumes.clear();
    for (const volume of nextHidden) hiddenVolumes.add(volume);
  }
  function setSelected(target?: OfficeRoomObject | null) {
    if (selectedKey) {
      const prior = props.get(selectedKey);
      if (prior) prior.selection.visible = false;
    }
    selectedKey =
      target && target.kind !== "board"
        ? slotKey(target.kind, target.id)
        : null;
    if (selectedKey) {
      const current = props.get(selectedKey);
      if (current) current.selection.visible = true;
      else selectedKey = null;
    }
  }
  return {
    sync,
    setSelected,
    position(kind: Kind, id: string) {
      return props.get(slotKey(kind, id))?.dock.clone() ?? null;
    },
    envelope(id: string) {
      return props.get(slotKey("handoff", id))?.node ?? null;
    },
    returnEnvelope(id: string) {
      const prop = props.get(slotKey("handoff", id));
      if (!prop) return;
      if (prop.node.parent !== container) container.add(prop.node);
      dock(prop);
    },
    snapshot() {
      return {
        objects: [...props.values()].map((p) => ({
          ...p.key,
          position: p.node.getWorldPosition(new T.Vector3()).toArray(),
        })),
        approvalOverflow: (overflow?.group.userData.count as number) || 0,
      };
    },
    dispose() {
      sync();
      container.removeFromParent();
    },
  };
}
