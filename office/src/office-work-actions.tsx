import { useEffect, useId, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { WorkText } from "./work-text";
import { DecisionAvatar } from "./decision-avatar";
import { OfficeIcon } from "./office-icon";
import { apiFetch, ApiError } from "@moldy/room-client/api-client";
import { currentOrgScope, signalForOrgScope } from "@moldy/room-client/org-scope-signal";
import {
  canWriteRoomAnswer, pickRoomChoice, roomQuestionDecision, type RoomAnswerDecision, type RoomCommand,
} from "@moldy/room-client/room-command";
import {
  loadRoomInlineWait,
  readRoomAssignmentSnapshot,
  submitRoomCommand,
} from "@moldy/room-client/room-client";
import type { RoomRosterEntry, RoomTimelineItem } from "@moldy/room-client/room-types";
import "./office-work-actions.css";

export type WorkCommand = Extract<RoomCommand, {
  operation: "room_assign" | "room_close_request" | "room_publish" | "room_retry";
}>;

export async function submitWorkAction(roomId: string, command: WorkCommand, key: string, signal: AbortSignal) {
  await submitRoomCommand(roomId, command, key, signal);
}

export async function submitWorkFollowup(
  roomId: string, assignmentId: string, text: string, key: string, signal: AbortSignal,
) {
  const { workStatus } = await submitRoomCommand(roomId, {
    operation: "room_followup", assignmentId, text,
  }, key, signal);
  if (workStatus !== "applied" && workStatus !== "held" && workStatus !== "waiting")
    throw new Error("Unexpected follow-up receipt");
  return workStatus;
}

export type DecisionTarget = {
  kind: "question" | "approval" | "connection";
  assignmentId: string;
  waitId?: string;
  name: string;
};

type Decision = RoomAnswerDecision | "approve" | "reject";

function findWait(items: readonly RoomTimelineItem[], target: DecisionTarget) {
  return items.find((item) =>
    item.kind === "wait" && item.status === "pending" && item.canDecide === true &&
    item.assignmentId === target.assignmentId && item.waitReason === target.kind &&
    (!target.waitId || item.id === target.waitId) && (item.answer || item.approval));
}

export function WorkDecision({ roomId, target, author, onClose, onChanged, onApprovalConfirmed, onResolved }: {
  roomId: string;
  target: DecisionTarget;
  author?: RoomRosterEntry;
  onClose: () => void;
  onChanged: () => void;
  onResolved?: (kind: "approved" | "answered" | "rejected") => void;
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
  const [choices, setChoices] = useState<number[]>([]);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState(false);
  const slot = wait?.answer;
  const questionAnswer = roomQuestionDecision(slot, answer, choices);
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
        const result = await apiFetch<{ id: string; room_id: string; assignment_id: string; status: string }>(endpoint, {
          method: "POST", body: JSON.stringify({ decisions: [{ type: decision }] }),
          signal: signalForOrgScope(currentOrgScope(), endpoint),
        });
        if (!signal.aborted && result &&
            result.id === current.approval.approvalId && result.room_id === roomId &&
            result.assignment_id === target.assignmentId) {
          if (decision === "approve" && result.status === "approved") {
            onApprovalConfirmed?.(result.id);
            onResolved?.("approved");
          } else if (decision === "reject" && result.status === "rejected") onResolved?.("rejected");
        }
      } else {
        if (!current.answer || (current.answer.kind !== decision.kind &&
          !(decision.kind === "text" && canWriteRoomAnswer(current.answer)))) { setWait(null); return; }
        const key = JSON.stringify(decision);
        if (!submission.current || submission.current.decision !== key)
          submission.current = { decision: key, key: crypto.randomUUID() };
        await submitRoomCommand(roomId, {
          operation: "room_answer", assignmentId: target.assignmentId,
          waitId: current.id, answerToken: current.answer.answerToken, answer: decision,
        }, submission.current.key, signal);
        if (!signal.aborted) onResolved?.("answered");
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
    aria-labelledby={title} aria-busy={saving} onCancel={(event) => { event.preventDefault(); if (!saving) onClose(); }}>
    <header className="office-paper-heading">
      <DecisionAvatar src={author?.avatarRef} initials={author?.avatarInitials} color={author?.avatarColor}
        name={author?.displayName ?? target.name} />
      <div className="office-decision-title">
        <h2 id={title}><OfficeIcon name={target.kind === "approval" ? "stamp" : target.kind === "connection" ? "route" : "chat"} />{t("decision." + target.kind)}</h2>
        <p>{target.name}</p>
      </div>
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
      {wait?.answer && "prompt" in wait.answer && <div className="office-decision-prompt"><WorkText text={wait.answer.prompt} /></div>}
      {(slot?.kind === "option" || slot?.kind === "options") && <fieldset className="office-decision-choices" disabled={saving}>
        <legend>{slot.kind === "options"
          ? slot.minSelections === slot.maxSelections
            ? t("decisionExactChoices", { count: slot.minSelections })
            : t("decisionMultiChoices", { min: slot.minSelections, max: slot.maxSelections })
          : t("decisionChoices")}</legend>
        {slot.options.map(({ index, label }) => (
          <label key={index}>
            <input type={slot.kind === "options" ? "checkbox" : "radio"} name={title + "-choice"}
              checked={choices.includes(index)}
              disabled={slot.kind === "options" && choices.length >= slot.maxSelections && !choices.includes(index)}
              onChange={() => {
              setChoices((current) => pickRoomChoice(current, index, slot.kind === "options"));
              setAnswer("");
            }} />
            <span>{label}</span>
          </label>
        ))}
      </fieldset>}
      {error && <p role="alert">{t("commandError")}</p>}
    </div>
    {slot && slot.kind !== "connection" && <footer className="office-decision-compose office-paper-actions">
      {canWriteRoomAnswer(slot) && <textarea aria-label={t(slot.kind === "text" ? "answer" : "customAnswer")}
        placeholder={t("answerPlaceholder")} rows={slot.kind === "text" ? 2 : 1} value={answer} disabled={saving} onChange={(event) => {
        setAnswer(event.target.value);
        setChoices([]);
      }} />}
      <button type="button" className="office-decision-send" disabled={saving || !questionAnswer}
        onClick={() => { if (questionAnswer) void decide(questionAnswer); }}><OfficeIcon name="send" />{t(saving ? "sending" : "send")}</button>
    </footer>}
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
