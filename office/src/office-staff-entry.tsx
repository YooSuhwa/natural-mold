import { useEffect, useId, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import {
  inviteOfficeAgent,
  readOfficeCandidates,
  type OfficeCandidate,
} from "@moldy/room-client/office-staff";

export type StaffArrival = { id: string; kind: "entrance" | "greenhouse" };

export default function StaffEntry({
  roomId, created, members, authorized, waiting, onInvited, close,
}: {
  roomId: string;
  created: string | null;
  members: ReadonlySet<string>;
  authorized: boolean;
  waiting: boolean;
  onInvited: (arrival: StaffArrival | null) => void;
  close: () => void;
}) {
  const t = useTranslations("realRoomPeople");
  const heading = useId();
  const [search, setSearch] = useState("");
  const [loaded, setLoaded] = useState<{ search: string; rows: OfficeCandidate[] }>();
  const [writing, setWriting] = useState(false);
  const [error, setError] = useState(false);
  const request = useRef<AbortController>(null);
  useEffect(() => {
    if (!authorized || waiting) return;
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void readOfficeCandidates(roomId, search.trim(), controller.signal, created).then((rows) => {
        if (!controller.signal.aborted) { setLoaded({ search, rows }); setError(false); }
      }).catch(() => { if (!controller.signal.aborted) setError(true); });
    }, search ? 180 : 0);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [authorized, roomId, search, waiting, created]);
  useEffect(() => () => request.current?.abort(), []);
  const choices = loaded?.search === search
    ? loaded.rows.filter((row) => !members.has(row.agent_id) && (!created || row.agent_id === created))
    : undefined;

  async function invite(agent: OfficeCandidate) {
    if (!authorized || waiting || request.current || members.has(agent.agent_id)) return;
    const controller = new AbortController();
    request.current = controller;
    setError(false);
    setWriting(true);
    try {
      const result = await inviteOfficeAgent(roomId, agent.agent_id, controller.signal);
      if (!controller.signal.aborted) {
        onInvited(result.added ? {
          id: result.member.agent_id,
          kind: created ? "greenhouse" : "entrance",
        } : null);
      }
    } catch {
      if (!controller.signal.aborted) setError(true);
    } finally {
      if (request.current === controller) request.current = null;
      if (!controller.signal.aborted) setWriting(false);
    }
  }
  return <section className="office-side-panel office-paper" data-office-panel="add-staff" aria-labelledby={heading} hidden={!authorized}
    onKeyDown={(event) => {
      if (event.key === "Escape" && !writing) { event.preventDefault(); close(); }
    }}>
    <header className="office-paper-heading">
      <h2 id={heading}>{t(created ? "addCreated" : "inviteExisting")}</h2>
      <button type="button" disabled={writing} aria-label={t("close")} onClick={close}>×</button>
    </header>
    <div className="office-paper-body">
      {!created && !waiting && <label>{t("searchEmployee")}
        <input autoFocus type="search" value={search} onChange={(event) => setSearch(event.target.value)} />
      </label>}
      {waiting ? <p role="status">{t("waitingMember")}</p>
        : !choices && !error ? <p role="status">{t("loading")}</p>
        : choices?.length ? <ul className="office-staff-choices">
          {choices.map((agent) => <li key={agent.agent_id}>
            <span>{agent.display_name}</span>
            <button type="button" disabled={writing} data-office-invite-id={agent.agent_id} onClick={() => void invite(agent)}>
              {t("addToRoom")}
            </button>
          </li>)}
        </ul> : !error && <p>{t("noCandidates")}</p>}
      {error && <p role="alert">{t("inviteFailed")}</p>}
    </div>
    <footer className="office-paper-actions">
      {created && <a href={"/agents/" + created}>{t("onlyCreate")}</a>}
      <button type="button" disabled={writing} onClick={close}>{t("cancel")}</button>
    </footer>
  </section>;
}
