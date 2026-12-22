// @vitest-environment jsdom
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { IntlProvider } from "use-intl";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AppearanceRecord } from "@moldy/room-client/appearance";
import appearanceEditor from "./messages/appearance-ko.json";

vi.mock("@moldy/moldy-character", () => ({ capture: vi.fn(), CAPTURE_VERSION: 1 }));
vi.mock("../../packages/moldy-character/src/catalog.generated", async (load) => ({
  ...(await load<typeof import("../../packages/moldy-character/src/catalog.generated")>()),
  INCOMPATIBLE: { "head/crown": ["top/flower"], "top/flower": ["head/crown"] },
}));

const { default: AppearanceEditor } = await import("./appearance-editor");

const roomId = "6f0e3f53-34f1-4a4b-9d3d-8d6c0d0f6a10";
const agentId = "1a2b3c4d-0000-4000-8000-000000000001";
const look = { tint: "#5fd6b4", shape: "normal", top: "flower", head: "none", face: "none", neck: "none", hand: "none" };
const initial = { agent_id: agentId, version: 1, appearance: look, can_edit: true } as AppearanceRecord;

let root: Root;
let host: HTMLElement;

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  HTMLDialogElement.prototype.show ??= function (this: HTMLDialogElement) { this.open = true; };
  HTMLDialogElement.prototype.showModal ??= function (this: HTMLDialogElement) { this.open = true; };
  HTMLDialogElement.prototype.close ??= function (this: HTMLDialogElement) { this.open = false; };
  vi.stubGlobal("fetch", async () =>
    new Response(JSON.stringify(initial), { status: 200, headers: { "Content-Type": "application/json" } }),
  );
});

afterEach(() => {
  act(() => root.unmount());
  host.remove();
  vi.unstubAllGlobals();
});

const choices = (label: string) =>
  [...host.querySelector<HTMLSelectElement>(`select[aria-label="${label}"]`)!.options].map((option) => option.value);

describe("office appearance editor incompatible items", () => {
  it("hides an item that cannot be worn with the current look until the other slot changes", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    act(() => {
      root.render(
        <IntlProvider locale="ko" messages={{ appearanceEditor }} timeZone="Asia/Seoul">
          <AppearanceEditor
            roomId={roomId} agentId={agentId} name="영업 담당" initial={initial} showPreview={false} sidePanel
            onSaved={() => {}} onDenied={() => {}} onClose={() => {}}
          />
        </IntlProvider>,
      );
    });
    const head = appearanceEditor.fields.head;
    const top = appearanceEditor.fields.top;
    expect(choices(head)).not.toContain("crown");
    expect(choices(head)).toContain("beret");
    const select = host.querySelector<HTMLSelectElement>(`select[aria-label="${top}"]`)!;
    act(() => {
      select.value = "sprout";
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    expect(choices(head)).toContain("crown");
    expect(choices(top)).toContain("flower");
  });
});
