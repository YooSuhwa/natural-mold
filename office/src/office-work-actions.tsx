import { useEffect, useId, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { apiFetch, ApiError } from "@moldy/room-client/api-client";
import { currentOrgScope, signalForOrgScope } from "@moldy/room-client/org-scope-signal";
import {
  loadRoomInlineWait,
  readRoomAssignmentSnapshot,
  submitRoomCommand,
} from "@moldy/room-client/room-client";
import { ROOM_POST_LIMITS } from "@moldy/room-client/room-command-limits";
import type { RoomCommandReceipt } from "@moldy/room-client/room-command";
import type { RoomTimelineAssignment, RoomTimelineItem } from "@moldy/room-client/room-types";
import "./office-work-actions.css";

export type RequestTarget = { id: string; name: string } | "automatic";
export type DecisionTarget = {
  kind: "question" | "approval" | "connection";
  assignmentId: string;
  waitId?: string;
  name: string;
};

export function WorkRequest({
  roomId, target, verified, assignments, onClose,
}: {
  roomId: string;
  target: RequestTarget;
  verified: boolean;
  assignments: (messageId: string) => readonly Pick<RoomTimelineAssignment, "id" | "status" | "assignee">[];
  onClose: () => void;
}) {
  const t = useTranslations("realRoomPeople");
  const heading = useId();
  const controller = useRef<AbortController | null>(null);
  const submitted = useRef<{ text: string; key: string }>(null);
  const [body, setBody] = useState("");
  const [sending, setSending] = useState(false);
  const [error, setError] = useState(false);
  const [receipt, setReceipt] = useState<RoomCommandReceipt | null>(null);
  useEffect(() => () => controller.current?.abort(), []);
  const progress = verified && receipt?.messageId ? assignments(receipt.messageId) : [];
  const valid = body.trim().length > 0 && Array.from(body.trim()).length <= ROOM_POST_LIMITS.text;

  async function submit() {
    if (!verified || !valid || controller.current || receipt) return;
    const text = body.trim();
    if (!submitted.current || submitted.current.text !== text)
      submitted.current = { text, key: crypto.randomUUID() };
    const request = new AbortController();
    controller.current = request;
    setSending(true);
    setError(false);
    try {
      const result = await submitRoomCommand(roomId, {
        operation: "room_post",
        text,
        ...(target === "automatic" ? { requestAgent: true } :
          { recipientIds: [{ kind: "agent", id: target.id }] }),
      }, submitted.current.key, request.signal);
      if (!request.signal.aborted) setReceipt(result);
    } catch {
      if (!request.signal.aborted) setError(true);
    } finally {
      if (controller.current === request) controller.current = null;
      if (!request.signal.aborted) setSending(false);
    }
  }

  return (
    <section className="office-side-panel office-paper" data-office-panel="request" aria-labelledby={heading}
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.defaultPrevented) {
          event.preventDefault();
          onClose();
        }
      }}>
      <header className="office-paper-heading">
        <div><h2 id={heading}>{t("requestWork")}</h2>
          <p>{target === "automatic" ? t("automatic") : target.name}</p></div>
        <button type="button" onClick={onClose} aria-label={t("close")}>×</button>
      </header>
      <form onSubmit={(event) => { event.preventDefault(); void submit(); }}>
        <div className="office-paper-body">
          {receipt ? (
            <div role="status" className="office-action-receipt">
              <strong>{t("received")}</strong>
              {progress.map((row) => <p key={row.id} data-office-request-assignment={row.id}>
                {row.assignee.displayName} · {t("workStatus." + row.status)}
              </p>)}
              {target === "automatic" && progress.length === 0 && <a href={`/projects/${roomId}?panel=work`}>
                {t("checkRouting")}
              </a>}
            </div>
          ) : <label>{t("requestBody")}
            <textarea autoFocus rows={6} value={body} disabled={sending} onChange={(event) => setBody(event.target.value)} />
          </label>}
          {error && <p role="alert">{t("commandError")}</p>}
        </div>
        <footer className="office-paper-actions">
          <button type="button" onClick={onClose}>{t(receipt ? "close" : "cancel")}</button>
          {!receipt && <button type="submit" className="office-primary" disabled={!verified || !valid || sending}>
            {t(sending ? "sending" : "send")}
          </button>}
        </footer>
      </form>
    </section>
  );
}

type Answer = Extract<import("@moldy/room-client/room-command").RoomCommand, { operation: "room_answer" }>["answer"];
type Decision = Answer | "approve" | "reject";

function findWait(items: readonly RoomTimelineItem[], target: DecisionTarget) {
  return items.find((item) =>
    item.kind === "wait" && item.status === "pending" && item.canDecide === true &&
    item.assignmentId === target.assignmentId && item.waitReason === target.kind &&
    (!target.waitId || item.id === target.waitId) && (item.answer || item.approval));
}

export function WorkDecision({ roomId, target, onClose, onChanged, onApprovalConfirmed }: {
  roomId: string;
  target: DecisionTarget;
  onClose: () => void;
  onChanged: () => void;
  onApprovalConfirmed?: (id: string) => void;
}) {
  const t = useTranslations("realRoomPeople");
  const ref = useRef<HTMLDialogElement>(null);
  const title = useId();
  const lifecycle = useRef<AbortController>(null);
  const busy = useRef(false);
  const submission = useRef<{ decision: string; key: string }>(null);
  const [wait, setWait] = useState<RoomTimelineItem | null>();
  const [answer, setAnswer] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(false);
  useEffect(() => {
    const node = ref.current!;
    const opener = document.activeElement;
    const controller = new AbortController();
    lifecycle.current = controller;
    node.showModal();
    void readRoomAssignmentSnapshot(roomId, target.assignmentId, controller.signal).then((page) => {
      if (controller.signal.aborted) return;
      const allowed = page.assignments.some((row) => row.id === target.assignmentId && row.detailAllowed);
      setWait(allowed ? findWait(page.items, target) ?? null : null);
    }).catch(() => { if (!controller.signal.aborted) setWait(null); });
    return () => {
      controller.abort();
      node.close();
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus({ preventScroll: true });
    };
  }, [roomId, target]);

  async function decide(decision: Decision) {
    const signal = lifecycle.current?.signal;
    if (!signal || signal.aborted || !wait || busy.current) return;
    busy.current = true;
    setSaving(true);
    setError(false);
    try {
      const current = await loadRoomInlineWait(roomId, target.assignmentId, wait.id, wait.version, signal);
      if (!current) { setWait(null); return; }
      if (typeof decision === "string") {
        if (!current.approval?.decisions.includes(decision)) { setWait(null); return; }
        signal.throwIfAborted();
        const endpoint = "/api/approvals/" + current.approval.approvalId + "/decision";
        // Once sent, the command may commit even if the stream closes the dialog first.
        const result = await apiFetch<{ id: string; room_id: string; assignment_id: string; status: string }>(endpoint, {
          method: "POST", body: JSON.stringify({ decisions: [{ type: decision }] }),
          signal: signalForOrgScope(currentOrgScope(), endpoint),
        });
        if (decision === "approve" && result?.status === "approved" &&
            result.id === current.approval.approvalId && result.room_id === roomId &&
            result.assignment_id === target.assignmentId) onApprovalConfirmed?.(result.id);
      } else {
        if (!current.answer || current.answer.kind !== decision.kind) { setWait(null); return; }
        const key = JSON.stringify(decision);
        if (!submission.current || submission.current.decision !== key)
          submission.current = { decision: key, key: crypto.randomUUID() };
        await submitRoomCommand(roomId, {
          operation: "room_answer", assignmentId: target.assignmentId,
          waitId: current.id, answerToken: current.answer.answerToken, answer: decision,
        }, submission.current.key, signal);
      }
      if (!signal.aborted) {
        onClose();
        onChanged();
      }
    } catch (failure) {
      if (!signal.aborted) {
        if (failure instanceof ApiError && [401, 403, 404, 409, 410].includes(failure.status)) setWait(null);
        else setError(true);
      }
    } finally {
      busy.current = false;
      if (!signal.aborted) setSaving(false);
    }
  }

  return <dialog ref={ref} className="office-decision office-paper" data-office-decision={target.kind}
    aria-labelledby={title} onCancel={(event) => { event.preventDefault(); if (!saving) onClose(); }}>
    <header className="office-paper-heading">
      <div><h2 id={title}>{t("decision." + target.kind)}</h2><p>{target.name}</p></div>
      <button type="button" disabled={saving} onClick={onClose} aria-label={t("close")}>×</button>
    </header>
    <div className="office-paper-body">
      {wait === undefined && <p role="status">{t("loading")}</p>}
      {wait === null && <p role="status">{t("decisionUnavailable")}</p>}
      {wait?.approval && <>
        <strong>{t("tools." + wait.approval.tool)}</strong>
        {wait.approval.peer && <><p>{wait.approval.peer.targetName}</p><p>{wait.approval.peer.question}</p></>}
      </>}
      {wait?.answer && "prompt" in wait.answer && <p>{wait.answer.prompt}</p>}
      {wait?.answer?.kind === "text" && <label>{t("answer")}
        <textarea id={title + "-answer"} rows={3} value={answer} disabled={saving} onChange={(event) => setAnswer(event.target.value)} />
      </label>}
      {error && <p role="alert">{t("commandError")}</p>}
    </div>
    <footer className="office-paper-actions">
      {wait?.approval?.decisions.map((option) => <button key={option} type="button" disabled={saving}
        className={option === "approve" ? "office-primary" : undefined} onClick={() => void decide(option)}>{t(option)}</button>)}
      {wait?.answer?.kind === "option" && wait.answer.options.map(({ index, label }) =>
        <button key={index} type="button" disabled={saving} onClick={() => void decide({ kind: "option", optionIndex: index })}>{label}</button>)}
      {wait?.answer?.kind === "connection" && wait.answer.actions.map((action) => {
        const model = wait.answer;
        return <button key={action} type="button" disabled={saving} onClick={() => {
          if (model?.kind === "connection") void decide({ kind: "connection", action, attempt: model.attempt });
        }}>{t("connection." + action)}</button>;
      })}
      {wait?.answer?.kind === "text" && <button type="button" className="office-primary" disabled={saving || !answer.trim()}
        onClick={() => void decide({ kind: "text", text: answer.trim() })}>{t("send")}</button>}
    </footer>
  </dialog>;
}
