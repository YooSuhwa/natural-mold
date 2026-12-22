import { renderToStaticMarkup } from "react-dom/server";
import { IntlProvider } from "use-intl";
import { describe, expect, it } from "vitest";
import type { RoomRosterEntry } from "@moldy/room-client/room-types";
import realRoomPeople from "./messages/real-room-people-ko.json";
import { DecisionAvatar } from "./decision-avatar";
import { WorkDecision } from "./office-work-actions";

const roomId = "6f0e3f53-34f1-4a4b-9d3d-8d6c0d0f6a10";
const avatarRef = `/api/rooms/${roomId}/authors/agent/1a2b3c4d-0000-4000-8000-000000000001/avatar?v=0123456789abcdef`;

describe("DecisionAvatar", () => {
  it("shows the agent image when the roster gives an avatar address", () => {
    const html = renderToStaticMarkup(
      <DecisionAvatar src={avatarRef} initials="영" color="mint" name="영업 담당" />,
    );
    expect(html).toContain(`<img src="${avatarRef}"`);
    expect(html).toContain('data-color="mint"');
    expect(html).not.toContain(">영<");
    expect(html).not.toContain("<svg");
  });

  it("falls back to the initials circle without an image", () => {
    const html = renderToStaticMarkup(<DecisionAvatar initials="영" color="sky" name="영업 담당" />);
    expect(html).not.toContain("<img");
    expect(html).toContain('class="office-decision-avatar"');
    expect(html).toContain('data-color="sky"');
    expect(html).toContain(">영</span>");
  });

  it("uses the first letter of the name when the roster has no initials", () => {
    const html = renderToStaticMarkup(<DecisionAvatar name="  Bora" />);
    expect(html).toContain(">B</span>");
  });
});

describe("WorkDecision header", () => {
  function render(author?: RoomRosterEntry) {
    return renderToStaticMarkup(
      <IntlProvider locale="ko" messages={{ realRoomPeople }} timeZone="Asia/Seoul">
        <WorkDecision
          roomId={roomId}
          target={{ kind: "approval", assignmentId: "a-1", name: "결재 담당" }}
          author={author}
          onClose={() => {}}
          onChanged={() => {}}
        />
      </IntlProvider>,
    );
  }

  it("draws the assignee picture instead of the inline portrait", () => {
    const html = render({
      v: 1, kind: "agent", id: "1a2b3c4d-0000-4000-8000-000000000001", displayName: "결재 담당",
      avatarRef, avatarInitials: "결", avatarColor: "violet",
      isSelf: false, canMention: true, canRequest: true,
    });
    expect(html).toContain('class="office-decision-avatar" data-color="violet"');
    expect(html).toContain("<img");
    expect(html).not.toContain("office-decision-portrait");
    expect(html).not.toContain("<svg viewBox=\"0 0 80 80\"");
  });

  it("shows the target initial when no roster entry is known", () => {
    const html = render();
    expect(html).toContain('class="office-decision-avatar"');
    expect(html).toContain(">결</span>");
    expect(html).not.toContain("<img");
  });
});
