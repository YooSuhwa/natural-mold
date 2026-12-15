import type { RoomRosterEntry, RoomTimelineAssignment, RoomTimelineItem, RoomTimelineMessage } from "@moldy/room-client/room-types";
import type { OfficeRoomState } from "./room-reader";
import { layoutKey } from "./scene/room-seats";

export type Activity = NonNullable<OfficeRoomState["activity"]>;
export type WorkTarget = { messageId: string } | { assignmentId: string } | "latest";
export type WorkStage = "unassigned" | "routing" | "working" | "waiting" | "review" | "ready" | "stopped" | "collecting";

export interface WorkEntry {
  message: RoomTimelineMessage;
  rows: RoomTimelineAssignment[];
  stage: WorkStage;
  results: RoomTimelineItem[];
}

// Keep only an address into the authorized list while the dialog is checking
// access. Never carry a search string, draft, name or result across the reset.
export type WorkFilter = {
  threadId: string;
  messageId: string;
  version: number;
  person?: { rowId: string; id: string; labelKey: string };
  offset: number;
  length: number;
  casing: "source" | "lower" | "upper";
};

// Display names can change independently of the original request's version.
// Check the label again against the new roster before interpreting offsets.
function labelKey(rowId: string, label: string) {
  return layoutKey(0n, rowId + label).toString(36);
}

export function locateWorkFilter(entries: readonly WorkEntry[], input: string): WorkFilter | undefined {
  const term = input.trim();
  if (!term) return;
  const query = term.toLocaleLowerCase();
  for (const { message, rows } of entries) {
    const sources = [
      { text: message.body, person: undefined },
      ...rows.flatMap(row => row.assignee.id ? [{
        text: row.assignee.displayName,
        person: { rowId: row.id, id: row.assignee.id },
      }] : []),
    ];
    for (const { text, person } of sources) {
      if (!text) continue;
      const offset = text.toLocaleLowerCase().indexOf(query);
      if (offset < 0 || text.slice(offset, offset + term.length).toLocaleLowerCase() !== query) continue;
      return {
        threadId: message.threadId, messageId: message.id, version: message.version, offset, length: term.length,
        person: person && { ...person, labelKey: labelKey(person.rowId, text) },
        casing: term === query ? "lower" : term === term.toLocaleUpperCase() ? "upper" : "source",
      };
    }
  }
}

export function restoreWorkFilter(entries: readonly WorkEntry[], mark?: WorkFilter): string {
  if (!mark) return "";
  const item = entries.find(({ message }) => message.threadId === mark.threadId &&
    message.id === mark.messageId && message.version === mark.version);
  if (!item) return "";
  const { person, offset, length } = mark;
  const text = person ? item.rows.find(row => row.id === person.rowId && row.assignee.id === person.id)
    ?.assignee.displayName : item.message.body;
  if (!text || text.length < offset + length) return "";
  if (person && labelKey(person.rowId, text) !== person.labelKey) return "";
  const matched = text.slice(offset, offset + length);
  if (mark.casing === "lower") return matched.toLocaleLowerCase();
  if (mark.casing === "upper") return matched.toLocaleUpperCase();
  return matched;
}

// A later reviewer isn't a recipient of the original post. Reuse only explicit
// mentions, resolving every one against the current, authorized Room roster.
export function requestRecipients(entry: WorkEntry, roster: readonly RoomRosterEntry[]) {
  const agents: RoomRosterEntry[] = [];
  for (const mention of entry.message.mentions) {
    if (mention.kind !== "agent") continue;
    const person = roster.find(p => p.kind === "agent" && p.id === mention.id && p.canRequest);
    if (!person) return undefined;
    agents.push(person);
  }
  const final = entry.rows.find(row => row.planStep?.purpose === "aggregate" &&
    row.planStep.output === "final" && row.assignee.kind === "agent");
  const lead = agents.length > 1 ? agents.find(p => p.id === final?.assignee.id)?.id : undefined;
  return { agents, lead };
}

// Only keep an opaque selection in the staff card. The request and its
// permissions must still come from the current, visible room timeline.
export function employeeWorkInView(
  entries: readonly WorkEntry[],
  agentId: string,
  selected: { id: string; attempt: number },
) {
  for (const entry of entries) {
    const row = entry.rows.find(item => item.id === selected.id);
    if (!row) continue;
    if (!row.detailAllowed || row.assignee.kind !== "agent" ||
        row.assignee.id !== agentId || row.attemptNo !== selected.attempt) return;
    return { id: row.id, attempt: row.attemptNo, label: entry.message.body, status: row.status };
  }
}

export type RoutingPost = { text: string; previous: ReadonlySet<string> };

export function workEntries(activity: Activity, pending: ReadonlySet<string>, sending?: RoutingPost): WorkEntry[] {
  const rowsByPost = new Map<string, RoomTimelineAssignment[]>();
  const assignments = new Map(activity.assignments.map(row => [row.id, row]));
  for (const row of assignments.values()) {
    const group = rowsByPost.get(row.messageId) ?? [];
    group.push(row);
    rowsByPost.set(row.messageId, group);
  }
  const answers = new Map<string, RoomTimelineItem[]>();
  for (const item of activity.items) {
    if (item.kind !== "result" || !item.body || !item.assignmentId) continue;
    const row = assignments.get(item.assignmentId);
    if (!row || !(item.status === "published" || (row.detailAllowed && item.status === "preview"))) continue;
    const found = answers.get(row.messageId) ?? [];
    found.push(item);
    answers.set(row.messageId, found);
  }
  const entries: WorkEntry[] = [];
  for (const message of activity.messages) {
    if (!message.body || (message.state !== "posted" && message.state !== "edited")) continue;
    const rows = rowsByPost.get(message.id) ?? [];
    const unassigned = pending.has(message.id);
    if (!rows.length && !unassigned && !message.workRequest) continue;
    const results = answers.get(message.id) ?? [];
    const current = rows.filter(row => !rows.some(other =>
      other.taskId === row.taskId && other.attemptNo > row.attemptNo));
    const active = current.some(row => row.status === "running" || row.status === "queued" ||
      (row.status === "waiting" && row.waitReason === "peer_reply"));
    const previews = results.filter(item => item.status === "preview" &&
      item.canPublish && current.some(row => row.id === item.assignmentId && row.canPublish));
    const final = current.find(row => row.planStep?.output === "final");
    const waitingForResults = !final && current.some(row => row.planStep?.output === "contribution" &&
      row.planStep.state !== "completed");
    // Assignments reach the timeline one at a time. The first answer doesn't
    // tell us how many other opinions the requester selected.
    const collectingOpinions = current.some(row => row.planStep?.output === "opinion" &&
      row.planStep.state === "running");
    const required = final ? [final] : current.filter(row =>
      !current.some(parent => parent.peerExchanges?.some(ex => ex.detailAssignmentId === row.id)));
    let stage: WorkStage;
    if (!current.length) {
      // A live post can reach the roster before the command returns its routing decision.
      const routing = sending && message.author.isSelf && sending.text === message.body &&
        !sending.previous.has(message.id);
      stage = unassigned && !routing ? "unassigned" : "routing";
    }
    else if (current.some(row => row.status === "waiting" && row.waitReason !== "peer_reply")) stage = "waiting";
    else if (active) stage = "working";
    else if (current.some(row => ["failed", "canceled", "rejected"].includes(row.status) ||
      row.planStep?.state === "stopped")) stage = "stopped";
    else if (waitingForResults && previews.length) stage = "review";
    else if (waitingForResults || collectingOpinions || !results.length ||
      required.some(row => !results.some(item => item.assignmentId === row.id))) stage = "collecting";
    else stage = "ready";
    entries.push({ message, rows, stage, results });
  }
  return entries.reverse();
}

export function followupMode(entry: WorkEntry, row: RoomTimelineAssignment) {
  if (!entry.message.author.isSelf || !row.detailAllowed || !row.canFollowup ||
    row.messageId !== entry.message.id || entry.rows.some(other =>
      other.taskId === row.taskId && other.attemptNo > row.attemptNo)) return;
  return row.status === "queued" || row.status === "running" || row.status === "waiting"
    ? "supplement" : "revise";
}

export function handoffSources(entry: WorkEntry, current: RoomTimelineAssignment) {
  const prior = entry.rows.filter(row => row.taskId === current.taskId && row.requestId === current.requestId &&
    row.messageId === current.messageId && current.messageId === entry.message.id &&
    row.status === "completed" && row.attemptNo < current.attemptNo);
  const seen = new Set<string>();
  return entry.results.flatMap(item => {
    if (item.kind !== "result" || item.status !== "published" || !item.body || seen.has(item.id)) return [];
    const row = prior.find(candidate => candidate.id === item.assignmentId);
    if (!row) return [];
    seen.add(item.id);
    return [{
      ref: { resultId: item.id, version: item.resultVersion ?? item.version },
      attempt: row.attemptNo, name: row.assignee.displayName, body: item.body,
    }];
  }).sort((a, b) => b.attempt - a.attempt);
}

export function changedWorkNotice(entries: readonly WorkEntry[], previous: ReadonlyMap<string, WorkStage>) {
  let restarted: string | undefined;
  for (const { message, stage } of entries) {
    const before = previous.get(message.id);
    if (!message.author.isSelf || !before || before === stage) continue;
    if (before === "routing" && stage === "unassigned") return message.id;
    if (["ready", "review", "waiting", "stopped"].includes(stage)) return message.id;
    if (stage === "working" && ["ready", "review", "waiting", "stopped", "unassigned"].includes(before))
      restarted ??= message.id;
  }
  return restarted;
}

export function entryForTarget(entries: readonly WorkEntry[], target: WorkTarget) {
  if (target === "latest") return entries[0];
  return "messageId" in target
    ? entries.find(entry => entry.message.id === target.messageId)
    : entries.find(entry => entry.rows.some(row => row.id === target.assignmentId));
}
