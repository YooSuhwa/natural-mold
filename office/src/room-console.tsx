import { useEffect, useId, useRef, useState } from "react";
import { useLocale, useTranslations } from "use-intl";
import { submitRoomCommand } from "@moldy/room-client/room-client";
import { ROOM_POST_LIMITS } from "@moldy/room-client/room-command-limits";
import type { RoomRosterEntry } from "@moldy/room-client/room-types";
import type { OfficeRoomState } from "./room-reader";
import { OfficeIcon } from "./office-icon";
import "./room-console.css";

export type ConsoleTarget = { kind: "auto" } | { kind: "agent"; id: string };
type Props = {
  roomId: string;
  activity?: OfficeRoomState["activity"];
  authors: readonly RoomRosterEntry[];
  target: ConsoleTarget | null;
  onTargetUsed(): void;
  onRequestFailed(): void;
  canPost: boolean;
  canRequest: boolean;
  connected: boolean;
  hidden: boolean;
  loadOlder(signal: AbortSignal): Promise<string | undefined>;
};

export function RoomConsole({ roomId, activity, authors, target, onTargetUsed, onRequestFailed, canPost, canRequest, connected, hidden, loadOlder }: Props) {
  const t = useTranslations("realRoom");
  const locale = useLocale();
  const input = useRef<HTMLTextAreaElement>(null);
  const historyId = useId();
  const mentionId = useId();
  const controller = useRef<AbortController | null>(null);
  const prior = useRef<{ content: string; key: string } | null>(null);
  const historyRequest = useRef<AbortController | null>(null);
  const [text, setText] = useState("");
  const [mode, setMode] = useState<"room" | "auto">("room");
  const [mentions, setMentions] = useState<RoomRosterEntry[]>([]);
  const [caret, setCaret] = useState(0);
  const [dismissed, dismiss] = useState(false);
  const [choice, setChoice] = useState(0);
  const [reading, setReading] = useState<string | null>(null);
  const [feedback, setFeedback] = useState<"sending" | "sent" | "error" | null>(null);
  const [historyError, setHistoryError] = useState(false);

  useEffect(() => () => {
    controller.current?.abort();
    historyRequest.current?.abort();
  }, []);
  useEffect(() => {
    if (!target || !connected) return;
    onTargetUsed();
    if (!canRequest) return;
    if (target.kind === "auto") {
      setMode("auto");
      setMentions([]);
    } else {
      const person = authors.find(({ kind, id, canRequest }) => kind === "agent" && id === target.id && canRequest);
      if (!person) return;
      setMode("room");
      setMentions([person]);
    }
    dismiss(true);
    input.current?.focus();
  }, [target, connected, canRequest, authors, onTargetUsed]);

  const currentAuthors = authors.filter((person) => person.kind === "agent" ? canRequest && person.canRequest : person.canMention);
  const eligible = (person: RoomRosterEntry) => currentAuthors.some((row) => row.id === person.id && row.kind === person.kind);
  const messageHistory = (activity?.messages ?? []).filter((msg) => msg.body && (msg.state === "posted" || msg.state === "edited"));
  const currentIndex = reading ? messageHistory.findIndex(({ id }) => id === reading) : -1;
  const currentMessage = messageHistory[currentIndex];
  const match = dismissed || !canPost ? null : text.slice(0, caret).match(/(?:^|\s)@([^\s@]*)$/u);
  const matched = match ? currentAuthors.filter((person) =>
    !mentions.some((row) => row.id === person.id && row.kind === person.kind) &&
    person.displayName.toLocaleLowerCase().includes(match[1].toLocaleLowerCase())
  ).slice(0, 8) : [];
  const highlighted = Math.min(choice, Math.max(0, matched.length - 1));
  const normalized = text.trim();
  const sendable = connected && canPost && feedback !== "sending" && normalized &&
    Array.from(normalized).length <= ROOM_POST_LIMITS.text && mentions.every(eligible) &&
    (mode !== "auto" || canRequest);

  function addMention(person: RoomRosterEntry) {
    if (match) {
      setText(text.slice(0, caret - match[1].length - 1) + text.slice(caret));
      setCaret(caret - match[1].length - 1);
    }
    setMentions([...mentions, person]);
    setMode("room");
    dismiss(true);
    input.current?.focus();
  }

  async function previous() {
    const row = messageHistory[currentIndex === -1 ? messageHistory.length - 1 : currentIndex - 1];
    if (row) { setReading(row.id); return; }
    if (!activity?.nextCursor || historyRequest.current) return;
    const session = new AbortController();
    historyRequest.current = session;
    setHistoryError(false);
    try {
      const older = await loadOlder(session.signal);
      if (older && !session.signal.aborted) setReading(older);
    }
    catch { if (!session.signal.aborted) setHistoryError(true); }
    finally { if (historyRequest.current === session) historyRequest.current = null; }
  }

  async function submit() {
    if (!sendable || controller.current) return;
    const command = {
      operation: "room_post" as const,
      text: normalized,
      ...(mode === "auto" ? { requestAgent: true as const } : {}),
      recipientIds: mentions.map(({ id, kind }) => ({ id, kind })),
    };
    const content = JSON.stringify(command);
    if (prior.current?.content !== content) prior.current = { content, key: crypto.randomUUID() };
    const session = new AbortController();
    controller.current = session;
    setFeedback("sending");
    try {
      await submitRoomCommand(roomId, command, prior.current.key, session.signal);
      if (!session.signal.aborted) {
        prior.current = null;
        setText("");
        setMode("room");
        setMentions([]);
        setReading(null);
        setFeedback("sent");
      }
    } catch {
      if (!session.signal.aborted) {
        setFeedback("error");
        if (mode === "auto" || mentions.some((person) => person.kind === "agent"))
          onRequestFailed();
      }
    } finally {
      if (controller.current === session) controller.current = null;
    }
  }

  return (
    <section className="office-room-console" aria-label={t("roomChat")} hidden={hidden}>
      {connected && currentMessage && (
        <div className="office-chat-history" id={historyId} data-office-chat-history data-self={currentMessage.author.isSelf}>
          <header>
            <OfficeIcon name="history" /><strong>{currentMessage.author.displayName ?? t("newsAnonymous")}</strong>
            <time dateTime={currentMessage.createdAt}>{new Date(currentMessage.createdAt).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" })}</time>
            <span aria-label={t("historyPosition")}>{messageHistory.length - currentIndex}/{messageHistory.length}</span>
          </header>
          <p>{currentMessage.body}</p>
        </div>
      )}
      <form onSubmit={(event) => { event.preventDefault(); void submit(); }}>
        <div className="office-chat-toolbar">
          {canRequest && connected ? (
            <div className="office-chat-routing" role="group" aria-label={t("chatRouting")}>
              <button type="button" aria-pressed={mode === "room"} onClick={() => setMode("room")}><OfficeIcon name="globe" />{t("chatPublic")}</button>
              <button type="button" aria-pressed={mode === "auto"} disabled={mentions.length > 0} onClick={() => setMode("auto")}><OfficeIcon name="route" />{t("chatAuto")}</button>
            </div>
          ) : <span>{t("chatPublic")}</span>}
          <div className="office-chat-history-controls">
            <button type="button" aria-label={t("historyOlder")} aria-controls={currentMessage ? historyId : undefined}
              disabled={!connected || (!messageHistory.length && !activity?.nextCursor) || (currentIndex === 0 && !activity?.nextCursor)}
              title={t("historyOlder")} onClick={() => void previous()}><OfficeIcon name="up" /></button>
            {currentMessage && <button type="button" aria-label={t("historyNewer")} onClick={() =>
              setReading(messageHistory[currentIndex + 1]?.id ?? null)}><OfficeIcon name="down" /></button>}
          </div>
        </div>
        {connected && mentions.length > 0 && (
          <div className="office-chat-mentions">{mentions.map((person) => (
            <button key={person.kind + person.id} type="button" aria-label={t("removeMention", { name: person.displayName })}
              aria-invalid={!eligible(person)} onClick={() => setMentions(mentions.filter((row) => row !== person))}>@{person.displayName} ×</button>
          ))}</div>
        )}
        <div className="office-chat-input">
          <span className="office-chat-input-mark"><OfficeIcon name="chat" /></span>
          <textarea ref={input} rows={1} value={text} disabled={!connected || !canPost || feedback === "sending"}
            aria-label={t("chatInput")} aria-controls={matched.length ? mentionId : undefined}
            placeholder={t("chatPlaceholder")}
            onChange={(event) => {
              setText(event.target.value); setCaret(event.target.selectionStart);
              dismiss(false); setChoice(0); setFeedback(null);
            }}
            onSelect={(event) => setCaret(event.currentTarget.selectionStart)}
            onKeyDown={(event) => {
              if (event.nativeEvent.isComposing) return;
              if (matched.length && ["ArrowUp", "ArrowDown", "Enter", "Escape"].includes(event.key)) {
                event.preventDefault();
                if (event.key === "Enter") addMention(matched[highlighted]);
                else if (event.key === "Escape") dismiss(true);
                else setChoice((highlighted + (event.key === "ArrowUp" ? -1 : 1) + matched.length) % matched.length);
              } else if (event.key === "ArrowUp" && !text) { event.preventDefault(); void previous(); }
              else if (event.key === "Enter" && !event.shiftKey) { event.preventDefault(); void submit(); }
            }} />
          <button type="submit" disabled={!sendable}><OfficeIcon name="send" />{t("chatSend")}</button>
        </div>
        {!!matched.length && connected && <ul id={mentionId} className="office-chat-picker" aria-label={t("mentionOptions")}>
          {matched.map((person, i) => <li key={person.kind + person.id}><button type="button"
            data-highlighted={i === highlighted || undefined} onClick={() => addMention(person)}>@{person.displayName}</button></li>)}
        </ul>}
        {connected && (feedback || historyError) && <p role="status" className="office-chat-status">
          {historyError ? t("historyError") : t(feedback === "error" ? "chatError" : feedback === "sending" ? "chatSending" : "chatSent")}
        </p>}
      </form>
    </section>
  );
}

export function RoomNews({ activity, collapsed, toggle, hidden }: {
  activity?: OfficeRoomState["activity"]; collapsed: boolean; toggle(): void; hidden: boolean;
}) {
  const t = useTranslations("realRoom");
  const p = useTranslations("realRoomPeople");
  const locale = useLocale();
  const id = useId();
  const [raw, setRaw] = useState(false);
  const messages = activity?.messages.filter((msg) => msg.body && (msg.state === "posted" || msg.state === "edited")).slice(-20) ?? [];
  const messageTimes = new Map(activity?.messages.map((row) => [row.id, row.createdAt]));
  const events = [
    ...messages.map((msg) => ({
      at: msg.createdAt, key: msg.id, type: msg.state === "edited" ? "message.edited" : "message.posted",
      status: null, name: msg.author.displayName, text: msg.body, isSelf: msg.author.isSelf,
      original: { id: msg.id, version: msg.version, body: msg.body, replyToId: msg.replyToId, workRequest: msg.workRequest },
    })),
    ...(activity?.assignments ?? []).filter((row) => row.status !== "queued").slice(-20)
      .map((row) => ({
        at: messageTimes.get(row.messageId) ?? "", key: row.id, type: "assignment." + row.status,
        status: row.status, name: row.assignee.displayName, text: null, isSelf: false,
        original: { id: row.id, messageId: row.messageId, status: row.status, attemptNo: row.attemptNo, version: row.version },
      })),
  ].sort((a, b) => b.at.localeCompare(a.at)).slice(0, 20);
  return (
    <aside className="office-room-news" data-office-news aria-label={t("news")} hidden={hidden}>
      <header>
        <button type="button" className="office-news-title" aria-expanded={!collapsed} aria-controls={id} onClick={toggle}>
          <OfficeIcon name="news" />{t("news")} <OfficeIcon name={collapsed ? "down" : "up"} />
        </button>
        {!collapsed && <div role="group" aria-label={t("newsMode")}>
          <button type="button" aria-pressed={!raw} onClick={() => setRaw(false)}>{t("newsEasy")}</button>
          <button type="button" aria-pressed={raw} onClick={() => setRaw(true)}>{t("newsRaw")}</button>
        </div>}
      </header>
      <div id={id} className="office-news-content" hidden={collapsed}>
        {!events.length && <p>{t("newsEmpty")}</p>}
        <ol className={raw ? "office-news-raw" : "office-news-easy"}>{events.map((entry) => <li key={entry.key} data-event={entry.status ?? "message"} data-self={entry.isSelf}>
          {raw ? <details>
            <summary><OfficeIcon name="code" /><code>{entry.type}</code>{entry.at && <time dateTime={entry.at}>
              {new Date(entry.at).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit", second: "2-digit" })}
            </time>}<OfficeIcon name="down" /></summary>
            <pre>{JSON.stringify(entry.original, null, 2)}</pre>
          </details> : <>
            <div className="office-news-byline"><OfficeIcon name={entry.status ? "route" : "chat"} />
              <strong>{entry.name ?? t("newsAnonymous")}</strong>
              {entry.at && <time dateTime={entry.at}>{new Date(entry.at).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" })}</time>}
            </div>
            <p>{entry.status ? p("workStatus." + entry.status) : entry.text}</p>
          </>}
        </li>)}</ol>
      </div>
    </aside>
  );
}
