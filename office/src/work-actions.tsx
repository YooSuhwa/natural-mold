import { useEffect, useRef, useState } from "react";
import { useTranslations } from "use-intl";
import { readOfficeRoutingChoice, type OfficeRoutingChoice } from "@moldy/room-client/office-routing";
import { submitRoomCommand } from "@moldy/room-client/room-client";
import type { RoomCommand } from "@moldy/room-client/room-command";
import type { RoomRosterEntry, RoomTimelineAssignment, RoomTimelineItem } from "@moldy/room-client/room-types";
import { OfficeIcon } from "./office-icon";
import { handoffSources, type WorkEntry } from "./work-inbox";

export type WorkActions = {
  authors: readonly RoomRosterEntry[];
  roomId: string;
  refresh(): Promise<void>;
};

function useAction({ roomId, refresh }: WorkActions) {
  const t = useTranslations("realRoom.desk");
  const running = useRef<AbortController | null>(null);
  const prior = useRef<{ data: string; key: string } | null>(null);
  const [state, setState] = useState<"idle" | "sending" | "sent" | "failed">("idle");
  useEffect(() => () => running.current?.abort(), []);
  async function send(command: RoomCommand) {
    if (running.current || state === "sent") return;
    const data = JSON.stringify(command);
    if (prior.current?.data !== data) prior.current = { data, key: crypto.randomUUID() };
    const controller = new AbortController();
    running.current = controller;
    setState("sending");
    try {
      await submitRoomCommand(roomId, command, prior.current.key, controller.signal);
      if (!controller.signal.aborted) setState("sent");
    } catch {
      if (!controller.signal.aborted) setState("failed");
    } finally {
      running.current = null;
      if (!controller.signal.aborted) void refresh();
    }
  }
  return {
    send,
    busy: state === "sending" || state === "sent",
    feedback: state !== "idle" && <p role={state === "failed" ? "alert" : "status"}>{t(state)}</p>,
  };
}

function OpinionChoice({ candidates, taskId, send, busy }: Pick<ReturnType<typeof useAction>, "busy" | "send"> & {
  candidates: RoomRosterEntry[];
  taskId: string;
}) {
  const t = useTranslations("realRoom.desk");
  const role = useTranslations();
  const [selected, setSelected] = useState<string[]>([]);
  const stale = selected.some(id => !candidates.some(person => person.id === id));
  const [agentId, ...opinionPeerIds] = selected;
  return <details className="work-transfer work-opinions">
    <summary>{t("opinionChoice")}</summary>
    <fieldset className="work-sources" disabled={busy}>
      <legend>{t("opinionHint")}</legend>
      {candidates.map(person => {
        const job = person.roleLabel;
        const known = job === "researcher" || job === "writer" || job === "reviewer";
        return <label key={person.id}>
          <input type="checkbox" checked={selected.includes(person.id)}
            disabled={selected.length >= 8 && !selected.includes(person.id)}
            onChange={event => {
              const add = event.target.checked;
              setSelected(ids => add ? [...ids, person.id] : ids.filter(id => id !== person.id));
            }}/>
          <span><strong>{person.displayName}</strong>{person.publicSuffix && " · " + person.publicSuffix}
            <span>{person.isTeamLead ? role("realRoom.teamLead") : role(known ? job : "member")}</span>
          </span>
        </label>;
      })}
    </fieldset>
    {stale && <p role="alert">{t("opinionChanged")}</p>}
    <div className="work-controls">
      <button type="button" className="work-primary" disabled={busy || stale || selected.length < 2}
        onClick={() => void send({operation: "room_assign", taskId, expectedAssignmentId: null,
          agentId, opinionPeerIds})}>{t("opinionSelected", { count: selected.length })}</button>
      {!!selected.length && <button type="button" disabled={busy} onClick={() => setSelected([])}>{t("resetSources")}</button>}
    </div>
  </details>;
}

export function ChooseAgent({ actions, messageId }: { actions: WorkActions; messageId: string }) {
  const t = useTranslations("realRoom.desk");
  const c = useTranslations("collaboration");
  const [choice, setChoice] = useState<OfficeRoutingChoice | null>();
  const [attempt, retry] = useState(0);
  const { send, busy, feedback } = useAction(actions);
  useEffect(() => {
    const controller = new AbortController();
    setChoice(undefined);
    readOfficeRoutingChoice(actions.roomId, messageId, controller.signal).then(row => {
      if (!controller.signal.aborted) setChoice(row);
    }).catch(() => { if (!controller.signal.aborted) setChoice(null); });
    return () => controller.abort();
  }, [messageId, actions.roomId, attempt]);
  if (choice === undefined) return <p role="status">{t("checking")}</p>;
  const routing = choice?.routing_choices;
  if (!choice || !routing) return <div className="work-controls">
    <span>{t("noRouting")}</span>
    <button onClick={() => retry(attempt + 1)}>{t("refresh")}</button>
  </div>;
  const candidates = actions.authors.filter(a => a.canRequest && a.kind === "agent" && routing.candidate_ids.includes(a.id));
  const recommended = candidates.find(a => a.id === routing.recommended_id);
  const steps = routing.plan ? [...routing.plan.parallel, ...routing.plan.following] : [];
  const assign = (agentId: string, planToken?: string) => send({
    operation: "room_assign", taskId: choice.task_id, expectedAssignmentId: null, agentId,
    ...(planToken ? { planToken } : {}),
  });
  return <section className="work-card">
    {recommended && routing.plan_token && steps.length > 0 &&
      steps.every(step => candidates.some(person => person.id === step.agent_id)) && <>
        <h3>{t("plan")}</h3>
        <ul>{steps.map(step => <li key={step.agent_id + step.purpose}>
          {candidates.find(a => a.id === step.agent_id)?.displayName} · {c("purposes." + step.purpose)}
        </li>)}</ul>
        <button className="work-primary" disabled={busy} onClick={() => void assign(recommended.id, routing.plan_token ?? undefined)}>{t("startPlan")}</button>
      </>}
    <p>{t(routing.no_action_suggested ? "maybeChat" : candidates.length ? "choose" : "noAgent")}</p>
    <div className="work-controls">
      {candidates.map(person => <button type="button" key={person.id} disabled={busy}
        className={recommended === person ? "work-primary" : undefined}
        onClick={() => void assign(person.id)}>{t("assign", { name: person.displayName })}</button>)}
      <button disabled={busy} onClick={() => void send({ operation: "room_close_request", taskId: choice.task_id, decision: "dismiss" })}>{t("dismiss")}</button>
    </div>
    {routing.can_request_opinions && candidates.length > 1 &&
      <OpinionChoice taskId={choice.task_id} candidates={candidates} send={send} busy={busy}/>}
    {feedback}
  </section>;
}

type ResultActionProps = {
  row: RoomTimelineAssignment;
  item: RoomTimelineItem;
  actions: WorkActions;
};

export function ReleaseResult({ row, item, actions }: ResultActionProps) {
  const t = useTranslations("realRoom.desk");
  const [confirm, setConfirm] = useState(false);
  const { send, busy, feedback } = useAction(actions);
  if (!row.detailAllowed || !item.canPublish || !row.canPublish || item.status !== "preview") return null;
  return <>
    {!confirm ? <button className="work-primary" onClick={() => setConfirm(true)}><OfficeIcon name="stamp" />{t("reviewResult")}</button> :
      <div className="work-confirm">
        <p>{t("confirmShare")}</p>
        <div className="work-controls">
          <button className="work-primary" disabled={busy} onClick={() => void send({
            operation: "room_publish", assignmentId: row.id, resultId: item.id, expectedVersion: item.version,
          })}>{t("share")}</button>
          <button disabled={busy} onClick={() => setConfirm(false)}>{t("cancel")}</button>
        </div>
      </div>}
    {feedback}
  </>;
}

const purposes = ["review", "draft", "investigate", "aggregate"] as const;

export function PassResult({ row, item, actions, entry }: ResultActionProps & { entry: WorkEntry }) {
  const t = useTranslations("realRoom.desk");
  const c = useTranslations("collaboration");
  const [agent, setAgent] = useState("");
  const [selected, setSelected] = useState<string[]>([]);
  const [purpose, setPurpose] = useState<typeof purposes[number]>("review");
  const { send, busy, feedback } = useAction(actions);
  const candidates = actions.authors.filter(a => a.canRequest && a.kind === "agent" && a.id !== row.assignee.id);
  if (!candidates.length || !row.canHandoff || item.status !== "published") return null;
  const options = handoffSources(entry, row).map(source => ({
    ...source, key: source.ref.resultId + "/" + source.ref.version,
  }));
  const materials = options.filter(option => selected.includes(option.key)).map(option => option.ref);
  // If a selected version disappears, require a fresh choice before sending.
  const stale = materials.length !== selected.length;
  return <details className="work-transfer"><summary>{t("handoff")}</summary>
    {options.length > 0 && <fieldset className="work-sources" disabled={busy}>
      <legend>{t("includeSources")}</legend>
      {options.map(({ key, attempt, name, body }) =>
        <label key={key}>
          <input type="checkbox" checked={selected.includes(key)}
            disabled={selected.length >= 15 && !selected.includes(key)}
            onChange={e => {
              const include = e.target.checked;
              setSelected(ids => include ? [...ids, key] : ids.filter(id => id !== key));
            }} />
          <span><strong>{t("priorSource", { name: name ?? c("unknownPerson"), attempt })}</strong>
            <span>{body}</span>
          </span>
        </label>)}
    </fieldset>}
    {stale && <div className="work-controls">
      <p role="alert">{t("sourcesChanged")}</p>
      <button type="button" disabled={busy} onClick={() => setSelected([])}>{t("resetSources")}</button>
    </div>}
    <div className="work-controls">
      <label>{t("to")}<select disabled={busy} value={agent} onChange={e => setAgent(e.target.value)}>
        <option value="">{t("select")}</option>
        {candidates.map(p => <option key={p.id} value={p.id}>{p.displayName}</option>)}
      </select></label>
      <label>{t("purpose")}<select disabled={busy} value={purpose} onChange={e => {
        const value = purposes.find(p => p === e.target.value);
        if (value) setPurpose(value);
      }}>{purposes.map(p => <option key={p} value={p}>{c("purposes." + p)}</option>)}</select></label>
      <button className="work-primary" disabled={busy || stale || !candidates.some(p => p.id === agent)}
        onClick={() => void send({
          operation: "room_assign", taskId: row.taskId, agentId: agent, expectedAssignmentId: row.id,
          handoff: { resultId: item.id, version: item.resultVersion ?? item.version, purpose,
            ...(materials.length ? { materials } : {}) },
        })}>{t("pass")}</button>
    </div>
    {feedback}
  </details>;
}

export function RetryWork({ row, actions, version }: {
  row: RoomTimelineAssignment; actions: WorkActions; version: number;
}) {
  const t = useTranslations("realRoom.desk");
  const { send, busy, feedback } = useAction(actions);
  return <div className="work-controls">
    <button disabled={busy} onClick={() => void send({operation: "room_retry", assignmentId: row.id, messageId: row.messageId, expectedVersion: version})}>{t("retry")}</button>
    {feedback}
  </div>;
}
