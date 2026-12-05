import { beforeEach, expect, it, vi } from "vitest";
import type { RoomPage } from "@moldy/room-client/room-types";
import { ApiError } from "@moldy/room-client/api-client";
import { readRoomHistory } from "@moldy/room-client/room-client";
import { RoomReadDenied } from "@moldy/room-client/room-observation";
import { resolveCollaborationTarget } from "./collaboration-target";
import {
  readAssignmentSource,
  resolveBoardSource,
  resolveApprovalSource,
} from "./collaboration-source";
import { resolveFilePublication } from "./collaboration-file";
import type {
  OfficeRoomCollaboration,
  OfficeRoomObject,
} from "./room-collaboration";

vi.mock("@moldy/room-client/room-client", () => ({ readRoomHistory: vi.fn() }));
vi.mock("./collaboration-source", () => ({
  readAssignmentSource: vi.fn(),
  resolveBoardSource: vi.fn(),
  resolveApprovalSource: vi.fn(),
}));
vi.mock("./collaboration-file", () => ({ resolveFilePublication: vi.fn() }));

const roomId = "733afc9d-84fa-489e-ba3b-148d37496574";
const thread = "0d1fe10c-244c-4f86-be15-088b0dd73960";
const result = "37bc391b-3c8d-41a8-9a76-d09ea0f27308";
const material = "f1edab9a-ba3f-4b2d-b904-d7f3782de7ca";
const assign = "13df1be7-e1b2-4435-9886-63077542afc9";
const source = {
  requestId: "r",
  taskId: "t",
  attemptNo: 1,
  version: 3,
  assignmentId: assign,
  status: "running" as const,
};

function current(): OfficeRoomCollaboration {
  return {
    cues: [],
    board: [
      { ...source, id: "b", messageId: result, state: "asked", canOpen: true },
    ],
    approvals: {
      items: [
        {
          id: "a",
          assignmentId: assign,
          threadId: thread,
          messageId: result,
          canOpen: true,
        },
      ],
      total: 1,
      complete: true,
    },
    handoffs: [
      {
        ...source,
        id: "h",
        resultId: result,
        resultVersion: 1,
        purpose: "draft",
        canOpen: true,
        materials: [{ resultId: material, version: 7 }],
      },
    ],
    publications: [
      {
        id: "p",
        itemId: result,
        kind: "result",
        version: 2,
        resultVersion: 1,
        canOpen: true,
      },
    ],
  };
}
function page(id = result, version = 1): RoomPage {
  return {
    version: 1,
    roomId,
    assignmentId: null,
    messages: [
      {
        id,
        version,
        state: "posted",
        createdAt: "2026-12-06T00:00:00Z",
        body: "Published",
        threadId: thread,
        replyToId: null,
        author: {
          v: 1,
          kind: "agent",
          id: assign,
          displayName: "Researcher",
          isSelf: false,
        },
        mentions: [],
        canEdit: false,
        canDelete: false,
        canHide: false,
      },
    ],
    items: [
      {
        id,
        kind: "result",
        resultVersion: version,
        version: 2,
        status: "published",
        body: "Published",
        assignmentId: assign,
        messageId: id,
      },
    ],
    progress: [],
    assignments: [],
    participants: [],
    cursor: "cursor",
    nextCursor: null,
  };
}
const published: OfficeRoomObject = { kind: "published", id: "p" };
const handoff: OfficeRoomObject = { kind: "handoff", id: "h" };
beforeEach(() => vi.resetAllMocks());

function recipientPage(): RoomPage {
  const detail = page();
  detail.assignmentId = assign;
  detail.assignments = [
    {
      ...source,
      id: assign,
      messageId: material,
      assignee: detail.messages[0].author,
      waitReason: null,
      detailAllowed: true,
      canPublish: false,
      canRetry: false,
      canFollowup: false,
      canCancel: false,
      handoff: {
        resultId: result,
        version: 1,
        purpose: "draft",
        materials: [{ resultId: material, version: 7 }],
      },
    },
  ];
  return detail;
}

it("opens the original thread using the immutable result version independently of its publication revision", async () => {
  const signal = new AbortController().signal;
  vi.mocked(readRoomHistory).mockResolvedValue(page());
  await expect(
    resolveCollaborationTarget(roomId, published, current(), signal),
  ).resolves.toEqual({
    kind: "room",
    href: "/projects/" + roomId + "?thread=" + thread + "&msg=" + result,
  });
  expect(readRoomHistory).toHaveBeenCalledWith(
    { roomId, assignmentId: null },
    { direction: "around", value: result },
    expect.any(AbortSignal),
    { limit: 1 },
  );
});
it("resolves only the selected, pinned handoff material", async () => {
  const signal = new AbortController().signal,
    model = current();
  await expect(
    resolveCollaborationTarget(roomId, handoff, model, signal, {
      resultId: material,
      version: 6,
    }),
  ).resolves.toBeNull();
  await expect(
    resolveCollaborationTarget(roomId, published, model, signal, {
      resultId: material,
      version: 7,
    }),
  ).resolves.toBeNull();
  expect(readRoomHistory).not.toHaveBeenCalled();
  expect(readAssignmentSource).not.toHaveBeenCalled();
  vi.mocked(readAssignmentSource).mockResolvedValue(recipientPage());
  vi.mocked(readRoomHistory).mockResolvedValue(page(material, 7));
  await expect(
    resolveCollaborationTarget(roomId, handoff, model, signal, {
      resultId: material,
      version: 7,
    }),
  ).resolves.toEqual({
    kind: "room",
    href: "/projects/" + roomId + "?thread=" + thread + "&msg=" + material,
  });
  vi.mocked(readRoomHistory).mockResolvedValue(page());
  expect(
    (await resolveCollaborationTarget(roomId, handoff, model, signal))?.kind,
  ).toBe("room");
});
it.each<[string, (p: RoomPage) => void]>([
  [
    "recipient is no longer available",
    (p) => {
      p.assignments = [];
    },
  ],
  [
    "detail access revoked",
    (p) => {
      p.assignments[0].detailAllowed = false;
    },
  ],
  [
    "envelope withheld",
    (p) => {
      delete p.assignments[0].handoff;
    },
  ],
  [
    "another attempt",
    (p) => {
      p.assignments[0].attemptNo++;
    },
  ],
  [
    "source changed",
    (p) => {
      p.assignments[0].handoff!.resultId = material;
    },
  ],
  [
    "source version changed",
    (p) => {
      p.assignments[0].handoff!.version++;
    },
  ],
  [
    "material removed",
    (p) => {
      p.assignments[0].handoff!.materials = [];
    },
  ],
  [
    "material version changed",
    (p) => {
      p.assignments[0].handoff!.materials![0].version++;
    },
  ],
])(
  "closes a handoff when %s, although its source is still published",
  async (_label, change) => {
    const detail = recipientPage();
    change(detail);
    vi.mocked(readAssignmentSource).mockResolvedValue(detail);
    vi.mocked(readRoomHistory).mockResolvedValue(page(material, 7));
    await expect(
      resolveCollaborationTarget(
        roomId,
        handoff,
        current(),
        new AbortController().signal,
        { resultId: material, version: 7 },
      ),
    ).resolves.toBeNull();
    expect(readAssignmentSource).toHaveBeenCalledWith(
      roomId,
      assign,
      expect.any(AbortSignal),
    );
    expect(readRoomHistory).not.toHaveBeenCalled();
  },
);
it("withholds a public source on fresh recipient denial", async () => {
  vi.mocked(readAssignmentSource).mockRejectedValue(
    new ApiError(404, "NOT_FOUND", "private source"),
  );
  vi.mocked(readRoomHistory).mockResolvedValue(page());
  expect(
    await resolveCollaborationTarget(
      roomId,
      handoff,
      current(),
      new AbortController().signal,
    ),
  ).toBeNull();
  expect(readRoomHistory).not.toHaveBeenCalled();
});
it.each<[string, (p: RoomPage) => void]>([
  [
    "different room",
    (p) => {
      p.roomId = assign;
    },
  ],
  [
    "private page",
    (p) => {
      p.assignmentId = assign;
    },
  ],
  [
    "unpublished item",
    (p) => {
      p.items[0].status = "preview";
    },
  ],
  [
    "changed result revision",
    (p) => {
      p.items[0].resultVersion = 2;
    },
  ],
  [
    "missing result revision",
    (p) => {
      delete p.items[0].resultVersion;
    },
  ],
  [
    "replaced publication",
    (p) => {
      p.items[0].version = 3;
    },
  ],
  [
    "replacement message",
    (p) => {
      p.items[0].messageId = material;
    },
  ],
  [
    "changed message revision",
    (p) => {
      p.messages[0].version = 2;
    },
  ],
  [
    "other result id",
    (p) => {
      p.messages[0].id = material;
    },
  ],
  [
    "withdrawn body",
    (p) => {
      p.messages[0].body = null;
      p.messages[0].state = "hidden";
    },
  ],
  [
    "missing thread",
    (p) => {
      p.messages[0].threadId = "";
    },
  ],
])("withholds the destination on %s", async (_name, change) => {
  const response = page();
  change(response);
  vi.mocked(readRoomHistory).mockResolvedValue(response);
  await expect(
    resolveCollaborationTarget(
      roomId,
      published,
      current(),
      new AbortController().signal,
    ),
  ).resolves.toBeNull();
});
it("makes no source request for objects the projection withholds", async () => {
  const model = current(),
    signal = new AbortController().signal;
  model.board[0].canOpen =
    model.handoffs[0].canOpen =
    model.publications[0].canOpen =
    model.approvals.items[0].canOpen =
      false;
  for (const s of [
    published,
    handoff,
    { kind: "board", id: "b" } as const,
    { kind: "approval", id: "a" } as const,
  ]) {
    expect(
      await resolveCollaborationTarget(roomId, s, model, signal),
    ).toBeNull();
  }
  expect(readRoomHistory).not.toHaveBeenCalled();
  expect(resolveBoardSource).not.toHaveBeenCalled();
  expect(resolveApprovalSource).not.toHaveBeenCalled();
  expect(resolveFilePublication).not.toHaveBeenCalled();
  expect(readAssignmentSource).not.toHaveBeenCalled();
});
it("returns no information for a denied source and rejects an aborted successful response", async () => {
  const model = current(),
    controller = new AbortController();
  vi.mocked(readRoomHistory).mockRejectedValueOnce(
    new ApiError(404, "NOT_FOUND", "private name"),
  );
  await expect(
    resolveCollaborationTarget(roomId, published, model, controller.signal),
  ).resolves.toBeNull();
  vi.mocked(readRoomHistory).mockRejectedValueOnce(new RoomReadDenied());
  await expect(
    resolveCollaborationTarget(roomId, published, model, controller.signal),
  ).resolves.toBeNull();
  vi.mocked(readRoomHistory).mockImplementationOnce(async () => {
    controller.abort();
    return page();
  });
  await expect(
    resolveCollaborationTarget(roomId, published, model, controller.signal),
  ).rejects.toMatchObject({ name: "AbortError" });
});

it("routes each actionable object through its fresh source read", async () => {
  const model = current();
  const signal = new AbortController().signal;
  vi.mocked(resolveBoardSource).mockResolvedValue("/projects/r?thread=t&msg=q");
  vi.mocked(resolveApprovalSource).mockResolvedValue(
    "/projects/r?panel=assignment%3Aa",
  );
  vi.mocked(resolveFilePublication).mockResolvedValue({
    kind: "file",
    fileVersionId: material,
    name: "report.txt",
  });
  await expect(
    resolveCollaborationTarget(
      roomId,
      { kind: "board", id: "b" },
      model,
      signal,
    ),
  ).resolves.toEqual({ kind: "room", href: "/projects/r?thread=t&msg=q" });
  await expect(
    resolveCollaborationTarget(
      roomId,
      { kind: "approval", id: "a" },
      model,
      signal,
    ),
  ).resolves.toEqual({
    kind: "room",
    href: "/projects/r?panel=assignment%3Aa",
  });
  model.publications[0] = {
    id: "f",
    kind: "file",
    itemId: result,
    version: 3,
    fileVersionId: material,
    canOpen: true,
  };
  await expect(
    resolveCollaborationTarget(
      roomId,
      { kind: "published", id: "f" },
      model,
      signal,
    ),
  ).resolves.toEqual({
    kind: "file",
    fileVersionId: material,
    name: "report.txt",
  });
  expect(resolveFilePublication).toHaveBeenCalledWith(
    roomId,
    model.publications[0],
    expect.any(AbortSignal),
  );
  expect(readRoomHistory).not.toHaveBeenCalled();
});
it("withholds a result if its canonical item body was withdrawn independently", async () => {
  const response = page();
  response.items[0].body = null;
  vi.mocked(readRoomHistory).mockResolvedValue(response);
  expect(
    await resolveCollaborationTarget(
      roomId,
      published,
      current(),
      new AbortController().signal,
    ),
  ).toBeNull();
});
