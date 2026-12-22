// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { IntlProvider } from "use-intl";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AppearanceRecord } from "@moldy/room-client/appearance";
import appearanceEditor from "./messages/appearance-ko.json";
import AppearanceEditor from "./appearance-editor";

const capture = vi.hoisted(() => vi.fn());
const spec = vi.hoisted(() => ({ version: 1 }));
vi.mock("@moldy/moldy-character", () => ({
  capture,
  get CAPTURE_VERSION() {
    return spec.version;
  },
}));

const roomId = "6f0e3f53-34f1-4a4b-9d3d-8d6c0d0f6a10";
const agentId = "1a2b3c4d-0000-4000-8000-000000000001";
const firstEtag = 'W/"2026-12-20T10:00:00+00:00"';
const nextEtag = 'W/"2026-12-20T10:00:05+00:00"';
const look = { tint: "#5fd6b4", shape: "normal", top: "sprout", head: "none", face: "none", neck: "none", hand: "none" };

type Sent = { method: string; path: string; headers: Headers; body?: BodyInit | null };
type Reply = (sent: Sent) => Response | Promise<Response>;

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
const failure = (status: number, code: string) => json({ error: { code, message: code } }, status);

function record(version: number, appearance: typeof look | null = look): AppearanceRecord {
  return { agent_id: agentId, version, appearance, can_edit: true, image_etag: firstEtag } as AppearanceRecord;
}

function uploaded(previous = firstEtag) {
  return json({
    image_url: `/api/agents/${agentId}/image?v=2`, image_source: "3d",
    image_appearance_version: 2, image_capture_version: 1,
    image_etag: nextEtag, previous_image_etag: previous,
    updated_at: "2026-12-20T10:00:05Z", previous_updated_at: "2026-12-20T10:00:00Z",
  });
}

let sent: Sent[];
let upload: Reply;
let agent: Reply;
let root: Root;
let host: HTMLElement;

function mount(props: {
  onSaved: (record: AppearanceRecord) => void;
  onStored?: (record: AppearanceRecord) => void;
  onAvatarSynced?: () => void;
  onDenied?: () => void;
}) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  act(() => {
    root.render(
      <IntlProvider locale="ko" messages={{ appearanceEditor }} timeZone="Asia/Seoul">
        <AppearanceEditor
          roomId={roomId} agentId={agentId} name="영업 담당" initial={record(1)}
          showPreview={false} sidePanel
          onSaved={props.onSaved} onStored={props.onStored} onAvatarSynced={props.onAvatarSynced}
          onDenied={props.onDenied ?? (() => {})} onClose={() => {}}
        />
      </IntlProvider>,
    );
  });
}

const button = (name: string) =>
  [...host.querySelectorAll("button")].find((node) => node.textContent === name || node.getAttribute("aria-label") === name)!;
const saveButton = () => host.querySelector<HTMLButtonElement>("button.appearance-save")!;
const statusText = () => [...host.querySelectorAll('[role="status"], [role="alert"]')].map((node) => node.textContent);

async function flush() {
  for (let i = 0; i < 12; i++) await act(async () => { await Promise.resolve(); });
}

async function changeAndSave() {
  act(() => button("#7cbcf0 선택").click());
  act(() => saveButton().click());
  await flush();
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  HTMLDialogElement.prototype.show ??= function (this: HTMLDialogElement) { this.open = true; };
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) { this.open = true; };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) { this.open = false; };
  sent = [];
  spec.version = 1;
  upload = () => uploaded();
  agent = () => json({ id: agentId, image_source: "3d", image_appearance_version: 1, image_capture_version: 1 });
  capture.mockReset();
  capture.mockResolvedValue([new Blob([new Uint8Array([137, 80, 78, 71])], { type: "image/png" })]);
  vi.stubGlobal("fetch", async (input: string, init: RequestInit = {}) => {
    const call = {
      method: (init.method ?? "GET").toUpperCase(), path: new URL(input, "http://office.test").pathname,
      headers: new Headers(init.headers), body: init.body,
    };
    sent.push(call);
    if (call.path === `/api/rooms/${roomId}/agents/${agentId}/appearance`) {
      if (call.method === "GET") return json(record(1));
      const body = JSON.parse(String(init.body));
      return json({ ...record(2, body.appearance) });
    }
    if (call.path === `/api/agents/${agentId}/image` && call.method === "PUT") return upload(call);
    if (call.path === `/api/agents/${agentId}` && call.method === "GET") return agent(call);
    return failure(404, "NOT_FOUND");
  });
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe("office appearance editor avatar sync", () => {
  it("uploads the capture of the saved look through the room-scoped image request", async () => {
    const onSaved = vi.fn();
    const onStored = vi.fn();
    mount({ onSaved, onStored });
    await changeAndSave();

    expect(onStored).toHaveBeenCalledWith(expect.objectContaining({ version: 2 }));
    expect(capture).toHaveBeenCalledWith([{ id: agentId, appearance: { ...look, tint: "#7cbcf0" } }]);
    const image = sent.filter((call) => call.path === `/api/agents/${agentId}/image`);
    expect(image).toHaveLength(1);
    expect(image[0].method).toBe("PUT");
    expect(image[0].headers.get("If-Match")).toBe(firstEtag);
    const form = image[0].body as FormData;
    expect([...form.keys()].sort()).toEqual(["appearance_version", "capture_version", "file", "source_room_id"]);
    expect(form.get("source_room_id")).toBe(roomId);
    expect(form.get("appearance_version")).toBe("2");
    expect(form.get("capture_version")).toBe("1");
    expect(form.has("replace_generated")).toBe(false);
    expect(sent.some((call) => /^\/api\/agents\/[^/]+\/appearance$/.test(call.path))).toBe(false);
    expect(sent.filter((call) => call.method === "PUT").map((call) => call.path)).toEqual([
      `/api/rooms/${roomId}/agents/${agentId}/appearance`,
      `/api/agents/${agentId}/image`,
    ]);
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect(onSaved.mock.calls[0][0]).toMatchObject({ version: 2, image_etag: nextEtag });
  });

  it("asks the room to reread its roster only after the picture was replaced", async () => {
    const onAvatarSynced = vi.fn();
    mount({ onSaved: vi.fn(), onAvatarSynced });
    await changeAndSave();
    expect(onAvatarSynced).toHaveBeenCalledTimes(1);
  });

  it("does not reread the roster when the generated picture is kept", async () => {
    upload = () => failure(409, "GENERATED_IMAGE_KEPT");
    const onAvatarSynced = vi.fn();
    const onSaved = vi.fn();
    mount({ onSaved, onAvatarSynced });
    await changeAndSave();
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect(onAvatarSynced).not.toHaveBeenCalled();
  });

  it.each([401, 403, 404])("closes the editor when the picture upload is refused with %s", async (status) => {
    upload = () => failure(status, "FORBIDDEN");
    const onSaved = vi.fn();
    const onDenied = vi.fn();
    const onAvatarSynced = vi.fn();
    mount({ onSaved, onDenied, onAvatarSynced });
    await changeAndSave();
    expect(onDenied).toHaveBeenCalledTimes(1);
    expect(onSaved).not.toHaveBeenCalled();
    expect(onAvatarSynced).not.toHaveBeenCalled();
    expect(sent.filter((call) => call.path === `/api/agents/${agentId}`)).toHaveLength(0);
  });

  it("shows capture and upload progress while the photo is made", async () => {
    const shot = deferred<Blob[]>();
    const answer = deferred<Response>();
    capture.mockReturnValue(shot.promise);
    upload = () => answer.promise;
    const onSaved = vi.fn();
    mount({ onSaved });
    await changeAndSave();
    expect(saveButton().textContent).toBe(appearanceEditor.capturing);
    expect(saveButton().disabled).toBe(true);
    expect(button(appearanceEditor.cancel).disabled).toBe(true);

    shot.resolve([new Blob(["png"], { type: "image/png" })]);
    await flush();
    expect(saveButton().textContent).toBe(appearanceEditor.uploading);
    expect(onSaved).not.toHaveBeenCalled();

    answer.resolve(uploaded());
    await flush();
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("does not upload a capture that finishes after the editor closed", async () => {
    const shot = deferred<Blob[]>();
    capture.mockReturnValue(shot.promise);
    const onSaved = vi.fn();
    mount({ onSaved });
    await changeAndSave();
    expect(saveButton().textContent).toBe(appearanceEditor.capturing);
    act(() => root.unmount());
    root = createRoot(document.createElement("div"));

    shot.resolve([new Blob(["png"], { type: "image/png" })]);
    await flush();
    expect(sent.some((call) => call.path === `/api/agents/${agentId}/image`)).toBe(false);
    expect(onSaved).not.toHaveBeenCalled();
  });

  it("keeps only the look after a 10 second capture timeout and shows the sync notice", async () => {
    vi.useFakeTimers();
    capture.mockReturnValue(new Promise(() => {}));
    const onSaved = vi.fn();
    const onStored = vi.fn();
    mount({ onSaved, onStored });
    await changeAndSave();
    expect(saveButton().textContent).toBe(appearanceEditor.capturing);

    await act(async () => { await vi.advanceTimersByTimeAsync(9_999); });
    expect(saveButton().textContent).toBe(appearanceEditor.capturing);
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    await flush();

    expect(onStored).toHaveBeenCalledWith(expect.objectContaining({ version: 2 }));
    expect(onSaved).not.toHaveBeenCalled();
    expect(sent.some((call) => call.path === `/api/agents/${agentId}/image`)).toBe(false);
    expect(statusText()).toContain(appearanceEditor.syncPending);
    expect(saveButton().textContent).toBe(appearanceEditor.save);
    expect(saveButton().disabled).toBe(true);
    expect(button(appearanceEditor.cancel).disabled).toBe(false);
  });

  it("treats a kept generated image as a finished save", async () => {
    upload = () => failure(409, "GENERATED_IMAGE_KEPT");
    const onSaved = vi.fn();
    mount({ onSaved });
    await changeAndSave();
    expect(onSaved).toHaveBeenCalledTimes(1);
    expect(onSaved.mock.calls[0][0]).toMatchObject({ version: 2, image_etag: firstEtag });
    expect(statusText()).not.toContain(appearanceEditor.syncPending);
    expect(sent.some((call) => call.path === `/api/agents/${agentId}`)).toBe(false);
  });

  it.each([
    ["upload disabled", () => failure(503, "AVATAR_UPLOAD_DISABLED")],
    ["capture failure", null],
  ])("keeps the look and asks for a photo sync on %s", async (_name, reply) => {
    if (reply) upload = reply;
    else capture.mockRejectedValue(Object.assign(new Error("lost"), { name: "CaptureError", reason: "context-lost" }));
    const onSaved = vi.fn();
    mount({ onSaved });
    await changeAndSave();
    expect(onSaved).not.toHaveBeenCalled();
    expect(statusText()).toContain(appearanceEditor.syncPending);
  });

  it("keeps the stored image ETag when another write changed the image first", async () => {
    upload = () => uploaded('W/"2026-12-20T09:59:59+00:00"');
    const onSaved = vi.fn();
    mount({ onSaved });
    await changeAndSave();
    expect(onSaved.mock.calls[0][0]).toMatchObject({ version: 2, image_etag: firstEtag });
  });

  it("checks the agent image after a conflicting upload instead of writing again", async () => {
    upload = () => failure(409, "VERSION_CONFLICT");
    agent = () => json({ id: agentId, image_source: "3d", image_appearance_version: 2, image_capture_version: 1 });
    const onSaved = vi.fn();
    mount({ onSaved });
    await changeAndSave();
    expect(sent.filter((call) => call.path === `/api/agents/${agentId}/image`)).toHaveLength(1);
    expect(onSaved).toHaveBeenCalledTimes(1);
  });

  it("asks for a sync when the conflicting upload finds a generated image of the same outfit version", async () => {
    upload = () => failure(409, "VERSION_CONFLICT");
    agent = () => json({ id: agentId, image_source: "generated", image_appearance_version: 2, image_capture_version: 1 });
    const onSaved = vi.fn();
    mount({ onSaved });
    await changeAndSave();
    expect(sent.filter((call) => call.path === `/api/agents/${agentId}/image`)).toHaveLength(1);
    expect(onSaved).not.toHaveBeenCalled();
    expect(statusText()).toContain(appearanceEditor.syncPending);
  });

  it.each([
    ["asks for a sync when the stored image has an older capture spec", 1, false],
    ["counts the save as done when the stored image has the same capture spec", 2, true],
  ])("%s after a conflicting upload", async (_, stored, synced) => {
    spec.version = 2;
    upload = () => failure(409, "VERSION_CONFLICT");
    agent = () => json({ id: agentId, image_source: "3d", image_appearance_version: 2, image_capture_version: stored });
    const onSaved = vi.fn();
    mount({ onSaved });
    await changeAndSave();
    const uploads = sent.filter((call) => call.path === `/api/agents/${agentId}/image`);
    expect(uploads).toHaveLength(1);
    expect((uploads[0].body as FormData).get("capture_version")).toBe("2");
    expect(onSaved).toHaveBeenCalledTimes(synced ? 1 : 0);
    expect(statusText().includes(appearanceEditor.syncPending)).toBe(!synced);
  });

  it("asks for a sync when the conflicting upload is not reflected", async () => {
    upload = () => failure(409, "CAPTURE_VERSION_STALE");
    const onSaved = vi.fn();
    mount({ onSaved });
    await changeAndSave();
    expect(sent.filter((call) => call.path === `/api/agents/${agentId}/image`)).toHaveLength(1);
    expect(onSaved).not.toHaveBeenCalled();
    expect(statusText()).toContain(appearanceEditor.syncPending);
  });
});
