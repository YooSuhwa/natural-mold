import { useEffect, useId, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { ApiError } from "@moldy/room-client/api-client";
import { submitRoomCommand } from "@moldy/room-client/room-client";
import { ROOM_FOLLOWUP_TEXT_LIMIT } from "@moldy/room-client/room-command-limits";
import type { RoomTimelineAssignment } from "@moldy/room-client/room-types";
import type { WorkActions } from "./work-actions";

export type FollowupReceipt = {
  source: string;
  status: "applied" | "waiting" | "held";
};

function errorKind(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 422) return "blocked";
    if ([403, 404, 409, 412].includes(error.status)) return "changed";
    if (error.status === 503 && error.code.includes("DETECTOR_UNAVAILABLE")) return "unavailable";
  }
  return "error";
}

export function WorkFollowup({ row, mode, actions, onAccepted }: {
  row: RoomTimelineAssignment;
  mode: "revise" | "supplement";
  actions: WorkActions;
  onAccepted(receipt: FollowupReceipt): void;
}) {
  const t = useTranslations("realRoom.desk.followup");
  const desk = useTranslations("realRoom.desk");
  const fallback = useTranslations("collaboration");
  const name = row.assignee.displayName ?? fallback("unknownPerson");
  const hint = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const field = useRef<HTMLTextAreaElement>(null);
  const request = useRef<AbortController | null>(null);
  const prior = useRef<{ text: string; key: string } | null>(null);
  const [editing, edit] = useState(false);
  const [draft, write] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, fail] = useState<ReturnType<typeof errorKind> | null>(null);
  const long = [...draft].length > ROOM_FOLLOWUP_TEXT_LIMIT;
  useEffect(() => () => request.current?.abort(), []);
  useEffect(() => {
    if (editing) field.current?.focus();
  }, [editing]);

  function close(restore = true) {
    edit(false);
    write("");
    fail(null);
    prior.current = null;
    if (restore) trigger.current?.focus();
  }

  async function send() {
    if (request.current || !draft.trim() || long) return;
    if (prior.current?.text !== draft) prior.current = { text: draft, key: crypto.randomUUID() };
    const controller = new AbortController();
    request.current = controller;
    setBusy(true);
    fail(null);
    try {
      const receipt = await submitRoomCommand(actions.roomId, {
        operation: "room_followup", assignmentId: row.id, text: draft,
      }, prior.current.key, controller.signal);
      if (controller.signal.aborted) return;
      const status = receipt.workStatus;
      if (status !== "applied" && status !== "held" && status !== "waiting") throw new Error();
      // A revision creates another assignment. The receipt takes focus in the parent.
      close(false);
      onAccepted({ source: row.id, status });
    } catch (cause) {
      if (!controller.signal.aborted) fail(errorKind(cause));
    } finally {
      request.current = null;
      if (!controller.signal.aborted) {
        setBusy(false);
        void actions.refresh();
      }
    }
  }

  return <div className="work-followup">
    <button type="button" ref={trigger} aria-expanded={editing} disabled={busy}
      aria-label={t(mode + "Label", { name, number: row.attemptNo })}
      onClick={() => editing ? close() : edit(true)}>{t(mode)}</button>
    {editing && <form onSubmit={event => { event.preventDefault(); void send(); }}>
      <p className="work-note" id={hint} role="status">{t(mode + "Hint")}</p>
      <label>
        {t("instruction", { name })}
        <textarea ref={field} rows={3} value={draft} disabled={busy} aria-describedby={hint}
          aria-invalid={long} onChange={e => { write(e.target.value); fail(null); }} />
      </label>
      {long && <p role="alert">{t("tooLong", { limit: ROOM_FOLLOWUP_TEXT_LIMIT })}</p>}
      {error && <p role="alert">{t(error)}</p>}
      <div className="work-controls">
        <button type="submit" key={mode} className="work-primary" disabled={busy || !draft.trim() || long}>
          {busy ? desk("sending") : t(mode + "Send")}
        </button>
        <button type="button" disabled={busy} onClick={() => close()}>{desk("cancel")}</button>
      </div>
    </form>}
  </div>;
}
