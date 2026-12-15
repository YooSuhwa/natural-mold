import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useLocale, useTranslations } from "use-intl";
import { WorkText } from "./work-text";
import { readRoomAssignmentSnapshot, readRoomHistory } from "@moldy/room-client/room-client";
import type { RoomTimelineAssignment, RoomTimelineItem } from "@moldy/room-client/room-types";
import { OfficeIcon } from "./office-icon";
import { ChooseAgent, PassResult, ReleaseResult, RetryWork, type WorkActions } from "./work-actions";
import { WorkFollowup, type FollowupReceipt } from "./work-followup";
import {
  entryForTarget, followupMode, locateWorkFilter, restoreWorkFilter, workEntries,
  type Activity, type WorkEntry, type WorkFilter, type WorkTarget,
} from "./work-inbox";
import "./work-inbox.css";

type Props = {
  roomId: string;
  activity: Activity;
  entries: WorkEntry[];
  target: WorkTarget;
  onSelect(target: WorkTarget): void;
  actions?: WorkActions;
  onClose(): void;
  onDraft?: (messageId: string) => void;
  answerFor?: (row: RoomTimelineAssignment) => (() => void) | undefined;
  historyReady: boolean;
  loadOlder(signal: AbortSignal): Promise<string | undefined>;
};

function AnswerText({ item }: { item: RoomTimelineItem }) {
  const t = useTranslations("realRoom.desk");
  const [copied, copy] = useState<boolean>();
  return <>
    <div className="work-answer-header">
      <strong>{t(item.status === "published" ? "shared" : "preview")}</strong>
      <button type="button" onClick={() => {
        if (item.body) void navigator.clipboard.writeText(item.body).then(() => copy(true), () => copy(false));
      }}>{t(copied === undefined ? "copy" : copied ? "copied" : "copyError")}</button>
    </div>
    <WorkText text={item.body ?? ""} />
  </>;
}

function Assignment({ row, entry, activity, actions, onAnswer, onAccepted }: {
  onAccepted(receipt: FollowupReceipt): void;
  row: RoomTimelineAssignment;
  entry: WorkEntry;
  activity: Activity;
  actions?: WorkActions;
  onAnswer?: () => void;
}) {
  const t = useTranslations("realRoom.desk");
  const p = useTranslations("realRoomPeople");
  const motion = useTranslations("realRoom.workMotion");
  const c = useTranslations("collaboration");
  const answers = entry.results.filter(item => item.assignmentId === row.id);
  const progress = row.detailAllowed && row.status === "running"
    ? activity.progress?.filter(update => update.assignmentId === row.id).at(-1)?.text : undefined;
  const exchanges = row.detailAllowed ? row.peerExchanges : undefined;
  const label = row.assignee.displayName ?? c("unknownPerson");
  const active = row.status === "running" || row.status === "queued" || row.status === "waiting";
  const later = entry.rows.some(other => other.taskId === row.taskId && other.attemptNo > row.attemptNo);
  const next = !later && actions;
  const mode = followupMode(entry, row);
  const repeated = entry.rows.some(other => other.taskId === row.taskId && other.id !== row.id);
  return <section className="work-card" data-state={row.status} data-attempt={row.attemptNo}>
    <header><h3>{label}</h3>
      {repeated && <span>{p("attempt", { number: row.attemptNo })}</span>}
      {row.planStep && <span>{c("purposes." + row.planStep.purpose)}</span>}
      {row.handoff && !row.planStep && <span>{t("handed", { purpose: c("purposes." + row.handoff.purpose) })}</span>}
      <strong>{row.status === "waiting" && row.waitReason === "peer_reply" ? motion("peer") : p("workStatus." + row.status)}</strong>
    </header>
    {!!row.handoff?.materials?.length && !row.planStep &&
      <p className="work-note">{t("attachedSources", { count: row.handoff.materials.length })}</p>}
    {row.planStep && <p className="work-note">{c("outputs." + row.planStep.output)}
      {row.planStep.state === "stopped" && <> · {c("stepStates.stopped")}</>}
      {row.planStep.output === "contribution" && answers.some(item => item.status === "preview" && item.canPublish)
        && <> · {c("stepStates.awaiting_publication")}</>}
    </p>}
    {exchanges?.map(ex => <div className="work-exchange" key={ex.id}>
      <strong>{c("exchange", { sender: label, recipient: ex.recipient.displayName ?? c("unknownPerson") })}</strong>
      {ex.question && <p>{ex.question}</p>}
      <strong>{c(ex.late ? "states.late" : ex.replied ? "states.replied" : row.status === "canceled" ? "states.canceled" : "states.asked")}</strong>
      {ex.reply && <p>{ex.reply}</p>}
    </div>)}
    {progress && <p className="work-progress">{progress}</p>}
    {active && !progress && !exchanges?.length && <p className="work-note">{t(row.status)}</p>}
    {onAnswer && <button className="work-primary" onClick={onAnswer}>{p("respond")}</button>}
    {row.status === "completed" && !answers.length && <p className="work-note">{t(row.detailAllowed ? "missingResult" : "restricted")}</p>}
    {next && row.canRetry && <RetryWork actions={next} row={row} version={entry.message.version} />}
    {answers.map(item => <div className="work-result" key={item.id + "/" + item.version}>
      <AnswerText item={item}/>
      {next && <ReleaseResult actions={next} row={row} item={item} />}
      {next && <PassResult entry={entry} actions={next} row={row} item={item} />}
    </div>)}
    {actions && mode && <WorkFollowup actions={actions} row={row} mode={mode} onAccepted={onAccepted}/>}
  </section>;
}

// Fetch the selected conversation directly while the ordinary history pages
// catch up. This is a read-only preview, never a source of live actions.
function usePastWork(roomId: string, assignmentId?: string, threadId?: string) {
  const [value, set] = useState<{ roomId: string; assignmentId?: string; threadId?: string; activity?: Activity }>();
  useEffect(() => {
    if (!assignmentId && !threadId) return;
    const controller = new AbortController();
    const key = { roomId, assignmentId, threadId };
    const read = assignmentId
      ? readRoomAssignmentSnapshot(roomId, assignmentId, controller.signal)
      : readRoomHistory({ roomId, threadId, assignmentId: null }, null, controller.signal);
    read.then(page => {
      if (controller.signal.aborted) return;
      // A partial thread could make an earlier attempt look like the final result.
      if (threadId && (page.nextCursor || page.afterCursor)) set(key);
      else set({ ...key, activity: { ...page, nextCursor: null } });
    }).catch(() => { if (!controller.signal.aborted) set(key); });
    return () => controller.abort();
  }, [roomId, assignmentId, threadId]);
  return (assignmentId || threadId) && value?.roomId === roomId &&
    value.assignmentId === assignmentId && value.threadId === threadId ? value : undefined;
}

// The parent unmounts this dialog on access loss or room/identity change.
// A snapshot refresh keeps only navigation and an opaque command receipt.
export default function WorkInboxDialog(props: Props | Pick<Props, "onClose">) {
  const t = useTranslations("realRoom.desk");
  const title = useId();
  const ref = useRef<HTMLDialogElement>(null);
  const focusSearch = useRef(false);
  const [mark, remember] = useState<WorkFilter>();
  const [receipt, receive] = useState<FollowupReceipt>();
  useEffect(() => {
    const panel = ref.current!;
    panel.showModal();
    return () => panel.close();
  }, []);
  return <dialog ref={ref} className="work-inbox" aria-labelledby={title}
    onFocusCapture={e => { focusSearch.current = e.target.matches('input[type="search"]'); }}
    onCancel={e => { e.preventDefault(); props.onClose(); }}
    onClick={e => { if (e.target === e.currentTarget) props.onClose(); }}>
    <div className="work-inbox-inner">
      <header><OfficeIcon name="news"/><h2 id={title}>{t("title")}</h2>
        <button type="button" aria-label={t("close")} onClick={props.onClose}><OfficeIcon name="close"/></button>
      </header>
      {"roomId" in props ? <InboxBody {...props} mark={mark} remember={remember}
        receipt={receipt} receive={receive} focusSearch={focusSearch}/> :
        <div className="work-columns work-checking">
          <div className="work-placeholders" aria-hidden="true"><span/><span/><span/></div>
          <div className="work-search-hint" role="status">
            <OfficeIcon name="history"/>{t("checking")}
          </div>
        </div>}
    </div>
  </dialog>;
}

function InboxBody({ roomId, entries, target: selection, onSelect: select, activity, actions,
  answerFor, onDraft, historyReady, loadOlder, mark, remember, receipt, receive, focusSearch }: Props & {
    focusSearch: { current: boolean };
    mark?: WorkFilter;
    remember(mark?: WorkFilter): void;
    receipt?: FollowupReceipt;
    receive(receipt?: FollowupReceipt): void;
  }) {
  const t = useTranslations("realRoom.desk");
  const locale = useLocale();
  const latestId = entries[0]?.message.id;
  useEffect(() => {
    if (selection === "latest" && latestId) select({ messageId: latestId });
  }, [selection, latestId, select]);
  const confirmation = useRef<HTMLParagraphElement>(null);
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (focusSearch.current) field.current?.focus();
    else if (receipt) confirmation.current?.focus();
  }, [receipt, focusSearch]);
  const [older, setOlder] = useState<"busy" | "paused" | "error">();
  const controller = useRef<AbortController | null>(null);
  const active = entryForTarget(entries, selection);
  const id = typeof selection !== "string" && "assignmentId" in selection ? selection.assignmentId : undefined;
  const when = (date: string) => new Date(date).toLocaleString(locale, {month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
  const [typed, filter] = useState<string>();
  const [searched, setSearched] = useState<string[]>([]);
  const cursor = activity.nextCursor;
  const restoring = typed === undefined && !!cursor && !!mark && !entries.some(e => e.message.id === mark.messageId);
  const past = usePastWork(roomId, active ? undefined : id, restoring && !id ? mark.threadId : undefined);
  const history = past?.activity ? workEntries(past.activity, new Set()) : [];
  const current = active ?? entryForTarget(history, selection);
  // Only the bookmarked match can temporarily supplement the live list.
  const preview = restoring && history.find(e => e.message.id === mark.messageId);
  const choices = preview ? [...entries, preview] : entries;
  const search = typed ?? restoreWorkFilter(choices, mark);
  const query = search.trim().toLocaleLowerCase();
  const finding = restoring && !query;
  const rows = finding ? [] : query ? choices.filter(entry =>
    [entry.message.body, ...entry.rows.map(row => row.assignee.displayName)].some(v =>
      v?.toLocaleLowerCase().includes(query))) : choices;
  const showDetails = !finding && (!query || rows.some(entry => entry.message.id === current?.message.id));
  const previewing = !active && !!preview && current?.message.id === preview.message.id;
  useEffect(() => {
    // An automatic history read can deliver the first match after the user stops typing.
    if (typed?.trim() && !mark && rows.length) remember(locateWorkFilter(rows, typed));
  }, [typed, mark, remember, rows]);
  const highlighted = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    // The horizontal list returns to its start when a new snapshot mounts.
    // Wait for showModal before locating the selected request on first open.
    if (!showDetails || !highlighted.current) return;
    const frame = requestAnimationFrame(() =>
      highlighted.current?.scrollIntoView({ block: "nearest", inline: "nearest" }));
    return () => cancelAnimationFrame(frame);
  }, [current?.message.id, showDetails, query, previewing]);
  useEffect(() => () => controller.current?.abort(), []);
  const more = useCallback(async (cursor?: string) => {
    if (!historyReady || controller.current) return;
    const request = new AbortController();
    controller.current = request;
    setSearched(previous => cursor ? [...previous, cursor] : []);
    setOlder("busy");
    try {
      await loadOlder(request.signal);
      if (!request.signal.aborted) setOlder(undefined);
    } catch {
      if (!request.signal.aborted) setOlder("error");
    } finally {
      if (controller.current === request) controller.current = null;
    }
  }, [historyReady, loadOlder]);
  // Search the same authorized timeline as "Show earlier". Bound automatic
  // reads in long rooms and stop on a repeated cursor, error or first hit.
  const keepLooking = Boolean((restoring || (query && !rows.length)) && cursor && !older &&
    searched.length < 5 && !searched.includes(cursor));
  useEffect(() => {
    if (!historyReady || !keepLooking || !cursor) return;
    const timer = window.setTimeout(() => void more(cursor), 350);
    return () => window.clearTimeout(timer);
  }, [query, cursor, historyReady, keepLooking, more]);
  const hint = rows.length ? "pickMatch" : !cursor ? "notFound"
    : older === "error" ? "searchError" : keepLooking || older === "busy" ? "searching" : "noMatchYet";
  const searching = (query && hint === "searching") || (restoring && (keepLooking || older === "busy"));
  function stopSearch() {
    controller.current?.abort();
    controller.current = null;
    if (finding) remember(undefined);
    setOlder("paused");
  }
  const sorted = [...(current?.rows ?? [])].sort((a,b) =>
    Number(b.id === id) - Number(a.id === id) ||
    Number(b.planStep?.output === "final") - Number(a.planStep?.output === "final") ||
    b.attemptNo - a.attemptNo);
  return <div className="work-columns">
        <nav aria-label={t("history")}>
          <input ref={field} type="search" value={search} aria-label={t("search")} placeholder={t(finding ? "checking" : "search")}
            onChange={e => {
              if (searching && !e.target.value.trim()) stopSearch();
              filter(e.target.value);
              remember(locateWorkFilter(active ? [active] : [], e.target.value) ??
                locateWorkFilter(entries, e.target.value));
              setSearched([]);
              if (!controller.current) setOlder(undefined);
            }}/>
          <div className="work-list">
            {!rows.length && !query && !restoring && <p>{t("empty")}</p>}
            {rows.map(entry => <button key={entry.message.id} data-stage={entry.stage}
              ref={entry.message.id === current?.message.id ? highlighted : undefined}
              aria-current={entry.message.id === current?.message.id ? "true" : undefined}
              onClick={() => {
                receive(undefined);
                remember(locateWorkFilter([entry], search));
                select({ messageId: entry.message.id });
              }}>
              <span><strong>{t("stage."+entry.stage)}</strong><time>{when(entry.message.createdAt)}</time></span>
              <span>{entry.message.body}</span>
            </button>)}
            {cursor && (searching
              ? <button type="button" onClick={stopSearch}>{t("pauseSearch")}</button>
              : <button disabled={!historyReady || older==="busy"} onClick={() => void more()}>
                  {t(older==="error"?"refresh":query || restoring?"searchOlder":"older")}</button>)}
          </div>
        </nav>
        {!showDetails && <div role="status" className="work-search-hint">
          {hint === "searching" ? t(hint, { count: entries.length }) : t(hint)}
        </div>}
        <article hidden={!showDetails} key={(current?.message.id ?? "empty")+(id ?? "")} aria-label={t("details")} tabIndex={0}>
          {!current && <p>{t(id && !past ? "checking" : entries.length || id ? "unavailable" : "start")}</p>}
          {current && <>
            <div className="work-request" data-stage={current.stage}>
              <div><strong>{t("stage." + current.stage)}</strong><time>{when(current.message.createdAt)}</time></div>
              <p>{current.message.body}</p>
            </div>
            {previewing && <p role="status" className="work-preview-status">
              <OfficeIcon name="history"/>
              {searching ? t("historyPreview") : older === "error" ? t("searchError") :
                t("historyPaused", { action: t("searchOlder") })}
            </p>}
            {active && current.stage === "stopped" && current.message.author.isSelf &&
              <div className="work-guidance">
                <p>{t("stoppedHelp")}</p>
                {onDraft && <button onClick={() => onDraft(current.message.id)}>{t("revise")}</button>}
              </div>}
            {active && current.stage === "ready" && current.message.author.isSelf && onDraft &&
              <div className="work-repeat">
                <button type="button" onClick={() => onDraft(current.message.id)}>{t("reuse")}</button>
                <span>{t("separate")}</span>
              </div>}
            {receipt && current.rows.some(row => row.id === receipt.source && row.detailAllowed &&
              (receipt.status === "applied" || followupMode(current, row) === "supplement")) &&
              <p className="work-progress" tabIndex={-1} ref={confirmation} role="status">{t("followup." + receipt.status)}</p>}
            {current.stage === "review" && <p className="work-guidance">{t("next")}</p>}
            {current.stage === "unassigned" && actions && <ChooseAgent actions={actions} messageId={current.message.id}/>}
            {sorted.map(row => <Assignment row={row} key={row.id} entry={current} activity={active ? activity : past?.activity ?? activity}
              actions={active && !(receipt?.source === row.id && receipt.status === "applied")
                ? actions : undefined} onAnswer={previewing ? undefined : answerFor?.(row)} onAccepted={ack => {
                remember(locateWorkFilter([current], search));
                receive(ack);
                // A finished attempt rotates to another assignment in this thread.
                if (id && ack.status === "applied") select({ messageId: current.message.id });
              }}/>)}
          </>}
        </article>
  </div>;
}
