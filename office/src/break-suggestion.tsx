import { useState } from "react";
import { useTranslations } from "use-intl";
import type { OfficeEmployee } from "@moldy/room-client/office-room";
import { leisureKeys, pairKeys, type LeisureKey } from "./scene/leisure";
import type { RealRoomCameraControls } from "./real-room-canvas";

export function BreakSuggestion({ id, partners, suggest }: {
  id: string;
  partners: OfficeEmployee[];
  suggest: RealRoomCameraControls["suggestBreak"];
}) {
  const t = useTranslations("realRoom.break");
  const l = useTranslations("leisure");
  const [key, setKey] = useState<LeisureKey>("coffee");
  const [buddy, setBuddy] = useState("");
  const [follow, setFollow] = useState(true);
  const [blocked, setBlocked] = useState(false);
  const paired = pairKeys.includes(key);
  const peer = partners.find(p => p.agentId === buddy) ?? partners[0];
  function offer(action: LeisureKey | "return") {
    setBlocked(!suggest(id, action, paired ? peer?.agentId : undefined, follow));
  }
  return <details className="office-break">
    <summary>{t("title")}</summary>
    <label>{l("activity")}
      <select value={key} onChange={e => {
        const next = leisureKeys.find(k => k === e.target.value);
        if (next) setKey(next);
        setBlocked(false);
      }}>
        {([false, true] as const).map(pair => <optgroup key={String(pair)} label={t(pair ? "pair" : "solo")}>
          {leisureKeys.filter(k => pairKeys.includes(k) === pair).map(k =>
            <option key={k} value={k}>{l("names." + k)}</option>)}
        </optgroup>)}
      </select>
    </label>
    {paired && (peer ? <label>{l("partner")}
      <select value={peer.agentId} onChange={e => { setBuddy(e.target.value); setBlocked(false); }}>
        {partners.map(p => <option key={p.agentId} value={p.agentId}>{p.name}</option>)}
      </select>
    </label> : <p>{t("none")}</p>)}
    <label>{t("follow")}
      <input type="checkbox" checked={follow} onChange={e => setFollow(e.target.checked)} />
    </label>
    <p role="status">{blocked ? t("blocked") : t("hint")}</p>
    <div>
      <button type="button" onClick={() => offer("return")}>{t("stop")}</button>
      <button type="button" disabled={paired && !peer} onClick={() => offer(key)}>{t("send")}</button>
    </div>
  </details>;
}
