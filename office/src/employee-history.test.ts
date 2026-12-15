import { afterEach, describe, expect, it, vi } from "vitest";
import { readOfficeAgentHistory, readOfficeWorkRecord } from "@moldy/room-client/office-work-record";

const room = crypto.randomUUID();
const agent = crypto.randomUUID();
const work = crypto.randomUUID();

describe("Office staff history", () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("respects the room admission delay and retries the same read", async () => {
    vi.useFakeTimers();
    const busy = new Response(null, { status: 429, headers: { "Retry-After": "1" } });
    const page = { items: [], has_more: false };
    const get = vi.fn().mockResolvedValueOnce(busy).mockResolvedValueOnce(Response.json(page));
    vi.stubGlobal("fetch", get);
    const request = readOfficeAgentHistory(room, agent, false, 10, new AbortController().signal);
    await vi.advanceTimersByTimeAsync(999);
    expect(get).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(100);
    expect(await request).toEqual(page);
    expect(get).toHaveBeenCalledTimes(2);
    expect(get.mock.calls[1][0]).toBe(get.mock.calls[0][0]);
    expect(get.mock.calls[1][0]).toContain(`/api/rooms/${room}/agents/${agent}/assignments?current=false&offset=10&limit=10`);
  });

  it("cancels a busy lookup when the log closes", async () => {
    vi.useFakeTimers();
    const get = vi.fn().mockResolvedValue(new Response(null, { status: 503 }));
    vi.stubGlobal("fetch", get);
    const controller = new AbortController();
    const request = readOfficeWorkRecord(room, work, 1, controller.signal);
    const done = expect(request).rejects.toMatchObject({ name: "AbortError" });
    await vi.advanceTimersByTimeAsync(40);
    controller.abort();
    await vi.advanceTimersByTimeAsync(1500);
    await done;
    expect(get).toHaveBeenCalledTimes(1);
  });

  it("never retries denied access or accepts a different attempt", async () => {
    const page = { assignment_id: work, attempt_no: 2, moments: [], runs: [] };
    const get = vi.fn().mockResolvedValueOnce(new Response(null, { status: 403 }))
      .mockResolvedValueOnce(Response.json(page));
    vi.stubGlobal("fetch", get);
    const signal = new AbortController().signal;
    await expect(readOfficeAgentHistory(room, agent, true, 0, signal)).rejects.toThrow();
    expect(get).toHaveBeenCalledTimes(1);
    await expect(readOfficeWorkRecord(room, work, 1, signal)).rejects.toThrow("Unexpected");
    expect(get.mock.calls[1][0]).toContain(`/api/rooms/${room}/assignments/${work}/office-record?attempt_no=1`);
  });
});
