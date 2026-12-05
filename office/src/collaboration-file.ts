import { ApiError } from "@moldy/room-client/api-errors";
import { readPublishedRoomFiles } from "@moldy/room-client/room-file";
import type { OfficePublication } from "./room-collaboration";

/** The timeline item version and the immutable file version ID are independent. */
export async function resolveFilePublication(
  roomId: string,
  row: OfficePublication,
  signal: AbortSignal,
): Promise<{ kind: "file"; fileVersionId: string; name: string } | null> {
  signal.throwIfAborted();
  if (row.kind !== "file" || !row.canOpen || !row.fileVersionId) return null;
  const fileVersionId = row.fileVersionId;
  try {
    const { items } = await readPublishedRoomFiles(roomId, signal);
    signal.throwIfAborted();
    const matches = items.filter((item) => item.id === fileVersionId);
    if (matches.length !== 1) return null;
    return { kind: "file", fileVersionId, name: matches[0].name };
  } catch (error) {
    signal.throwIfAborted();
    if (
      error instanceof ApiError &&
      (error.status === 403 || error.status === 404)
    )
      return null;
    throw error;
  }
}
