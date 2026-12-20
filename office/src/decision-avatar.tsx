import { useState } from "react";
import type { RoomRosterEntry } from "@moldy/room-client/room-types";

export function DecisionAvatar({ src, initials, color, name }: {
  src?: string;
  initials?: string;
  color?: RoomRosterEntry["avatarColor"];
  name: string;
}) {
  const [failed, setFailed] = useState<string>();
  return <span className="office-decision-avatar" data-color={color} aria-hidden="true">
    {src && src !== failed
      ? <img src={src} alt="" width="62" height="62" onError={() => setFailed(src)} />
      : initials || Array.from(name.trim()).slice(0, 1).join("")}
  </span>;
}
