import { beforeEach, expect, it, vi } from "vitest";
import { apiFetch } from "@moldy/room-client/api-client";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import { OfficeApprovalQueue } from "./approval-queue";

vi.mock("@moldy/room-client/api-client", () => ({ apiFetch: vi.fn() }));
const api = vi.mocked(apiFetch);
const room = crypto.randomUUID(),
  agentId = crypto.randomUUID();
function approval() {
  return {
    kind: "approval",
    target_id: crypto.randomUUID(),
    request_id: crypto.randomUUID(),
    task_id: crypto.randomUUID(),
    assignment_id: crypto.randomUUID(),
    attempt_no: 2,
    thread_id: crypto.randomUUID(),
    message_id: crypto.randomUUID(),
    message_label: "검토 요청",
    assignee: {
      kind: "agent",
      v: 1,
      id: agentId,
      displayName: "연구 몰디",
      isSelf: false,
    },
    detail_allowed: true,
    can_build_agent: false,
    can_retry: false,
    proposal: null,
    routing_choices: null,
  } as const;
}
const eight = Array.from({ length: 8 }, approval);
const page = (items: readonly unknown[], total = items.length) => ({
  group: "decisions",
  items,
  total,
});
const signal = () => new AbortController().signal;
beforeEach(() => api.mockReset());

it("loads six seats and the exact total, then appends the other two without moving the seats", async () => {
  const queue = new OfficeApprovalQueue(room);
  expect(queue.getSnapshot()).toEqual({ items: [], total: 0, complete: false });
  api
    .mockResolvedValueOnce(page(eight.slice(0, 6), 8))
    .mockResolvedValueOnce(page(eight.slice(0, 6), 8))
    .mockResolvedValueOnce(page(eight.slice(6), 8));
  await queue.reload(signal());
  const initial = queue.getSnapshot();
  expect(initial.complete).toBe(true);
  expect(initial.total).toBe(8);
  expect(initial.items.map((i) => i.id)).toEqual(
    eight.slice(0, 6).map((r) => r.target_id),
  );
  await queue.loadMore(signal());
  expect(queue.getSnapshot().items.map((i) => i.id)).toEqual(
    eight.map((r) => r.target_id),
  );
  expect(queue.getSnapshot().items.slice(0, 6)).toEqual(initial.items);
  const offsets = api.mock.calls.map(([path, options]) => {
    expect(options).toMatchObject({
      cache: "no-store",
      signal: expect.any(AbortSignal),
    });
    const url = new URL(path, "https://moldy.test");
    expect(url.pathname).toBe("/api/rooms/" + room + "/work-items");
    expect([...url.searchParams.keys()]).toEqual([
      "group",
      "kind",
      "offset",
      "limit",
    ]);
    expect(url.searchParams.get("group")).toBe("decisions");
    expect(url.searchParams.get("kind")).toBe("approval");
    expect(url.searchParams.get("limit")).toBe("6");
    return url.searchParams.get("offset");
  });
  expect(offsets).toEqual(["0", "0", "6"]);
  await queue.loadMore(signal());
  expect(api).toHaveBeenCalledTimes(3);
});
it("treats an empty authorized queue as complete", async () => {
  api.mockResolvedValueOnce(page([]));
  const queue = new OfficeApprovalQueue(room);
  await queue.reload(signal());
  expect(queue.getSnapshot()).toEqual({ items: [], total: 0, complete: true });
});
it.each(["replacement", "permission", "newTotal"] as const)(
  "replaces the old prefix on %s without appending its stale offset",
  async (kind) => {
    const queue = new OfficeApprovalQueue(room);
    const head = eight.slice(0, 6);
    api.mockResolvedValueOnce(page(head, 8));
    await queue.reload(signal());
    const changed =
      kind === "replacement"
        ? approval()
        : { ...head[0], detail_allowed: kind !== "permission" };
    const total = kind === "newTotal" ? 7 : 8;
    api.mockResolvedValueOnce(page([changed, ...head.slice(1)], total));
    await queue.loadMore(signal());
    const snapshot = queue.getSnapshot();
    expect(snapshot.total).toBe(total);
    expect(snapshot.items.length).toBe(6);
    expect(snapshot.items[0]).toMatchObject({
      id: changed.target_id,
      canOpen: changed.detail_allowed,
    });
    expect(api).toHaveBeenCalledTimes(2);
  },
);
it("returns to the newest first page when an offset shifts and repeats a previously seen approval", async () => {
  const queue = new OfficeApprovalQueue(room);
  api
    .mockResolvedValueOnce(page(eight.slice(0, 6), 8))
    .mockResolvedValueOnce(page(eight.slice(0, 6), 8))
    .mockResolvedValueOnce(page([eight[5], eight[6]], 8))
    .mockResolvedValueOnce(page(eight.slice(1, 7), 7));
  await queue.reload(signal());
  await queue.loadMore(signal());
  expect(queue.getSnapshot().items.map((i) => i.id)).toEqual(
    eight.slice(1, 7).map((r) => r.target_id),
  );
  expect(queue.getSnapshot().total).toBe(7);
});
it.each([
  page([{ ...eight[0], kind: "question" }]),
  page([{ ...eight[0], private_reason: "never retained" }]),
  page([eight[0], eight[0]]),
  page(eight.slice(0, 2), 6),
])(
  "fails closed on mixed, malformed or inconsistent pages",
  async (invalid) => {
    const queue = new OfficeApprovalQueue(room);
    api.mockResolvedValueOnce(page([eight[0]])).mockResolvedValueOnce(invalid);
    await queue.reload(signal());
    await expect(queue.reload(signal())).rejects.toThrow();
    expect(queue.getSnapshot()).toEqual({
      items: [],
      total: 0,
      complete: false,
    });
  },
);
it("clears the whole approval projection on live read failure and propagates authority errors", async () => {
  const queue = new OfficeApprovalQueue(room);
  const denied = Object.assign(new Error("denied"), { status: 403 });
  api
    .mockResolvedValueOnce(page(eight.slice(0, 6), 8))
    .mockRejectedValueOnce(denied);
  await queue.reload(signal());
  await expect(queue.loadMore(signal())).rejects.toBe(denied);
  expect(queue.getSnapshot()).toEqual({ items: [], total: 0, complete: false });
});
it("cancels obsolete reads on reset and cannot repopulate after a later successful reload", async () => {
  let resolve!: (value: unknown) => void, transport!: AbortSignal;
  api.mockImplementationOnce((_path, options) => {
    transport = options!.signal!;
    return new Promise((r) => {
      resolve = r;
    });
  });
  const queue = new OfficeApprovalQueue(room);
  const stale = queue.reload(signal());
  queue.reset();
  expect(transport.aborted).toBe(true);
  api.mockResolvedValueOnce(page([]));
  await queue.reload(signal());
  resolve(page(eight.slice(0, 6), 8));
  await stale;
  expect(queue.getSnapshot()).toEqual({ items: [], total: 0, complete: true });
});
it("only associates permitted current agent identities and exposes no transport-only fields", async () => {
  const queue = new OfficeApprovalQueue(room),
    row = eight[0];
  const current: ActiveAssignment = { ...row, status: "waiting", version: 2 };
  const hidden = {
    ...eight[1],
    assignee: { kind: "anonymous", v: 1, isSelf: false },
  };
  api.mockResolvedValueOnce(page([row, hidden]));
  await queue.reload(signal());
  expect(queue.getSnapshot([current], new Set([agentId])).items[0]).toEqual({
    id: row.target_id,
    assignmentId: row.assignment_id,
    threadId: row.thread_id,
    messageId: row.message_id,
    agentId,
    label: row.message_label,
    canOpen: true,
  });
  expect(queue.getSnapshot().items[1].agentId).toBeUndefined();
  expect(
    queue.getSnapshot([current], new Set()).items[0].agentId,
  ).toBeUndefined();
  expect(
    queue.getSnapshot([{ ...current, attempt_no: 3 }]).items[0],
  ).toMatchObject({ agentId: undefined, canOpen: false });
});
