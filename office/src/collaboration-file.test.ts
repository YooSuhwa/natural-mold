import { afterEach, expect, it, vi } from "vitest";
import { apiFetch } from "@moldy/room-client/api-client";
import { ApiError } from "@moldy/room-client/api-errors";
import {
  beginOrgSwitch,
  finishOrgSwitch,
} from "@moldy/room-client/org-scope-signal";
import { resolveFilePublication } from "./collaboration-file";
import type { OfficePublication } from "./room-collaboration";

vi.mock("@moldy/room-client/api-client", () => ({ apiFetch: vi.fn() }));
const roomId = crypto.randomUUID();
const versionId = crypto.randomUUID();
const file = {
  id: versionId,
  file_id: crypto.randomUUID(),
  version: 2,
  name: "공개.md",
  media_type: "text/markdown",
  byte_size: 8,
  sha256: "f".repeat(64),
  created_at: "2026-12-05T01:23:45Z",
  source_kind: "shared_result",
  author: null,
  related_assignment_id: crypto.randomUUID(),
  can_revoke: false,
};
const row: OfficePublication = {
  kind: "file",
  id: crypto.randomUUID(),
  itemId: crypto.randomUUID(),
  version: 15,
  fileVersionId: versionId,
  canOpen: true,
  name: "오래된 이름.md",
};
const next = { ...file, id: crypto.randomUUID(), version: 3, name: "나중.md" };
const signal = () => new AbortController().signal;

afterEach(() => vi.mocked(apiFetch).mockReset());

it("resolves the published version ID even after a later version of the same file is registered", async () => {
  vi.mocked(apiFetch).mockResolvedValue({ items: [next, file] });
  await expect(resolveFilePublication(roomId, row, signal())).resolves.toEqual({
    kind: "file",
    fileVersionId: versionId,
    name: file.name,
  });
  expect(apiFetch).toHaveBeenCalledWith(
    "/api/rooms/" + roomId + "/files",
    expect.objectContaining({ cache: "no-store" }),
  );
});

it("does not substitute the latest version, a logical file ID, or ambiguous metadata", async () => {
  vi.mocked(apiFetch).mockResolvedValue({ items: [next] });
  await expect(
    resolveFilePublication(roomId, row, signal()),
  ).resolves.toBeNull();
  await expect(
    resolveFilePublication(
      roomId,
      { ...row, fileVersionId: file.file_id },
      signal(),
    ),
  ).resolves.toBeNull();
  vi.mocked(apiFetch).mockResolvedValue({ items: [file, file] });
  await expect(
    resolveFilePublication(roomId, row, signal()),
  ).resolves.toBeNull();
});

it("rejects candidate-only metadata from the public list and skips redacted publications", async () => {
  await expect(
    resolveFilePublication(roomId, { ...row, canOpen: false }, signal()),
  ).resolves.toBeNull();
  await expect(
    resolveFilePublication(
      roomId,
      { ...row, fileVersionId: undefined },
      signal(),
    ),
  ).resolves.toBeNull();
  expect(apiFetch).not.toHaveBeenCalled();
  const candidate = {
    id: file.id,
    file_id: file.file_id,
    version: file.version,
    name: file.name,
    media_type: file.media_type,
    byte_size: file.byte_size,
    sha256: file.sha256,
    created_at: file.created_at,
  };
  vi.mocked(apiFetch).mockResolvedValue({ items: [candidate] });
  await expect(resolveFilePublication(roomId, row, signal())).rejects.toThrow();
  expect(apiFetch).toHaveBeenCalledTimes(1);
});

it("drops a vanished file or room, and discards a response delivered after an org switch", async () => {
  vi.mocked(apiFetch).mockRejectedValueOnce(
    new ApiError(404, "NOT_FOUND", "Unavailable"),
  );
  await expect(
    resolveFilePublication(roomId, row, signal()),
  ).resolves.toBeNull();
  vi.mocked(apiFetch).mockImplementationOnce(async () => {
    beginOrgSwitch();
    return { items: [file] };
  });
  try {
    await expect(
      resolveFilePublication(roomId, row, signal()),
    ).rejects.toThrow();
  } finally {
    finishOrgSwitch();
  }
});
