import { ApiError } from "@moldy/room-client/api-client";
import { withOrgScopeSignal } from "@moldy/room-client/org-scope-signal";
import { readRoomHistory } from "@moldy/room-client/room-client";
import { RoomReadDenied } from "@moldy/room-client/room-observation";
import { resolveFilePublication } from "./collaboration-file";
import {
  readAssignmentSource,
  resolveApprovalSource,
  resolveBoardSource,
} from "./collaboration-source";
import {
  findRoomObject,
  type OfficeHandoff,
  type OfficeRoomCollaboration,
  type OfficeRoomObject,
} from "./room-collaboration";

export type CollaborationTarget =
  | { kind: "room"; href: string }
  | { kind: "file"; fileVersionId: string; name?: string };

type ResultRef = { resultId: string; version: number };

function sameResult(a: ResultRef, b: ResultRef) {
  return a.resultId === b.resultId && a.version === b.version;
}

async function resolveHandoff(
  roomId: string,
  row: OfficeHandoff,
  signal: AbortSignal,
  material?: ResultRef,
) {
  if (material && !row.materials.some((ref) => sameResult(ref, material)))
    return null;
  const page = await readAssignmentSource(roomId, row.assignmentId, signal);
  signal.throwIfAborted();
  const recipient = page.assignments.find((a) => a.id === row.assignmentId);
  const handoff = recipient?.handoff;
  if (
    !recipient?.detailAllowed ||
    recipient.requestId !== row.requestId ||
    recipient.taskId !== row.taskId ||
    recipient.attemptNo !== row.attemptNo ||
    recipient.version !== row.version ||
    recipient.status !== row.status ||
    !handoff ||
    handoff.resultId !== row.resultId ||
    handoff.version !== row.resultVersion ||
    handoff.purpose !== row.purpose
  )
    return null;
  const materials = handoff.materials ?? [];
  if (
    materials.length !== row.materials.length ||
    !materials.every((ref, i) => sameResult(ref, row.materials[i]))
  )
    return null;
  // The result itself can remain public after access to this recipient's envelope is revoked.
  return publishedResult(roomId, material ?? handoff, signal);
}

async function publishedResult(
  roomId: string,
  ref: ResultRef,
  signal: AbortSignal,
  itemVersion?: number,
): Promise<CollaborationTarget | null> {
  const page = await readRoomHistory(
    { roomId, assignmentId: null },
    { direction: "around", value: ref.resultId },
    signal,
    { limit: 1 },
  );
  signal.throwIfAborted();
  const item = page.items.find(
    (item) => item.kind === "result" && item.id === ref.resultId,
  );
  if (
    page.roomId !== roomId ||
    page.assignmentId !== null ||
    !item ||
    item.status !== "published" ||
    item.messageId !== ref.resultId ||
    item.resultVersion !== ref.version ||
    (itemVersion !== undefined && item.version !== itemVersion)
  ) {
    return null;
  }
  // A late publication increments the timeline item revision. The message retains
  // the pinned result version; its freshly authorized projection supplies the thread.
  const msg = page.messages.find((message) => message.id === item.messageId);
  if (
    !msg ||
    !msg.threadId ||
    msg.version !== ref.version ||
    !msg.body ||
    msg.body !== item.body ||
    (msg.state !== "posted" && msg.state !== "edited")
  )
    return null;
  const query = new URLSearchParams({ thread: msg.threadId, msg: msg.id });
  return {
    kind: "room",
    href: "/projects/" + encodeURIComponent(roomId) + "?" + query,
  };
}

export async function resolveCollaborationTarget(
  roomId: string,
  selection: OfficeRoomObject,
  current: OfficeRoomCollaboration,
  lifetime: AbortSignal,
  material?: ResultRef,
): Promise<CollaborationTarget | null> {
  const signal =
    withOrgScopeSignal("/api/rooms/" + encodeURIComponent(roomId), lifetime) ??
    lifetime;
  signal.throwIfAborted();
  if (material && selection.kind !== "handoff") return null;
  const { kind, id } = selection;
  try {
    switch (kind) {
      case "handoff": {
        const row = findRoomObject(current, { kind, id });
        if (!row?.canOpen) return null;
        return await resolveHandoff(roomId, row, signal, material);
      }
      case "published": {
        const row = findRoomObject(current, { kind, id });
        if (!row?.canOpen) return null;
        if (row.kind === "file") {
          const file = await resolveFilePublication(roomId, row, signal);
          signal.throwIfAborted();
          return file;
        }
        if (row.resultVersion === undefined) return null;
        return await publishedResult(
          roomId,
          { resultId: row.itemId, version: row.resultVersion },
          signal,
          row.version,
        );
      }
      case "board": {
        const row = findRoomObject(current, { kind, id });
        if (!row?.canOpen) return null;
        const href = await resolveBoardSource(roomId, row, signal);
        signal.throwIfAborted();
        return href ? { kind: "room", href } : null;
      }
      case "approval": {
        const row = findRoomObject(current, { kind, id });
        if (!row?.canOpen) return null;
        const href = await resolveApprovalSource(roomId, row, signal);
        signal.throwIfAborted();
        return href ? { kind: "room", href } : null;
      }
    }
  } catch (error) {
    signal.throwIfAborted();
    if (
      error instanceof RoomReadDenied ||
      (error instanceof ApiError && [401, 403, 404, 410].includes(error.status))
    )
      return null;
    throw error;
  }
}
