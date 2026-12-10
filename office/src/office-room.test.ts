import { beforeEach, describe, expect, it, vi } from "vitest";
import { apiFetch } from "@moldy/room-client/api-client";
import { defaultAppearance } from "@moldy/room-client/appearance";
import {
  readRoomActiveAssignments,
  readRoomStaff,
} from "@moldy/room-client/room-active";
import {
  parseOfficeRoster,
  readOfficeActiveAssignments,
  readOfficeRoster,
} from "@moldy/room-client/office-room";

vi.mock("@moldy/room-client/api-client", () => ({ apiFetch: vi.fn() }));

const room = crypto.randomUUID();
const first = crypto.randomUUID();
const second = crypto.randomUUID();
const former = crypto.randomUUID();
const user = crypto.randomUUID();
const base = `/api/rooms/${room}`;

function participant(kind: "agent" | "user", id: string, name: string) {
  return {
    v: 1,
    kind,
    id,
    displayName: name,
    isSelf: kind === "user",
    canMention: true,
    canRequest: kind === "agent",
    avatarRef: `${base}/authors/${kind}/${id}/avatar?v=0123456789abcdef`,
  };
}

function response() {
  return {
    room_name: "우리 사무실",
    permissions: ["can_view", "can_manage"],
    read_only: false,
    participants: [
      participant("user", user, "윤"),
      participant("agent", first, "민"),
      participant("agent", second, "준"),
    ],
    agents: [
      { agent_id: former, role: "member", availability: "unavailable" },
      { agent_id: second, role: "reviewer", availability: "available" },
      { agent_id: first, role: "writer", availability: "available" },
    ],
    appearances: [
      { agent_id: second, version: 0, appearance: null, can_edit: false },
      {
        agent_id: first,
        version: 3,
        appearance: {
          tint: "#8888FF",
          head: "mailcap",
          shape: "mini",
          hand: "retired",
        },
        can_edit: true,
      },
    ],
  };
}

describe("visible employees in an office room", () => {
  it("joins saved outfits and memberships by agent ID, preserving roster order", () => {
    const payload = response();
    const result = parseOfficeRoster(room, payload);
    expect(result.employees.map((employee) => employee.agentId)).toEqual([
      first,
      second,
    ]);
    expect(result.authors.map((author) => author.id)).toEqual([
      user,
      first,
      second,
    ]);
    expect(result.agents).toEqual(payload.agents);
    expect(result.employees[0]).toMatchObject({
      name: "민",
      role: "writer",
      author: { avatarRef: payload.participants[1].avatarRef },
      record: {
        version: 3,
        appearance: {
          tint: "#8888ff",
          head: "mailcap",
          shape: "mini",
          hand: defaultAppearance(first).hand,
        },
      },
    });
    expect(result.employees[1].record).toEqual(payload.appearances[0]);
    expect(result.roomName).toBe(payload.room_name);
    expect(result.permissions).toEqual(payload.permissions);
  });

  it("drops photos belonging to another employee or room, and respects read-only access", () => {
    const payload = response();
    payload.read_only = true;
    payload.participants[0].avatarRef = payload.participants[2].avatarRef;
    payload.participants[1].avatarRef = `https://example.org/photo/${first}`;
    payload.participants[2].avatarRef =
      payload.participants[2].avatarRef.replace(room, user);
    const { authors, employees, readOnly } = parseOfficeRoster(room, payload);
    expect(readOnly).toBe(true);
    expect(
      authors.every(
        (author) =>
          !author.avatarRef && !author.canMention && !author.canRequest,
      ),
    ).toBe(true);
    expect(employees.every((employee) => !employee.record.can_edit)).toBe(true);
  });

  it("accepts an empty office and historical memberships without constructing a character", () => {
    const payload = response();
    const result = parseOfficeRoster(room, {
      ...payload,
      room_name: null,
      participants: [],
      appearances: [],
      agents: [payload.agents[0]],
    });
    expect(result.employees).toEqual([]);
    expect(result.roomName).toBeNull();
  });

  it("rejects missing access, mixed IDs, duplicate identities and incomplete live employees", () => {
    const payload = response();
    for (const changes of [
      { permissions: [] },
      { appearances: [payload.appearances[0]] },
      { appearances: [...payload.appearances, payload.appearances[0]] },
      {
        appearances: [
          ...payload.appearances,
          { ...payload.appearances[0], agent_id: user },
        ],
      },
      {
        appearances: [
          { ...payload.appearances[0], agent_id: former },
          payload.appearances[1],
        ],
      },
      { participants: [...payload.participants, payload.participants[0]] },
      { agents: payload.agents.filter((agent) => agent.agent_id !== first) },
      { agents: [...payload.agents, { ...payload.agents[2], agent_id: user }] },
    ])
      expect(() =>
        parseOfficeRoster(room, { ...payload, ...changes }),
      ).toThrow();
  });
});

describe("independent office reads", () => {
  beforeEach(() => vi.resetAllMocks());

  it("retains a valid roster when reading active assignments fails, with two GETs total", async () => {
    const signal = new AbortController().signal;
    vi.mocked(apiFetch)
      .mockResolvedValueOnce(response())
      .mockRejectedValueOnce(new Error("offline"));
    const [staff, work] = await Promise.allSettled([
      readOfficeRoster(room, signal),
      readOfficeActiveAssignments(room, signal),
    ]);
    expect(staff).toMatchObject({
      status: "fulfilled",
      value: { roomName: "우리 사무실" },
    });
    expect(work.status).toBe("rejected");
    expect(vi.mocked(apiFetch).mock.calls).toEqual([
      [`${base}/office-roster`, { signal, cache: "no-store" }],
      [
        `${base}/assignments?active=true&include_decisions=true&include_collaboration=true`,
        { signal, cache: "no-store" },
      ],
    ]);
  });

  it("keeps the original active assignments request for the shared room reader", async () => {
    const signal = new AbortController().signal;
    vi.mocked(apiFetch)
      .mockResolvedValueOnce({ participants: [] })
      .mockResolvedValueOnce({ agents: [] })
      .mockResolvedValueOnce({ items: [] });
    await readRoomStaff(room, signal);
    expect(vi.mocked(apiFetch).mock.calls.map(([path]) => path)).toEqual([
      `${base}/authors`,
      `${base}/participants`,
      `${base}/assignments?active=true`,
    ]);
  });

  const recipient = {
    v: 1,
    kind: "agent",
    id: second,
    displayName: "준",
    isSelf: false,
  };
  const exchange = {
    id: crypto.randomUUID(),
    recipient: { ...recipient, avatarRef: "/different-room/photo" },
    replied: true,
    repliedAt: new Date().toISOString(),
    detailAssignmentId: crypto.randomUUID(),
  };
  const handoff = {
    resultId: crypto.randomUUID(),
    version: 3,
    purpose: "review",
    materials: [{ resultId: crypto.randomUUID(), version: 1 }],
  };
  const collaboration = {
    requestId: crypto.randomUUID(),
    peerExchanges: [exchange],
    handoff,
    planStep: { purpose: "review", output: "contribution", state: "running" },
  };
  const collaborating = {
    assignment_id: crypto.randomUUID(),
    task_id: crypto.randomUUID(),
    message_id: crypto.randomUUID(),
    attempt_no: 2,
    version: 4,
    status: "running",
    assignee: recipient,
    detail_allowed: true,
    collaboration,
  };

  it("retains authorized handoff versions and public exchanges while removing detail-only data from a public row", async () => {
    vi.mocked(apiFetch).mockResolvedValueOnce({
      items: [
        collaborating,
        {
          ...collaborating,
          assignment_id: crypto.randomUUID(),
          detail_allowed: false,
        },
      ],
    });
    const [detailed, publicRow] = await readOfficeActiveAssignments(
      room,
      new AbortController().signal,
    );
    expect(detailed.collaboration).toMatchObject({
      requestId: collaboration.requestId,
      handoff,
      planStep: collaboration.planStep,
    });
    expect(publicRow.collaboration?.peerExchanges?.[0]).toEqual({
      ...exchange,
      recipient,
    });
    expect(publicRow.collaboration?.handoff).toBeUndefined();
    expect(publicRow.collaboration?.planStep).toBeUndefined();
  });

  it("rejects transcript text in an office summary and collaboration in the default active response", async () => {
    const signal = new AbortController().signal;
    for (const key of ["question", "reply"]) {
      vi.mocked(apiFetch).mockResolvedValueOnce({
        items: [
          {
            ...collaborating,
            collaboration: {
              ...collaboration,
              peerExchanges: [{ ...exchange, [key]: "private" }],
            },
          },
        ],
      });
      await expect(readOfficeActiveAssignments(room, signal)).rejects.toThrow();
    }
    vi.mocked(apiFetch).mockResolvedValueOnce({ items: [collaborating] });
    await expect(readRoomActiveAssignments(room, signal)).rejects.toThrow();
  });

  it("preserves only room-projected fields and rejects ambiguous or malformed assignment rows", async () => {
    const row = {
      assignment_id: crypto.randomUUID(),
      task_id: crypto.randomUUID(),
      message_id: crypto.randomUUID(),
      attempt_no: 1,
      version: 1,
      status: "waiting",
      detail_allowed: false,
      assignee: {
        v: 1,
        kind: "agent",
        id: first,
        displayName: "민",
        isSelf: false,
        avatarRef: "/bad/avatar",
      },
    };
    vi.mocked(apiFetch)
      .mockResolvedValueOnce({
        items: [
          row,
          {
            ...row,
            assignment_id: crypto.randomUUID(),
            detail_allowed: true,
            can_decide: true,
          },
        ],
      })
      .mockResolvedValueOnce({ items: [row, row] })
      .mockResolvedValueOnce({ items: [{ ...row, status: "unrecognized" }] });
    const signal = new AbortController().signal;
    const [assignment, approval] = await readOfficeActiveAssignments(
      room,
      signal,
    );
    expect(assignment.assignee.avatarRef).toBeUndefined();
    expect(assignment.thread_id).toBeUndefined();
    expect(assignment.detail_allowed).toBe(false);
    expect(assignment.can_decide).toBeUndefined();
    expect(approval.can_decide).toBe(true);
    await expect(readOfficeActiveAssignments(room, signal)).rejects.toThrow();
    await expect(readOfficeActiveAssignments(room, signal)).rejects.toThrow();
  });
});
