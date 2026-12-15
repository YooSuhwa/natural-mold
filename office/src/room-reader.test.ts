import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  ApiError,
  apiFetchResponse,
  resetRefreshBackoff,
  resetSessionExpiredFlag,
} from "@moldy/room-client/api-client";
import { defaultAppearance } from "@moldy/room-client/appearance";
import {
  parseOfficeRoster,
  readOfficeActiveAssignments,
  readOfficeRoster,
} from "@moldy/room-client/office-room";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import { observeRoom } from "@moldy/room-client/room-client";
import type { RoomTimelineStore } from "@moldy/room-client/room-store";
import { roomMessage, roomPage } from "@moldy/room-client/room-types";
import { readOfficeIdentity } from "./office-identity";
import { OfficeRoomReader } from "./room-reader";

vi.mock("./office-identity", () => ({ readOfficeIdentity: vi.fn() }));
vi.mock("@moldy/room-client/room-approval-queue", async (original) => ({
  ...(await original<
    typeof import("@moldy/room-client/room-approval-queue")
  >()),
  readRoomApprovals: async () => ({ total: 0, items: [] }),
}));
vi.mock("@moldy/room-client/room-client", () => ({ observeRoom: vi.fn() }));
vi.mock("@moldy/room-client/office-room", async (original) => ({
  ...(await original<typeof import("@moldy/room-client/office-room")>()),
  readOfficeActiveAssignments: vi.fn(),
  readOfficeRoster: vi.fn(),
}));

const roomId = crypto.randomUUID();
const agentId = crypto.randomUUID();
const author = {
  v: 1,
  kind: "agent",
  id: agentId,
  displayName: "검수 직원",
  isSelf: false,
} as const;
const record = {
  agent_id: agentId,
  version: 3,
  can_edit: true,
  appearance: { ...defaultAppearance(agentId), head: "beret" as const },
};
const active: ActiveAssignment = {
  assignment_id: crypto.randomUUID(),
  task_id: crypto.randomUUID(),
  message_id: crypto.randomUUID(),
  attempt_no: 1,
  version: 1,
  status: "running",
  assignee: author,
  detail_allowed: true,
  thread_id: crypto.randomUUID(),
  message_label: "현재 업무",
};
function roster(withEmployee = true) {
  return parseOfficeRoster(roomId, {
    room_name: "디자인 룸",
    read_only: false,
    permissions: ["can_view"],
    participants: withEmployee
      ? [{ ...author, canMention: true, canRequest: true }]
      : [],
    agents: withEmployee
      ? [{ agent_id: agentId, role: "member", availability: "available" }]
      : [],
    appearances: withEmployee ? [record] : [],
  });
}
function snapshot(cursor = "first") {
  return roomPage.parse({
    version: 1,
    roomId,
    cursor,
    messages: [],
    assignments: [],
    items: [],
    participants: [],
  });
}

describe("real-room office reader", () => {
  let reader: OfficeRoomReader;
  let timeline: RoomTimelineStore;
  let finishObservation: () => void;
  let close: () => void;
  const redirect = vi.fn();

  beforeEach(() => {
    const location = {
      replace: redirect,
      pathname: "/office/rooms/" + roomId,
      search: "",
    };
    vi.stubGlobal(
      "window",
      Object.assign(new EventTarget(), {
        setInterval,
        clearInterval,
        location,
      }),
    );
    vi.stubGlobal("location", location);
    vi.stubGlobal(
      "document",
      Object.assign(new EventTarget(), { visibilityState: "visible" }),
    );
    vi.mocked(readOfficeIdentity).mockResolvedValue({
      user: "user",
      org: "org",
    });
    vi.mocked(readOfficeRoster).mockImplementation(async () => roster());
    vi.mocked(readOfficeActiveAssignments).mockResolvedValue([active]);
    vi.mocked(observeRoom).mockImplementation((store, lifetime) => {
      timeline = store;
      return new Promise<void>((resolve) => {
        finishObservation = resolve;
        lifetime.addEventListener("abort", () => resolve(), { once: true });
      });
    });
    reader = new OfficeRoomReader(roomId);
    close = reader.open();
  });
  afterEach(() => {
    close();
    resetRefreshBackoff();
    resetSessionExpiredFlag();
    vi.resetAllMocks();
    vi.unstubAllGlobals();
  });

  function markLive() {
    const live = vi.mocked(observeRoom).mock.calls.at(-1)?.[3];
    expect(live?.onLiveReady).toBeTypeOf("function");
    live!.onLiveReady!();
  }

  async function enter() {
    await vi.waitFor(() => expect(observeRoom).toHaveBeenCalledOnce());
    timeline.replace(snapshot());
    markLive();
    await vi.waitFor(() => expect(reader.getSnapshot().staff).toBeDefined());
  }

  it("uses one roster and one active read for the initial observation and restores the saved outfit", async () => {
    await enter();
    expect(readOfficeRoster).toHaveBeenCalledTimes(1);
    expect(readOfficeActiveAssignments).toHaveBeenCalledTimes(1);
    expect(reader.getSnapshot()).toMatchObject({
      status: "ready",
      workKnown: true,
      deliveries: [],
      staff: {
        roomName: "디자인 룸",
        assignments: [active],
        employees: [{ agentId, record }],
      },
    });
  });

  it("keeps authorized employees with unknown work on an active-only failure until a complete read succeeds", async () => {
    vi.mocked(readOfficeActiveAssignments).mockRejectedValueOnce(
      new TypeError("offline"),
    );
    await enter();
    expect(reader.getSnapshot().activity).toBeUndefined();
    expect(reader.getSnapshot()).toMatchObject({
      workKnown: false,
      staff: { employees: [{ agentId, record }], assignments: [] },
      deliveries: [],
    });
    vi.mocked(readOfficeActiveAssignments).mockResolvedValueOnce([]);
    await reader.refresh();
    await vi.waitFor(() =>
      expect(reader.getSnapshot()).toMatchObject({
        status: "ready",
        workKnown: true,
        staff: { assignments: [] },
        deliveries: [],
      }),
    );
  });

  it("rechecks an admitted roster after a busy assignment read without waiting for the 15s poll", async () => {
    await enter();
    vi.useFakeTimers();
    try {
      const busy = new ApiError(429, "ROOM_READ_BUSY", "Busy");
      vi.mocked(readOfficeActiveAssignments).mockRejectedValueOnce(busy).mockRejectedValueOnce(busy);
      await reader.refresh();
      expect(reader.getSnapshot()).toMatchObject({
        status: "retrying", workKnown: false, staff: { assignments: [] },
      });
      expect(reader.getSnapshot().activeReadBusy).toBe(true);
      expect(reader.getSnapshot().activity).toBe(timeline.getSnapshot());
      await vi.advanceTimersByTimeAsync(999);
      expect(readOfficeActiveAssignments).toHaveBeenCalledTimes(2);
      await vi.advanceTimersByTimeAsync(1);
      expect(readOfficeActiveAssignments).toHaveBeenCalledTimes(3);
      await vi.advanceTimersByTimeAsync(1999);
      expect(reader.getSnapshot().workKnown).toBe(false);
      expect(reader.getSnapshot().activity).toBe(timeline.getSnapshot());
      await vi.advanceTimersByTimeAsync(1);
      expect(readOfficeActiveAssignments).toHaveBeenCalledTimes(4);
      expect(reader.getSnapshot().activeReadBusy).toBeUndefined();
      expect(reader.getSnapshot()).toMatchObject({
        status: "ready", workKnown: true, staff: { assignments: [active] },
      });
      await vi.advanceTimersByTimeAsync(5000);
      expect(readOfficeActiveAssignments).toHaveBeenCalledTimes(4);
    } finally {
      vi.useRealTimers();
    }
  });

  it("drops the live inbox if a busy read is followed by a timeline reset or loss of roster access", async () => {
    await enter();
    vi.mocked(readOfficeActiveAssignments).mockRejectedValueOnce(new ApiError(429, "ROOM_READ_BUSY", "Busy"));
    await reader.refresh();
    expect(reader.getSnapshot().activity).toBe(timeline.getSnapshot());
    timeline.clear("retrying", "snapshot-required");
    expect(reader.getSnapshot().activeReadBusy).toBeUndefined();
    expect(reader.getSnapshot().activity).toBeUndefined();
    timeline.replace(snapshot());
    vi.mocked(readOfficeRoster).mockRejectedValueOnce(new ApiError(403, "FORBIDDEN", "Denied"));
    markLive();
    await vi.waitFor(() => expect(reader.getSnapshot().replacingRoster).not.toBe(true));
    expect(reader.getSnapshot().activity).toBeUndefined();
    expect(reader.getSnapshot().staff).toBeUndefined();
  });

  it("cancels the pending busy retry if the room is closed", async () => {
    await enter();
    vi.useFakeTimers();
    try {
      vi.mocked(readOfficeActiveAssignments).mockRejectedValueOnce(new ApiError(429, "ROOM_READ_BUSY", "Busy"));
      await reader.refresh();
      close();
      await vi.advanceTimersByTimeAsync(5000);
      expect(readOfficeActiveAssignments).toHaveBeenCalledTimes(2);
      expect(reader.getSnapshot().staff).toBeUndefined();
    } finally {
      vi.useRealTimers();
    }
  });

  it("waits through the initial snapshot and a 429 retry until the subscription is admitted", async () => {
    await vi.waitFor(() => expect(observeRoom).toHaveBeenCalledOnce());
    const states: ReturnType<typeof reader.getSnapshot>[] = [];
    const off = reader.subscribe(() => states.push(reader.getSnapshot()));
    timeline.replace(snapshot());
    await reader.refresh();
    timeline.setStatus("retrying");
    timeline.setStatus("ready");
    await reader.refresh();
    expect(reader.getSnapshot().staff).toBeUndefined();
    expect(
      states.every(
        (state) => !state.workKnown && !state.staff && !state.deliveries.length,
      ),
    ).toBe(true);
    markLive();
    await vi.waitFor(() =>
      expect(reader.getSnapshot()).toMatchObject({
        status: "ready",
        workKnown: true,
        staff: { employees: [{ agentId }] },
      }),
    );
    off();
  });

  it("publishes a fresh live post's first assignment to its current employee once", async () => {
    vi.mocked(readOfficeActiveAssignments).mockResolvedValueOnce([]);
    await enter();
    const live = vi.mocked(observeRoom).mock.calls[0][3];
    expect(live).toBeDefined();
    const post = roomMessage.parse({
      id: active.message_id,
      threadId: active.thread_id,
      version: 1,
      state: "posted",
      createdAt: new Date().toISOString(),
      author,
      body: "요청",
      workRequest: true,
      mentions: [],
      canEdit: false,
      canDelete: false,
      canHide: false,
    });
    const changes = [{ kind: "message" as const, data: post }];
    const previous = timeline.getSnapshot();
    timeline.apply(changes, "live");
    live!.onLiveCommit(previous, changes);
    const delivery = { key: active.assignment_id, agentId, receivedAt: post.createdAt, messageId: post.id };
    await vi.waitFor(() =>
      expect(reader.getSnapshot().deliveries).toEqual([delivery]),
    );
    await reader.refresh();
    expect(reader.getSnapshot().deliveries).toEqual([delivery]);
    vi.mocked(readOfficeActiveAssignments).mockResolvedValueOnce([]);
    await reader.refresh();
    expect(reader.getSnapshot().deliveries).toEqual([]);
    await reader.refresh();
    expect(reader.getSnapshot().deliveries).toEqual([]);
  });

  it("keeps confirmed work during ordinary chat and immediately strips an edited label before re-reading", async () => {
    await enter();
    const chat = roomMessage.parse({
      id: crypto.randomUUID(),
      threadId: active.thread_id,
      version: 1,
      state: "posted",
      body: "안녕하세요",
      author,
      createdAt: new Date().toISOString(),
      mentions: [],
      canEdit: false,
      canDelete: false,
      canHide: false,
    });
    timeline.apply([{ kind: "message", data: chat }], "chat");
    expect(reader.getSnapshot()).toMatchObject({
      status: "ready",
      workKnown: true,
      staff: { assignments: [active] },
    });
    timeline.apply(
      [
        {
          kind: "message",
          data: {
            ...chat,
            id: active.message_id,
            version: 2,
            state: "edited",
            body: "수정된 제목",
          },
        },
      ],
      "edit",
    );
    expect(reader.getSnapshot().staff?.assignments[0]).toMatchObject({
      assignment_id: active.assignment_id,
      status: "running",
      message_label: undefined,
      thread_id: undefined,
    });
    expect(readOfficeActiveAssignments).toHaveBeenCalledTimes(1);
    await vi.waitFor(() =>
      expect(readOfficeActiveAssignments).toHaveBeenCalledTimes(2),
    );
    expect(
      reader.getSnapshot().staff?.assignments[0]?.message_label,
    ).toBeUndefined();
  });

  it("distinguishes a server-requested roster refresh from an outage without retaining any employee or work data", async () => {
    await enter();
    timeline.clear("retrying", "snapshot-required");
    expect(reader.getSnapshot()).toEqual({
      status: "retrying",
      workKnown: false,
      deliveries: [],
      endings: [],
      replacingRoster: true,
    });
    timeline.clear("retrying");
    expect(reader.getSnapshot().replacingRoster).toBe(false);
    expect(reader.getSnapshot().staff).toBeUndefined();
    vi.mocked(readOfficeRoster).mockResolvedValueOnce(roster(false));
    timeline.replace(snapshot("new-membership"));
    markLive();
    await vi.waitFor(() =>
      expect(reader.getSnapshot().staff?.employees).toEqual([]),
    );
    expect(reader.getSnapshot().replacingRoster).toBeUndefined();
  });

  it("finishes dispatching a known intake after the server replaces the room snapshot", async () => {
    vi.mocked(readOfficeActiveAssignments).mockResolvedValue([]);
    await enter();
    const post = roomMessage.parse({
      id: active.message_id,
      threadId: active.thread_id,
      version: 1,
      state: "posted",
      body: "새 업무",
      workRequest: true,
      author,
      createdAt: new Date().toISOString(),
      mentions: [],
      canEdit: false,
      canDelete: false,
      canHide: false,
    });
    const previous = timeline.getSnapshot();
    const changes = [{ kind: "message", data: post }] as const;
    timeline.apply(changes, "new-intake");
    vi.mocked(observeRoom).mock.calls.at(-1)?.[3]?.onLiveCommit(previous, changes);
    await vi.waitFor(() => expect(reader.getSnapshot().receiptIds).toEqual([post.id]));

    timeline.clear("retrying", "snapshot-required");
    expect(reader.getSnapshot().staff).toBeUndefined();
    expect(reader.getSnapshot().deliveries).toEqual([]);
    vi.mocked(readOfficeActiveAssignments).mockResolvedValue([active]);
    timeline.replace({ ...snapshot("assigned-after-reset"), messages: [post] });
    markLive();
    await vi.waitFor(() => expect(reader.getSnapshot().deliveries).toEqual([{
      key: active.assignment_id,
      agentId,
      messageId: post.id,
      receivedAt: post.createdAt,
    }]));
    expect(reader.getSnapshot().receiptIds).toEqual([]);
    await reader.refresh();
    expect(reader.getSnapshot().deliveries).toHaveLength(1);
  });

  it("retains the last snapshot on stream admission 429 and purges it on 503, then rechecks current membership", async () => {
    await enter();
    timeline.setStatus("retrying");
    expect(reader.getSnapshot()).toMatchObject({
      status: "retrying",
      workKnown: true,
      staff: { employees: [{ agentId }], assignments: [active] },
      deliveries: [],
    });
    timeline.clear("retrying");
    expect(reader.getSnapshot().staff).toBeUndefined();
    expect(reader.getSnapshot()).toMatchObject({
      workKnown: false,
      deliveries: [],
    });
    vi.mocked(readOfficeRoster).mockResolvedValueOnce(roster(false));
    vi.mocked(readOfficeActiveAssignments).mockResolvedValueOnce([]);
    timeline.replace(snapshot("current"));
    markLive();
    await vi.waitFor(() =>
      expect(reader.getSnapshot()).toMatchObject({
        status: "ready",
        workKnown: true,
        staff: { employees: [], assignments: [] },
        deliveries: [],
      }),
    );
  });

  it("only applies saved outfits to current members and ignores late saves after they leave", async () => {
    await enter();
    const saved = {
      ...record,
      version: 4,
      appearance: { ...record.appearance, head: "crown" as const },
    };
    reader.saved(saved);
    expect(reader.getSnapshot().staff?.employees[0].record).toEqual(saved);
    reader.saved({ ...saved, agent_id: crypto.randomUUID(), version: 5 });
    expect(
      reader.getSnapshot().staff?.employees.map((employee) => employee.record),
    ).toEqual([saved]);
    vi.mocked(readOfficeRoster).mockResolvedValue(roster(false));
    await reader.refresh();
    await vi.waitFor(() =>
      expect(reader.getSnapshot().staff?.employees).toEqual([]),
    );
    reader.saved(saved);
    expect(reader.getSnapshot().staff?.employees).toEqual([]);
  });

  it.each([
    ["roster", readOfficeRoster],
    ["active work", readOfficeActiveAssignments],
  ] as const)(
    "clears all room data when %s returns access denied",
    async (_, read) => {
      await enter();
      vi.mocked(read).mockRejectedValue(
        new ApiError(404, "NOT_FOUND", "Room unavailable"),
      );
      await reader.refresh();
      await vi.waitFor(() =>
        expect(reader.getSnapshot().staff).toBeUndefined(),
      );
      expect(reader.getSnapshot()).toMatchObject({
        workKnown: false,
        deliveries: [],
      });
    },
  );

  it("discards a delayed successful refresh after the stream loses room access", async () => {
    await enter();
    let resolveRoster!: (value: ReturnType<typeof roster>) => void;
    vi.mocked(readOfficeRoster).mockReturnValueOnce(
      new Promise((resolve) => {
        resolveRoster = resolve;
      }),
    );
    const pending = reader.refresh();
    await vi.waitFor(() => expect(readOfficeRoster).toHaveBeenCalledTimes(2));
    const refreshSignal = vi.mocked(readOfficeRoster).mock.calls[1][1];
    timeline.clear("denied");
    expect(refreshSignal.aborted).toBe(true);
    resolveRoster(roster());
    await pending;
    expect(reader.getSnapshot().staff).toBeUndefined();
    expect(reader.getSnapshot()).toMatchObject({
      workKnown: false,
      deliveries: [],
    });
  });

  it("reopens a denied stream once for the same identity and reads a fresh snapshot before restoring staff", async () => {
    await enter();
    timeline.clear("denied");
    finishObservation();
    expect(reader.getSnapshot().staff).toBeUndefined();
    await vi.waitFor(() => expect(observeRoom).toHaveBeenCalledTimes(2));
    expect(reader.getSnapshot().staff).toBeUndefined();
    vi.mocked(readOfficeActiveAssignments).mockResolvedValueOnce([]);
    timeline.replace(snapshot("recovered"));
    markLive();
    await vi.waitFor(() =>
      expect(reader.getSnapshot()).toMatchObject({
        status: "ready",
        workKnown: true,
        staff: { employees: [{ agentId }], assignments: [] },
        deliveries: [],
      }),
    );
  });

  it.each([200, 401])(
    "suspends room data during shared token recovery returning %i",
    async (status) => {
      await enter();
      let finishRefresh!: (response: Response) => void;
      const pending = new Promise<Response>((resolve) => {
        finishRefresh = resolve;
      });
      const fetch = vi
        .fn()
        .mockResolvedValueOnce(new Response(null, { status: 401 }))
        .mockReturnValueOnce(pending)
        .mockResolvedValueOnce(new Response("{}"));
      vi.stubGlobal("fetch", fetch);
      const request = apiFetchResponse("/api/auth/me");
      await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
      expect(String(fetch.mock.calls[1][0])).toMatch(/\/api\/auth\/refresh$/);
      expect(reader.getSnapshot().staff).toBeUndefined();
      expect(vi.mocked(observeRoom).mock.calls[0][1].aborted).toBe(true);
      finishRefresh(new Response("{}", { status }));
      await request;
      if (status === 401) {
        expect(reader.getSnapshot()).toMatchObject({
          status: "denied",
          workKnown: false,
          deliveries: [],
        });
        expect(observeRoom).toHaveBeenCalledTimes(1);
      } else {
        await vi.waitFor(() => expect(observeRoom).toHaveBeenCalledTimes(2));
        expect(reader.getSnapshot().staff).toBeUndefined();
        timeline.replace(snapshot("renewed"));
        markLive();
        await vi.waitFor(() =>
          expect(reader.getSnapshot()).toMatchObject({
            status: "ready",
            workKnown: true,
            deliveries: [],
            staff: { employees: [{ agentId }], assignments: [active] },
          }),
        );
      }
    },
  );

  it("finishes a slow active-work read across repeated focus and visibility changes in the same organization", async () => {
    vi.mocked(readOfficeActiveAssignments).mockResolvedValueOnce([]);
    await enter();
    let release!: (rows: ActiveAssignment[]) => void;
    vi.mocked(readOfficeActiveAssignments).mockReturnValue(
      new Promise((resolve) => {
        release = resolve;
      }),
    );
    const pending = reader.refresh();
    await vi.waitFor(() =>
      expect(readOfficeActiveAssignments).toHaveBeenCalledTimes(2),
    );
    const signal = vi.mocked(readOfficeActiveAssignments).mock.calls[1][1];
    for (let i = 0; i < 3; i++) {
      window.dispatchEvent(new Event("focus"));
      document.dispatchEvent(new Event("visibilitychange"));
      await new Promise<void>((resolve) => setTimeout(resolve, 0));
    }
    expect(signal.aborted).toBe(false);
    expect(readOfficeActiveAssignments).toHaveBeenCalledTimes(2);
    expect(readOfficeRoster).toHaveBeenCalledTimes(2);
    release([active]);
    await pending;
    expect(reader.getSnapshot()).toMatchObject({
      status: "ready",
      workKnown: true,
      staff: { assignments: [active] },
    });
  });

  it("drops the current room when the active organization changes", async () => {
    await enter();
    vi.mocked(readOfficeIdentity).mockResolvedValue({
      user: "user",
      org: "other",
    });
    window.dispatchEvent(new Event("focus"));
    await vi.waitFor(() => expect(redirect).toHaveBeenCalledWith("/office/"));
    expect(reader.getSnapshot().staff).toBeUndefined();
    expect(reader.getSnapshot().workKnown).toBe(false);
    expect(readOfficeRoster).toHaveBeenCalledTimes(1);
  });

  it("purges private data before entering the back-forward cache and reobserves before restoring it", async () => {
    await enter();
    window.dispatchEvent(
      Object.assign(new Event("pagehide"), { persisted: true }),
    );
    expect(reader.getSnapshot().staff).toBeUndefined();
    expect(vi.mocked(observeRoom).mock.calls[0][1].aborted).toBe(true);
    window.dispatchEvent(
      Object.assign(new Event("pageshow"), { persisted: true }),
    );
    await vi.waitFor(() => expect(observeRoom).toHaveBeenCalledTimes(2));
    expect(reader.getSnapshot().staff).toBeUndefined();
    vi.mocked(readOfficeRoster).mockResolvedValueOnce(roster(false));
    vi.mocked(readOfficeActiveAssignments).mockResolvedValueOnce([]);
    timeline.replace(snapshot("fresh-after-back"));
    markLive();
    await vi.waitFor(() =>
      expect(reader.getSnapshot()).toMatchObject({
        status: "ready",
        workKnown: true,
        deliveries: [],
        staff: { employees: [], assignments: [] },
      }),
    );
  });

  it("unsubscribes individual consumers and aborts observation and refresh listeners on unmount", async () => {
    const update = vi.fn();
    const unsubscribe = reader.subscribe(update);
    await enter();
    expect(update).toHaveBeenCalled();
    unsubscribe();
    update.mockClear();
    timeline.setStatus("retrying");
    expect(update).not.toHaveBeenCalled();
    close();
    expect(vi.mocked(observeRoom).mock.calls[0][1].aborted).toBe(true);
    window.dispatchEvent(new Event("focus"));
    timeline.replace(snapshot("late"));
    await Promise.resolve();
    expect(readOfficeRoster).toHaveBeenCalledTimes(1);
  });
});
