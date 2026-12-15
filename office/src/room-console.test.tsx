import { renderToStaticMarkup } from "react-dom/server";
import { IntlProvider } from "use-intl";
import { describe, expect, it } from "vitest";
import realRoom from "./messages/real-room-ko.json";
import { RoomConsole } from "./room-console";

function renderConsole(canCompose: boolean, connected: boolean) {
  const noop = () => {};
  return renderToStaticMarkup(
    <IntlProvider locale="ko" messages={{ realRoom }} timeZone="Asia/Seoul">
      <RoomConsole
        roomId="test" authors={[]} entries={[]} target={null} hasScene hidden={false}
        canCompose={canCompose} canRequest={canCompose} connected={connected}
        onTargetUsed={noop} onDraftBusy={noop} onRequestFailed={noop}
        onOpen={noop} onAccepted={async () => {}} onRouting={noop}
        loadOlder={async () => undefined}
      />
    </IntlProvider>,
  );
}

describe("Room chat during roster and assignment refreshes", () => {
  it("keeps typing and recipient controls available while only the assignment list is busy", () => {
    const html = renderConsole(true, false);
    expect(html).toContain("<textarea");
    expect(html).not.toMatch(/<textarea[^>]*disabled/);
    expect(html).toContain(realRoom.chatRouting);
    expect(html).toMatch(/type="submit"[^>]*disabled/);
  });

  it.each([true, false])("disables editing without posting access (connected=%s)", connected => {
    const html = renderConsole(false, connected);
    expect(html).toMatch(/<textarea[^>]*disabled/);
    expect(html).not.toContain(realRoom.chatRouting);
  });
});
