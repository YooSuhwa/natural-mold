import { apiFetch, ApiError } from "@moldy/room-client/api-client";
import {
  currentOrgScope,
  signalForOrgScope,
} from "@moldy/room-client/org-scope-signal";
import { readRoomHistory } from "@moldy/room-client/room-client";
import {
  readRoomPage,
  RoomReadDenied,
} from "@moldy/room-client/room-observation";
import type { RoomPage } from "@moldy/room-client/room-types";
import type { OfficeApproval, OfficeBoardExchange } from "./room-collaboration";

function sourceUrl(
  roomId: string,
  threadId: string,
  messageId: string,
  assignmentId?: string,
) {
  const params = new URLSearchParams({ thread: threadId, msg: messageId });
  if (assignmentId) params.set("panel", "assignment:" + assignmentId);
  return "/projects/" + encodeURIComponent(roomId) + "?" + params;
}

async function checkedSource(
  roomId: string,
  lifetime: AbortSignal,
  resolve: (signal: AbortSignal) => Promise<string | null>,
) {
  const signal =
    signalForOrgScope(
      currentOrgScope(),
      "/api/rooms/" + encodeURIComponent(roomId),
      lifetime,
    ) ?? lifetime;
  signal.throwIfAborted();
  try {
    const url = await resolve(signal);
    signal.throwIfAborted();
    return url;
  } catch (error) {
    signal.throwIfAborted();
    if (
      error instanceof RoomReadDenied ||
      (error instanceof ApiError &&
        [401, 403, 404, 409, 410].includes(error.status))
    )
      return null;
    throw error;
  }
}

function readableMessage(page: RoomPage, id: string) {
  return page.messages.find(
    (m) =>
      m.id === id && (m.state === "posted" || m.state === "edited") && m.body,
  );
}

export async function readAssignmentSource(
  roomId: string,
  assignmentId: string,
  signal: AbortSignal,
) {
  const path =
    "/api/rooms/" +
    encodeURIComponent(roomId) +
    "/assignments/" +
    encodeURIComponent(assignmentId) +
    "/snapshot";
  const data = await apiFetch<unknown>(path, { signal, cache: "no-store" });
  signal.throwIfAborted();
  return readRoomPage({ roomId, assignmentId }, data);
}

export function resolveBoardSource(
  roomId: string,
  row: OfficeBoardExchange,
  lifetime: AbortSignal,
): Promise<string | null> {
  return checkedSource(roomId, lifetime, async (signal) => {
    if (!row.canOpen) return null;
    const around = { direction: "around", value: row.messageId } as const;
    const room = { roomId, assignmentId: null };
    const publicPage = await readRoomHistory(room, around, signal, {
      limit: 1,
    });
    const message = readableMessage(publicPage, row.messageId);
    if (!message) return null;

    const thread = { ...room, threadId: message.threadId };
    let page = await readRoomHistory(thread, around, signal, { limit: 100 });
    if (!readableMessage(page, row.messageId)) return null;
    let parent = page.assignments.find((a) => a.id === row.assignmentId);
    // Work begins after its request message and may follow many other thread events.
    const visited = new Set<string>();
    while (!parent && page.afterCursor && !visited.has(page.afterCursor)) {
      const cursor = page.afterCursor;
      visited.add(cursor);
      page = await readRoomHistory(
        thread,
        { direction: "after", value: cursor },
        signal,
        { limit: 100 },
      );
      parent = page.assignments.find((a) => a.id === row.assignmentId);
    }
    if (
      !parent ||
      parent.requestId !== row.requestId ||
      parent.taskId !== row.taskId ||
      parent.attemptNo !== row.attemptNo ||
      parent.messageId !== row.messageId ||
      parent.version < row.version
    )
      return null;
    const exchange = parent.peerExchanges?.find((peer) => peer.id === row.id);
    if (!exchange) return null;

    // A private selection must still point at the same permitted child.
    if (row.detailAssignmentId) {
      if (exchange.detailAssignmentId !== row.detailAssignmentId) return null;
      const detail = await readAssignmentSource(
        roomId,
        row.detailAssignmentId,
        signal,
      );
      if (
        !detail.assignments.some(
          (a) =>
            a.id === row.detailAssignmentId &&
            a.detailAllowed &&
            a.requestId === row.requestId &&
            a.messageId === row.messageId,
        )
      )
        return null;
    }
    return sourceUrl(
      roomId,
      thread.threadId,
      row.messageId,
      row.detailAssignmentId,
    );
  });
}

export function resolveApprovalSource(
  roomId: string,
  row: OfficeApproval,
  lifetime: AbortSignal,
): Promise<string | null> {
  return checkedSource(roomId, lifetime, async (signal) => {
    if (!row.canOpen) return null;
    const thread = { roomId, assignmentId: null, threadId: row.threadId };
    const page = await readRoomHistory(
      thread,
      { direction: "around", value: row.messageId },
      signal,
      { limit: 1 },
    );
    if (!readableMessage(page, row.messageId)) return null;
    const detail = await readAssignmentSource(roomId, row.assignmentId, signal);
    const current = detail.assignments.find((a) => a.id === row.assignmentId);
    if (
      !current?.detailAllowed ||
      current.messageId !== row.messageId ||
      current.status !== "waiting"
    )
      return null;
    const pending = detail.items.some(
      (item) =>
        item.kind === "wait" &&
        item.id === row.id &&
        item.assignmentId === row.assignmentId &&
        item.status === "pending" &&
        item.waitReason === "approval" &&
        item.canDecide === true &&
        item.approval?.approvalId === row.id,
    );
    return pending
      ? sourceUrl(roomId, row.threadId, row.messageId, row.assignmentId)
      : null;
  });
}
