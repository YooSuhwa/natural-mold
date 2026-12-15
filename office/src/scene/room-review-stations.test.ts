import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Box3, Group, Mesh, MeshBasicMaterial, Raycaster, Vector3 } from "three";
import type {
  OfficeApproval,
  OfficeHandoff,
  OfficePublication,
  OfficeRoomCollaboration,
} from "../room-collaboration";
import { ModelKit } from "./model";
import { shelves } from "./furniture";
import { createReviewStations } from "./room-review-stations";

const drawCount = vi.fn();
beforeEach(() => {
  const context = {
    fillRect() {},
    fillText: drawCount,
    beginPath() {},
    lineTo() {},
    moveTo() {},
    stroke() {},
  };
  vi.stubGlobal("document", {
    createElement: () => ({ getContext: () => context }),
  });
});
afterEach(() => {
  vi.unstubAllGlobals();
  drawCount.mockClear();
});

function state(
  overrides: Partial<OfficeRoomCollaboration> = {},
): OfficeRoomCollaboration {
  return {
    approvals: { items: [], total: 0, complete: true },
    publications: [],
    handoffs: [],
    board: [],
    cues: [],
    ...overrides,
  };
}
function approval(i: number): OfficeApproval {
  return {
    id: "target-" + i,
    assignmentId: "task-" + i,
    messageId: "message-" + i,
    threadId: "thread",
    canOpen: i !== 2,
  };
}
function handoff(id: string, resultVersion = 1): OfficeHandoff {
  return {
    id,
    assignmentId: id,
    taskId: "task",
    attemptNo: 1,
    requestId: "request",
    version: 1,
    status: "running",
    purpose: "review",
    resultId: "result-source",
    resultVersion,
    materials: [],
    canOpen: true,
  };
}
function publication(i: number): OfficePublication {
  return i % 2
    ? {
        id: "file:v-" + i,
        itemId: "attachment",
        kind: "file",
        fileVersionId: "v-" + i,
        version: i,
        canOpen: true,
        name: "private-filename",
      }
    : {
        id: "result:r:" + i,
        itemId: "r",
        kind: "result",
        version: i,
        resultVersion: i,
        canOpen: true,
      };
}
function setup() {
  const kit = new ModelKit();
  const root = new Group();
  root.position.set(7, 0.1, -5);
  root.rotation.y = 0.4;
  const bookcase = kit.group(root, -2, 0, -8.2);
  const approvals = kit.group(root, -2.7, 0, 6.8);
  shelves(kit, bookcase);
  const places = Array.from({ length: 6 }, (_, i) => {
    const use = approvals.localToWorld(new Vector3(-1.7 * i, 0, -1.75));
    return { id: "wait-" + i, approach: use, use };
  });
  const stations = createReviewStations(
    kit,
    { root, bookcase: { group: bookcase }, approvals: { group: approvals } },
    { approval: places },
  );
  return { root, bookcase, places, stations, kit };
}

describe("recipient-scoped physical review stations", () => {
  it("picks the center, interior, brass edge and clipped paper above the rug", () => {
    const { root, stations, kit, places } = setup();
    const rug = kit.box(root, "#efd9bd", 18, 0.08, 8, -3, 0, 4, 0);
    stations.sync(
      state({ approvals: { items: [approval(0)], total: 1, complete: true } }),
    );
    root.updateMatrixWorld(true);
    const marker = root.getObjectByName("review-approval-target-0")!;
    for (const local of [
      new Vector3(),
      new Vector3(-0.44, 0, 0.33),
      new Vector3(0.705, 0, 0),
      new Vector3(0.51, 0, 0.5),
    ]) {
      const origin = marker.localToWorld(local);
      origin.y = places[0].use.y + 2;
      const ray = new Raycaster(origin, new Vector3(0, -1, 0));
      const [first] = ray.intersectObjects([rug, marker], true);
      expect(first.object).not.toBe(rug);
      expect(first.point.y).toBeGreaterThan(places[0].use.y + 0.04);
      expect(marker.getObjectById(first.object.id)).toBe(first.object);
    }
    stations.dispose();
    kit.dispose();
  });

  it("picks an employee over the floor target and leaves only the rug when the docket is withdrawn", () => {
    const { root, stations, kit, places } = setup();
    const rug = kit.box(root, "#efd9bd", 18, 0.08, 8, -3, 0, 4, 0);
    stations.sync(
      state({ approvals: { items: [approval(0)], total: 1, complete: true } }),
    );
    const employee = kit.group(root);
    employee.userData.employeeId = "waiting-employee";
    root.worldToLocal(employee.position.copy(places[0].use));
    const body = kit.oval(employee, "#c49e56", 0.36, 0.5, 0.36, 0, 0.5, 0);
    root.updateMatrixWorld(true);
    const center = places[0].use.clone();
    center.y += 2;
    const ray = new Raycaster(center, new Vector3(0, -1, 0));
    const nearest = () => ray.intersectObjects(root.children, true)[0].object;
    expect(nearest()).toBe(body);
    employee.removeFromParent();
    expect(nearest().parent?.userData.officeRoomObject).toEqual({
      kind: "approval",
      id: "target-0",
    });
    stations.sync(state());
    expect(nearest()).toBe(rug);
    stations.dispose();
    kit.dispose();
  });

  it("places six actual target IDs in server order and withdraws incomplete projections", () => {
    const { root, places, stations, kit } = setup();
    const rows = Array.from({ length: 8 }, (_, i) => approval(i));
    const data = state({
      approvals: { items: rows, total: 8, complete: true },
    });
    stations.sync(data);
    const snapshot = stations.snapshot();
    expect(snapshot.approvalOverflow).toBe(2);
    expect(snapshot.objects.map((x) => x.id)).toEqual(
      rows.slice(0, 6).map((x) => x.id),
    );
    snapshot.objects.forEach((x, i) => {
      const u = places[i].use;
      expect(
        new Vector3(...x.position).distanceTo(
          new Vector3(u.x, u.y + 0.058, u.z),
        ),
      ).toBeLessThan(1e-8);
    });
    const sign = root.getObjectByName("review-approval-overflow")!;
    expect(sign.userData.count).toBe(2);
    expect(drawCount.mock.calls.map((c) => c[0])).toEqual(["+2"]);
    const face = sign.children.find(
      (c) => c instanceof Mesh && c.material instanceof MeshBasicMaterial,
    ) as Mesh;
    const material = face.material as MeshBasicMaterial;
    const unmap = vi.spyOn(material.map!, "dispose");
    const old = root.getObjectByName("review-approval-target-2")!;
    expect(old.userData.officeRoomObject).toEqual({
      kind: "approval",
      id: rows[2].id,
    });
    stations.setSelected({ kind: "approval", id: rows[2].id });
    expect(old.children.at(-1)!.visible).toBe(true);
    stations.sync(data);
    expect(root.getObjectByName(old.name)).toBe(old);
    expect(drawCount).toHaveBeenCalledTimes(1);
    stations.sync(
      state({ approvals: { items: rows.slice(1), total: 7, complete: true } }),
    );
    expect(stations.snapshot().approvalOverflow).toBe(1);
    expect(root.getObjectByName("review-approval-target-6")).toBeTruthy();
    stations.sync(
      state({ approvals: { items: rows, total: 8, complete: false } }),
    );
    expect(stations.snapshot()).toEqual({ objects: [], approvalOverflow: 0 });
    expect(root.getObjectByName("review-approval-overflow")).toBeUndefined();
    expect(old.userData.officeRoomObject).toBeUndefined();
    expect(old.children.at(-1)!.visible).toBe(false);
    expect(unmap).toHaveBeenCalledTimes(1);
    stations.dispose();
    kit.dispose();
  });

  it.each([3, 17, 64])("stacks %i letters within the shelf without touching another letter", count => {
    const { root, stations, bookcase, kit } = setup();
    try {
      const handoffs = Array.from({ length: count }, (_, i) => handoff("letter-" + i));
      stations.sync(state({ handoffs }));
      const selected = handoffs.at(-1)!;
      stations.presentEnvelope(selected.id);
      root.updateMatrixWorld(true);
      const inverse = bookcase.matrixWorld.clone().invert();
      const placed: Box3[] = [];
      for (const row of handoffs) {
        const letter = stations.envelope(row.id)!;
        const bounds = new Box3();
        letter.traverseVisible(obj => {
          if (!(obj instanceof Mesh)) return;
          obj.geometry.computeBoundingBox();
          bounds.union(obj.geometry.boundingBox!.clone().applyMatrix4(
            inverse.clone().multiply(obj.matrixWorld),
          ));
        });
        expect(bounds.min.x).toBeGreaterThan(0.39);
        expect(bounds.max.x).toBeLessThan(1.42);
        expect(bounds.min.y).toBeGreaterThan(0.97);
        expect(bounds.max.y).toBeLessThan(1.62);
        expect(bounds.min.z).toBeGreaterThan(-0.205);
        expect(bounds.max.z).toBeLessThan(0.39);
        expect(placed.some(box => box.intersectsBox(bounds))).toBe(false);
        placed.push(bounds);
      }
      expect(placed.at(-1)!.getSize(new Vector3()).x).toBeCloseTo(0.46);
    } finally {
      stations.dispose();
      kit.dispose();
    }
  });

  it("keeps the same envelope while carried, including a changed shelf position, and revokes it from the hand", () => {
    const { root, stations, kit } = setup();
    const incoming = handoff("receiving-assignment");
    const holder = kit.group(root, 1, 2, 3);
    stations.sync(state({ handoffs: [incoming] }));
    const first = stations.envelope(incoming.id)!;
    const home = stations.position("handoff", incoming.id)!;
    holder.attach(first);
    stations.sync(state({ handoffs: [handoff("second"), incoming] }));
    expect(first.parent).toBe(holder);
    expect(stations.envelope(incoming.id)).toBe(first);
    expect(
      stations.position("handoff", incoming.id)!.distanceTo(home),
    ).toBeGreaterThan(0.1);
    stations.returnEnvelope(incoming.id);
    expect(first.parent!.name).toBe("room-review-stations");
    expect(
      first
        .getWorldPosition(new Vector3())
        .distanceTo(stations.position("handoff", incoming.id)!),
    ).toBeLessThan(1e-8);
    holder.attach(first);
    stations.setSelected({ kind: "handoff", id: incoming.id });
    stations.sync(state({ handoffs: [handoff(incoming.id, 2)] }));
    const revised = stations.envelope(incoming.id)!;
    expect(revised).not.toBe(first);
    expect(first.parent).toBeNull();
    expect(revised.children.at(-1)!.visible).toBe(false);
    holder.attach(revised);
    stations.sync(
      state({ handoffs: [{ ...handoff(incoming.id, 2), canOpen: false }] }),
    );
    expect(revised.parent).toBeNull();
    stations.returnEnvelope(incoming.id);
    expect(stations.envelope(incoming.id)).toBeNull();
    expect(stations.snapshot().objects).toEqual([]);
    stations.dispose();
    kit.dispose();
  });

  it("displays each canonical result and file version across both shelf rows without replacing the leisure books", () => {
    const { root, bookcase, stations, kit } = setup();
    const rows = Array.from({ length: 17 }, (_, i) => publication(i + 1));
    const original = bookcase.getObjectByName("bookcase-volume-2-0")!;
    const reader = bookcase.getObjectByName("leisure-book")!;
    stations.sync(state({ publications: rows }));
    const objects = stations.snapshot().objects;
    expect(objects.map((x) => x.id)).toEqual(rows.map((x) => x.id));
    expect(new Set(objects.map((x) => x.position.join(","))).size).toBe(17);
    expect(new Set(objects.map((x) => x.position[1].toFixed(3))).size).toBe(2);
    expect(reader.visible).toBe(true);
    expect(original.visible).toBe(false);
    const saved = root.getObjectByName("review-published-" + rows[0].id)!;
    stations.sync(state({ publications: rows.slice(0, 1) }));
    expect(root.getObjectByName(saved.name)).toBe(saved);
    expect(saved.userData.officeRoomObject).toEqual({
      kind: "published",
      id: rows[0].id,
    });
    expect(JSON.stringify(saved.userData)).not.toContain("private-filename");
    stations.dispose();
    expect(original.visible).toBe(true);
    expect(root.getObjectByName("room-review-stations")).toBeUndefined();
    kit.dispose();
  });
});
