import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "@moldy/room-client/api-client";
import { readOfficeHistoricalAssignments } from "@moldy/room-client/office-history";

vi.mock("@moldy/room-client/api-client", () => ({ apiFetch: vi.fn() }));

const room = crypto.randomUUID();
const agent = crypto.randomUUID();
const peer = crypto.randomUUID();
const fetch = vi.mocked(apiFetch);

function actor(id: string) {
  return {
    v: 1,
    kind: "agent",
    id,
    displayName: "직원",
    isSelf: false,
    avatarRef: `/api/rooms/${room}/authors/agent/${id}/avatar`,
  };
}

function assignment(id: string) {
  return {
    id,
    requestId: crypto.randomUUID(),
    messageId: crypto.randomUUID(),
    taskId: crypto.randomUUID(),
    attemptNo: 1,
    version: 4,
    status: "completed",
    assignee: actor(agent),
    peerExchanges: [
      { id: crypto.randomUUID(), recipient: actor(peer), replied: true },
    ],
    detailAllowed: true,
    canCancel: false,
    canPublish: false,
    canRetry: false,
    planStep: { purpose: "review", output: "contribution", state: "completed" },
    handoff: { resultId: crypto.randomUUID(), version: 2, purpose: "review" },
  };
}

function read(ids: string[], signal = new AbortController().signal) {
  return readOfficeHistoricalAssignments(room, ids, signal);
}

function deferred() {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { pending, release };
}

describe("authorized historical office collaboration", () => {
  beforeEach(() => fetch.mockReset());

  it("skips an empty list and rejects invalid or duplicate IDs before any read", async () => {
    const id = crypto.randomUUID();
    await expect(read([])).resolves.toEqual([]);
    await expect(read([id, id])).rejects.toThrow();
    await expect(
      read([
        ...Array.from({ length: 50 }, () => crypto.randomUUID()),
        "invalid",
      ]),
    ).rejects.toThrow();
    await expect(
      readOfficeHistoricalAssignments(
        "invalid",
        [id],
        new AbortController().signal,
      ),
    ).rejects.toThrow();
    expect(fetch).not.toHaveBeenCalled();
  });

  it("requests up to fifty IDs at a time, preserving request order and omitting rows without access", async () => {
    const ids = Array.from({ length: 51 }, () => crypto.randomUUID());
    const gate = deferred();
    fetch
      .mockReturnValueOnce(
        gate.pending.then(() => ({
          assignments: [assignment(ids[48]), assignment(ids[2])],
        })),
      )
      .mockResolvedValueOnce({ assignments: [assignment(ids[50])] });
    const result = read(ids);
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(1));
    gate.release();
    expect((await result).map((row) => row.id)).toEqual([
      ids[2],
      ids[48],
      ids[50],
    ]);
    expect(fetch).toHaveBeenCalledTimes(2);
    const batches = fetch.mock.calls.map(([path, options]) => {
      const url = new URL(path, "http://office.test");
      expect(url.pathname).toBe(`/api/rooms/${room}/office-collaboration`);
      expect(options?.method ?? "GET").toBe("GET");
      return url.searchParams.get("assignment_ids")?.split(",");
    });
    expect(batches).toEqual([ids.slice(0, 50), ids.slice(50)]);
  });

  it("keeps a visible peer exchange after removing detail-only fields and out-of-scope photos", async () => {
    const publicRow = assignment(crypto.randomUUID());
    const permitted = assignment(crypto.randomUUID());
    publicRow.detailAllowed = false;
    publicRow.assignee.avatarRef = `/api/rooms/${crypto.randomUUID()}/authors/agent/${agent}/avatar`;
    publicRow.peerExchanges[0].recipient.avatarRef = actor(agent).avatarRef;
    fetch.mockResolvedValueOnce({ assignments: [publicRow, permitted] });
    const [summary, detail] = await read([publicRow.id, permitted.id]);
    expect(summary.planStep).toBeUndefined();
    expect(summary.handoff).toBeUndefined();
    expect(summary.assignee.avatarRef).toBeUndefined();
    expect(summary.peerExchanges?.[0]).toMatchObject({
      recipient: { id: peer },
      replied: true,
    });
    expect(summary.peerExchanges?.[0].recipient.avatarRef).toBeUndefined();
    expect(detail.handoff).toEqual(permitted.handoff);
    expect(detail.planStep).toEqual(permitted.planStep);
    expect(detail.assignee.avatarRef).toBe(actor(agent).avatarRef);
    expect(detail.peerExchanges?.[0].recipient.avatarRef).toBe(
      actor(peer).avatarRef,
    );
  });

  it.each(["question", "reply"])(
    "rejects a %s transcript in a historical summary",
    async (field) => {
      const row = assignment(crypto.randomUUID());
      fetch.mockResolvedValueOnce({
        assignments: [
          {
            ...row,
            peerExchanges: [{ ...row.peerExchanges[0], [field]: "상세 내용" }],
          },
        ],
      });
      await expect(read([row.id])).rejects.toThrow();
    },
  );

  it("rejects invalid, unrequested and duplicate response identifiers", async () => {
    const id = crypto.randomUUID();
    for (const responseIds of [["invalid"], [crypto.randomUUID()], [id, id]]) {
      fetch.mockResolvedValueOnce({ assignments: responseIds.map(assignment) });
      await expect(read([id])).rejects.toThrow();
    }
  });

  it("rejects a requested ID returned in a different batch", async () => {
    const ids = Array.from({ length: 51 }, () => crypto.randomUUID());
    fetch
      .mockResolvedValueOnce({ assignments: [] })
      .mockResolvedValueOnce({ assignments: [assignment(ids[0])] });
    await expect(read(ids)).rejects.toThrow();
  });

  it("discards earlier batches when an outstanding read completes after cancellation", async () => {
    const ids = Array.from({ length: 51 }, () => crypto.randomUUID());
    const gate = deferred();
    const controller = new AbortController();
    fetch
      .mockResolvedValueOnce({ assignments: [assignment(ids[0])] })
      .mockReturnValueOnce(
        gate.pending.then(() => ({ assignments: [assignment(ids[50])] })),
      );
    const result = read(ids, controller.signal);
    await vi.waitFor(() => expect(fetch).toHaveBeenCalledTimes(2));
    controller.abort();
    gate.release();
    await expect(result).rejects.toMatchObject({ name: "AbortError" });
  });
});
