import {
  BufferAttribute,
  BufferGeometry,
  LineBasicMaterial,
  LineSegments,
} from "three";
import type { OfficeTraffic } from "./traffic";
import type { FloorPoint } from "./navigation";

export function trafficOverlay(traffic: OfficeTraffic) {
  const geometry = new BufferGeometry(),
    material = new LineBasicMaterial({ vertexColors: true, depthTest: false });
  const mesh = new LineSegments(geometry, material);
  mesh.frustumCulled = false;
  mesh.renderOrder = 10;
  mesh.visible = false;
  // Fixed GPU allocations; update the used prefix as routes and reservations change.
  const capacity = 32768;
  const xyz = new BufferAttribute(new Float32Array(capacity * 3), 3);
  const rgb = new BufferAttribute(new Float32Array(capacity * 3), 3);
  geometry.setAttribute("position", xyz);
  geometry.setAttribute("color", rgb);
  let cursor = 0;
  function edge(a: FloorPoint, b: FloorPoint, color: number) {
    if (cursor + 2 > capacity) return;
    for (const p of [a, b]) {
      xyz.setXYZ(cursor, p.x, 0.17, p.z);
      rgb.setXYZ(
        cursor,
        ((color >> 16) & 255) / 255,
        ((color >> 8) & 255) / 255,
        (color & 255) / 255,
      );
      cursor++;
    }
  }
  function ring(p: FloorPoint, r: number, color: number) {
    for (let i = 0; i < 24; i++) {
      const a = (i * Math.PI) / 12,
        b = ((i + 1) * Math.PI) / 12;
      edge(
        { x: p.x + r * Math.cos(a), z: p.z + r * Math.sin(a) },
        { x: p.x + r * Math.cos(b), z: p.z + r * Math.sin(b) },
        color,
      );
    }
  }
  function draw() {
    if (!mesh.visible) return;
    cursor = 0;
    for (const { left, right, back, front } of [
      ...traffic.floor.boxes,
      traffic.floor.limits,
    ]) {
      const points = [
        { x: left, z: back },
        { x: right, z: back },
        { x: right, z: front },
        { x: left, z: front },
      ];
      points.forEach((p, i) => edge(p, points[(i + 1) % 4], 0xbd744d));
    }
    const places = [
      ...traffic.floor.desks,
      ...traffic.floor.meeting,
      ...traffic.floor.meetingWait,
      ...traffic.floor.approval,
      traffic.floor.water,
    ];
    for (const place of places) {
      ring(place.approach, 0.2, 0x3dceb8);
      ring(
        place.use,
        0.14,
        traffic.members.some((m) => m.occupied === place) ? 0xff5533 : 0x327eb8,
      );
    }
    for (const m of traffic.members) {
      const color = m.yielding ? 0xf26938 : 0x307cad;
      ring(m.position, m.radius, color);
      let from: FloorPoint = m.position;
      for (const p of m.path) {
        edge(from, p, color);
        from = p;
      }
    }
    geometry.setDrawRange(0, cursor);
    xyz.needsUpdate = true;
    rgb.needsUpdate = true;
  }
  return {
    mesh,
    draw,
    dispose() {
      geometry.dispose();
      material.dispose();
    },
  };
}
