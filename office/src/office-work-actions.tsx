import { useEffect, useId, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { OfficeIcon } from "./office-icon";
import { apiFetch, ApiError } from "@moldy/room-client/api-client";
import { currentOrgScope, signalForOrgScope } from "@moldy/room-client/org-scope-signal";
import { ROOM_POST_LIMITS } from "@moldy/room-client/room-command-limits";
import {
  loadRoomInlineWait,
  readRoomAssignmentSnapshot,
  submitRoomCommand,
} from "@moldy/room-client/room-client";
import type { RoomTimelineItem } from "@moldy/room-client/room-types";
import "./office-work-actions.css";

export type DecisionTarget = {
  kind: "question" | "approval" | "connection";
  assignmentId: string;
  waitId?: string;
  name: string;
};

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
  const [choice, setChoice] = useState<number | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(false);
  const slot = wait?.answer;
  const text = answer.trim();
  const questionAnswer: Answer | null = slot?.kind === "option" && choice !== null
    ? { kind: "option", optionIndex: choice }
    : slot && slot.kind !== "connection" && text && [...text].length <= ROOM_POST_LIMITS.text
      ? { kind: "text", text }
      : null;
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
        if (!current.answer || (current.answer.kind !== decision.kind &&
          !(current.answer.kind === "option" && decision.kind === "text"))) { setWait(null); return; }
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
      <span className="office-decision-emblem" aria-hidden="true">{target.kind === "approval" ? "!" : "?"}</span>
      <div className="office-decision-title"><h2 id={title}>{t("decision." + target.kind)}</h2><p>{target.name}</p></div>
      <button type="button" className="office-paper-close" disabled={saving} onClick={onClose} aria-label={t("close")}><OfficeIcon name="close" /></button>
    </header>
    <div className="office-paper-body">
      {wait === undefined && <p role="status">{t("loading")}</p>}
      {wait === null && <p role="status">{t("decisionUnavailable")}</p>}
      {wait?.approval && <>
        <div className="office-decision-tool">
          <OfficeIcon name="stamp" />
          <strong>{t.has("tools." + wait.approval.tool) ? t("tools." + wait.approval.tool) : wait.approval.tool}</strong>
        </div>
        {wait.approval.peer && <dl className="office-decision-details">
          <dt>{t("approvalRecipient")}</dt><dd>{wait.approval.peer.targetName}</dd>
          <dt>{t("decision.question")}</dt><dd>{wait.approval.peer.question}</dd>
        </dl>}
        <p className="office-decision-hint">{t("newApproval")}</p>
      </>}
      {wait?.answer && "prompt" in wait.answer && <p className="office-decision-prompt">{wait.answer.prompt}</p>}
      {wait?.answer?.kind === "option" && <fieldset className="office-decision-choices" disabled={saving}>
        <legend>{t("decisionChoices")}</legend>
        {wait.answer.options.map(({ index, label }) => (
          <label key={index}>
            <input type="radio" name={title + "-choice"} checked={choice === index} onChange={() => {
              setChoice(index);
              setAnswer("");
            }} />
            <span>{label}</span>
          </label>
        ))}
      </fieldset>}
      {slot && slot.kind !== "connection" && <div className="office-decision-compose">
        <textarea aria-label={t(slot.kind === "option" ? "customAnswer" : "answer")}
          placeholder={t("answerPlaceholder")} rows={slot.kind === "option" ? 1 : 2} value={answer} disabled={saving} onChange={(event) => {
          setAnswer(event.target.value);
          setChoice(null);
        }} />
        <button type="button" className="office-decision-send" disabled={saving || !questionAnswer}
          onClick={() => { if (questionAnswer) void decide(questionAnswer); }}>
          {t("send")}
        </button>
      </div>}
      {error && <p role="alert">{t("commandError")}</p>}
    </div>
    {(wait?.approval || slot?.kind === "connection") && <footer className="office-paper-actions">
      {wait?.approval?.decisions.map((option) => <button key={option} type="button" disabled={saving}
        data-choice={option} onClick={() => void decide(option)}>
        <OfficeIcon name={option === "approve" ? "stamp" : "close"} />{t(option)}
      </button>)}
      {wait?.answer?.kind === "connection" && wait.answer.actions.map((action) => {
        const model = wait.answer;
        return <button key={action} type="button" disabled={saving} onClick={() => {
          if (model?.kind === "connection") void decide({ kind: "connection", action, attempt: model.attempt });
        }}>{t("connection." + action)}</button>;
      })}
    </footer>}
  </dialog>;
}
