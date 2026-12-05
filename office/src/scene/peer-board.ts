import {
  BufferAttribute,
  BufferGeometry,
  CanvasTexture,
  CircleGeometry,
  Mesh,
  MeshBasicMaterial,
  MeshStandardMaterial,
  PlaneGeometry,
  SRGBColorSpace,
  Vector3,
} from "three";
import type { OfficeBoardExchange } from "../room-collaboration";
import type { ModelKit } from "./model";
import type { whiteboard } from "./stations";

export type PeerBoardRow = Pick<OfficeBoardExchange, "id" | "state">;
type State = PeerBoardRow["state"];
type Point = readonly [number, number];
const colors: Record<State, string> = {
  asked: "#825524",
  replied: "#295f50",
  late: "#886429",
  canceled: "#91534f",
};

// Continuous, board-space marks. A second diagonal retraces the first to its midpoint.
const outlines: Record<State, Point[]> = {
  asked: [
    [0.06, 0.28],
    [0.08, 0.19],
    [0.15, 0.13],
    [0.81, 0.13],
    [0.9, 0.18],
    [0.92, 0.26],
    [0.92, 0.63],
    [0.87, 0.7],
    [0.76, 0.74],
    [0.52, 0.74],
    [0.23, 0.94],
    [0.26, 0.74],
    [0.14, 0.74],
    [0.07, 0.68],
    [0.06, 0.28],
  ],
  replied: [
    [0.07, 0.52],
    [0.25, 0.67],
    [0.38, 0.82],
    [0.59, 0.51],
    [0.92, 0.13],
  ],
  late: [
    ...Array.from(
      { length: 25 },
      (_, i): Point => [
        0.49 + 0.41 * Math.cos(-Math.PI / 2 + (i * Math.PI) / 12),
        0.5 + 0.41 * Math.sin(-Math.PI / 2 + (i * Math.PI) / 12),
      ],
    ),
    [0.49, 0.5],
    [0.76, 0.63],
  ],
  canceled: [
    [0.13, 0.13],
    [0.86, 0.86],
    [0.5, 0.5],
    [0.85, 0.15],
    [0.15, 0.85],
  ],
};

function panelPaint(state: State) {
  const paper = document.createElement("canvas");
  paper.width = 256;
  paper.height = 92;
  const c = paper.getContext("2d")!;
  c.fillStyle = "#f8f3e3";
  c.fillRect(0, 0, 256, 92);
  c.fillStyle = colors[state];
  c.fillRect(0, 0, 7, 92);
  c.strokeStyle = "#b3bab0";
  c.lineWidth = 3;
  c.strokeRect(2, 2, 251, 87);
  function symbol(kind: State, x: number, size: number, color: string) {
    c.strokeStyle = color;
    c.lineWidth = 4.2;
    c.lineCap = c.lineJoin = "round";
    c.beginPath();
    outlines[kind].forEach(([px, py], i) => {
      if (i) c.lineTo(x + px * size, (92 - size) / 2 + py * size);
      else c.moveTo(x + px * size, (92 - size) / 2 + py * size);
    });
    c.stroke();
  }
  if (state === "asked") symbol("asked", 98, 60, colors.asked);
  else {
    symbol("asked", 42, 48, "#8c9185");
    c.strokeStyle = "#a8ada0";
    c.lineWidth = 3;
    c.beginPath();
    c.moveTo(99, 46);
    c.lineTo(147, 46);
    c.stroke();
    symbol(state, 157, 60, colors[state]);
  }
  const map = new CanvasTexture(paper);
  map.colorSpace = SRGBColorSpace;
  map.anisotropy = 4;
  return new MeshStandardMaterial({ map, roughness: 0.81 });
}

const faceZ = 0.17;
const markerAxis = new Vector3(-0.42, -0.65, 0.63).normalize();

function strokePath(state: State) {
  const points = outlines[state].map(
    ([x, y]) => new Vector3(-1.63 + x * 0.34, 1.69 - y * 0.19, faceZ),
  );
  const normals = points
    .slice(1)
    .map((p, i) =>
      new Vector3(points[i].y - p.y, p.x - points[i].x, 0).normalize(),
    );
  let distance = 0;
  return points.map((point, i) => {
    if (i) distance += point.distanceTo(points[i - 1]);
    const before = normals[Math.max(0, i - 1)];
    const after = normals[Math.min(i, normals.length - 1)];
    const edge = before.clone().add(after).normalize();
    edge.multiplyScalar(0.012 / Math.max(0.5, edge.dot(after)));
    return { point, distance, edge };
  });
}
const paths = {
  asked: strokePath("asked"),
  replied: strokePath("replied"),
};

export function createPeerBoard(
  kit: ModelKit,
  board: ReturnType<typeof whiteboard>,
) {
  const layer = kit.group(board.group);
  // Raycasting also considers invisible children. Remove the demo notes from the live board.
  board.notes.removeFromParent();
  const cards = new Map<string, { mesh: Mesh; state: State }>();
  const marker = kit.group(layer);
  marker.name = "peer-meeting-marker";
  marker.quaternion.setFromUnitVectors(new Vector3(0, 1, 0), markerAxis);
  kit.cylinder(marker, "#324f47", 0.023, 0, 0.052, 0, 0.026, 0);
  kit.cylinder(marker, "#9faea4", 0.033, 0.023, 0.045, 0, 0.0745, 0);
  kit.cylinder(marker, "#eee9d8", 0.035, 0.035, 0.277, 0, 0.2355, 0);
  kit.cylinder(marker, "#3b685d", 0.035, 0.035, 0.036, 0, 0.392, 0);
  const tip = kit.group(marker);
  tip.name = "peer-meeting-marker-tip";
  const grip = kit.group(marker, 0, 0.24, 0);
  grip.name = "peer-meeting-marker-grip";

  // Polygon offset draws ink on the whiteboard itself. Its last point is the nib's tip.
  const ink = new MeshBasicMaterial({
    polygonOffset: true,
    polygonOffsetFactor: -2,
    polygonOffsetUnits: -2,
  });
  const geometry = new BufferGeometry();
  const vertices = new BufferAttribute(
    new Float32Array(
      6 * 3 * Math.max(...Object.values(paths).map((p) => p.length)),
    ),
    3,
  );
  geometry.setAttribute("position", vertices);
  const trace = new Mesh(geometry, ink);
  trace.frustumCulled = false;
  const end = new Mesh(new CircleGeometry(0.012, 12), ink);
  end.name = "peer-meeting-wet-ink";
  layer.add(trace, end);
  let writingId: string | null = null;
  let complete = false;
  marker.visible = trace.visible = end.visible = false;

  function erase() {
    writingId = null;
    complete = false;
    marker.visible = trace.visible = end.visible = false;
    geometry.setDrawRange(0, 0);
  }

  function sync(rows: readonly PeerBoardRow[]) {
    const next = new Map(rows.map((row) => [row.id, row.state]));
    for (const [id, card] of cards) {
      if (writingId === id && next.get(id) !== card.state) erase();
      if (next.has(id)) continue;
      card.mesh.removeFromParent();
      delete card.mesh.userData.officeRoomObject;
      cards.delete(id);
    }
    const perColumn = Math.max(3, Math.ceil(Math.sqrt(next.size / 1.5)));
    const columns = Math.max(1, Math.ceil(next.size / perColumn));
    const cellWidth = Math.min(1.55, 3.17 / columns);
    const cellHeight = 1.05 / perColumn;
    const height = Math.min(cellHeight * 0.87, (cellWidth * 0.9 * 92) / 256);
    let i = 0;
    for (const [id, state] of next) {
      let card = cards.get(id);
      if (!card) {
        const mesh = kit.shape(
          layer,
          "meeting-live-card",
          () => new PlaneGeometry(1, 1),
          "#f8f3e3",
          0,
          0,
          0.179,
        );
        mesh.userData.officeRoomObject = { kind: "board", id };
        card = { mesh, state };
        cards.set(id, card);
      }
      card.state = state;
      card.mesh.material = kit.surface("peer-board-" + state, () =>
        panelPaint(state),
      );
      card.mesh.position.set(
        -1.57 + cellWidth * (0.5 + Math.floor(i / perColumn)),
        2.81 - ((i % perColumn) + 0.5) * cellHeight,
        0.179,
      );
      card.mesh.scale.set((height * 256) / 92, height, 1);
      i++;
    }
  }

  function write(id: string, progress: number) {
    const card = cards.get(id);
    if (!card || card.state === "late" || card.state === "canceled") {
      erase();
      return null;
    }
    writingId = id;
    const p = Number.isFinite(progress)
      ? Math.max(0, Math.min(1, progress))
      : 0;
    complete = p === 1;
    const path = paths[card.state];
    const length = path[path.length - 1].distance * p * p * (3 - 2 * p);
    end.position.copy(path[0].point);
    let count = 0;
    for (let i = 1; i < path.length && path[i - 1].distance < length; i++) {
      const { point: a, distance: start, edge } = path[i - 1];
      const { point: b, distance: finish, edge: next } = path[i];
      const fraction = Math.min(1, (length - start) / (finish - start));
      end.position.lerpVectors(a, b, fraction);
      const nx = edge.x + (next.x - edge.x) * fraction;
      const ny = edge.y + (next.y - edge.y) * fraction;
      const e = end.position;
      vertices.setXYZ(count++, a.x + edge.x, a.y + edge.y, faceZ);
      vertices.setXYZ(count++, a.x - edge.x, a.y - edge.y, faceZ);
      vertices.setXYZ(count++, e.x + nx, e.y + ny, faceZ);
      vertices.setXYZ(count++, a.x - edge.x, a.y - edge.y, faceZ);
      vertices.setXYZ(count++, e.x - nx, e.y - ny, faceZ);
      vertices.setXYZ(count++, e.x + nx, e.y + ny, faceZ);
    }
    vertices.needsUpdate = true;
    geometry.setDrawRange(0, count);
    ink.color.set(colors[card.state]);
    marker.position.copy(end.position);
    marker.visible = trace.visible = end.visible = true;
    return {
      tip: tip.getWorldPosition(new Vector3()),
      grip: grip.getWorldPosition(new Vector3()),
    };
  }

  return {
    sync,
    write,
    rest() {
      marker.visible = false;
      if (!complete) erase();
    },
    dispose() {
      sync([]);
      erase();
      board.group.add(board.notes);
      layer.removeFromParent();
      geometry.dispose();
      end.geometry.dispose();
      ink.dispose();
    },
  };
}
