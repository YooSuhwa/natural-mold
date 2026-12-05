import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ApiError, apiFetch } from "@moldy/room-client/api-client";
import {
  readAppearance,
  type AppearanceRecord,
} from "@moldy/room-client/appearance";
import { StudioStaff, assignSlots } from "./studio-staff";

vi.mock("@moldy/room-client/api-client", async (original) => ({
  ...(await original<typeof import("@moldy/room-client/api-client")>()),
  apiFetch: vi.fn(),
}));
vi.mock("@moldy/room-client/appearance", () => ({ readAppearance: vi.fn() }));

describe("linked studio staff", () => {
  let org: string;
  let close: (() => void) | undefined;
  beforeEach(() => {
    org = "company-a";
    vi.stubGlobal(
      "window",
      Object.assign(new EventTarget(), { setInterval, clearInterval }),
    );
    vi.stubGlobal(
      "document",
      Object.assign(new EventTarget(), { visibilityState: "visible" }),
    );
    vi.mocked(apiFetch).mockImplementation(async (path) => {
      if (path === "/api/auth/me") return { id: "user" };
      if (path === "/api/me/organizations")
        return [{ id: org, is_active: true, tenant_status: "active" }];
      if (path.endsWith("/participants"))
        return { agents: [{ agent_id: "a" }, { agent_id: "hidden" }] };
      if (path.endsWith("/authors"))
        return {
          participants: [
            { id: "a", kind: "agent", displayName: "Agent" },
            { id: "u", kind: "user", displayName: "User" },
          ],
        };
      throw new Error(path);
    });
    vi.mocked(readAppearance).mockImplementation(async (_, id) => ({
      agent_id: id,
      version: 0,
      appearance: null,
      can_edit: true,
    }));
  });
  afterEach(() => {
    close?.();
    vi.resetAllMocks();
    vi.unstubAllGlobals();
  });
  it("preserves existing employees' slot across roster changes and fills the freed seat", () => {
    const roster = ["d", "a", "c"].map((id) => ({ id, name: id }));
    expect(assignSlots(roster, ["c", "b", "a"], 3).map((a) => a?.id)).toEqual([
      "c",
      "d",
      "a",
    ]);
  });
  it("does not read appearances for hidden participants, or persist a default during entry", async () => {
    const staff = new StudioStaff("room", 6);
    close = staff.open();
    await vi.waitFor(() => expect(staff.getSnapshot().status).toBe("ready"));
    expect(staff.getSnapshot().slots.map((a) => a?.id ?? null)).toEqual([
      "a",
      null,
      null,
      null,
      null,
      null,
    ]);
    expect(readAppearance).toHaveBeenCalledTimes(1);
    expect(
      vi
        .mocked(apiFetch)
        .mock.calls.every(
          ([, options]) => !options?.method || options.method === "GET",
        ),
    ).toBe(true);
  });
  it("purges the linked scene after a room access denial or change of organization", async () => {
    const staff = new StudioStaff("room", 6);
    close = staff.open();
    await vi.waitFor(() => expect(staff.getSnapshot().status).toBe("ready"));
    vi.mocked(readAppearance).mockRejectedValueOnce(
      new ApiError(404, "ROOM_NOT_FOUND", "Denied"),
    );
    await staff.refresh();
    expect(staff.getSnapshot()).toEqual({
      status: "denied",
      slots: [],
      roster: [],
    });
    await staff.refresh();
    expect(staff.getSnapshot().status).toBe("ready");
    org = "company-b";
    await staff.refresh();
    expect(staff.getSnapshot()).toEqual({
      status: "denied",
      slots: [],
      roster: [],
    });
  });
  it("keeps an open editor's employee across failed polls until room access is reverified", async () => {
    const staff = new StudioStaff("room", 6);
    close = staff.open();
    await vi.waitFor(() => expect(staff.getSnapshot().status).toBe("ready"));
    const loaded = staff.getSnapshot();
    vi.mocked(readAppearance).mockRejectedValueOnce(
      new TypeError("network unavailable"),
    );
    await staff.refresh();
    expect(staff.getSnapshot()).toEqual({ ...loaded, status: "stale" });
    vi.mocked(readAppearance).mockRejectedValueOnce(
      new ApiError(503, "unavailable", "Unavailable"),
    );
    await staff.refresh();
    expect(staff.getSnapshot().slots).toBe(loaded.slots);
    expect(staff.getSnapshot().status).toBe("stale");
    await staff.refresh();
    expect(staff.getSnapshot().status).toBe("ready");
    vi.mocked(readAppearance).mockRejectedValueOnce(
      new TypeError("network unavailable"),
    );
    await staff.refresh();
    org = "company-b";
    await staff.refresh();
    expect(staff.getSnapshot()).toEqual({
      status: "denied",
      slots: [],
      roster: [],
    });
  });
  it("discards deferred reads after the editor reports denial", async () => {
    let finish: ((record: AppearanceRecord) => void) | undefined;
    vi.mocked(readAppearance).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    const staff = new StudioStaff("room", 6);
    close = staff.open();
    await vi.waitFor(() => expect(finish).toBeDefined());
    staff.deny();
    finish!({ agent_id: "a", can_edit: true, version: 1, appearance: null });
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(staff.getSnapshot()).toEqual({
      status: "denied",
      slots: [],
      roster: [],
    });
  });
});
