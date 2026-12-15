import { useEffect, useId, useLayoutEffect, useState, type ReactNode } from "react";
import { employeeWorkInView, type WorkEntry } from "./work-inbox";
import { useLocale, useTranslations } from "use-intl";
import type { ActiveAssignment } from "@moldy/room-client/room-active";
import {
  readOfficeAgentHistory,
  readOfficeWorkRecord,
  type OfficeHistoryItem,
  type OfficeWorkRecord,
} from "@moldy/room-client/office-work-record";

type Work = { id: string; attempt: number; label?: string };

export default function EmployeeRecord({
  roomId, employeeId, active, entries, verified, tab, visible, initialAssignment, onWork, children,
}: {
  roomId: string;
  employeeId: string;
  entries: readonly WorkEntry[];
  children?: ReactNode;
  onWork: (assignmentId: string) => void;
  initialAssignment?: { key: string; attempt: number };
  active: readonly ActiveAssignment[];
  verified: boolean;
  tab: "now" | "log";
  visible: boolean;
}) {
  const t = useTranslations("realRoomPeople");
  const picker = useId();
  const [selection, select] = useState<Pick<Work, "id" | "attempt"> | undefined>(() =>
    initialAssignment && { id: initialAssignment.key, attempt: initialAssignment.attempt },
  );
  const [page, setPage] = useState(0);
  const [history, setHistory] = useState<{ items: OfficeHistoryItem[]; more: boolean; page: number }>();
  const [historyError, setHistoryError] = useState(false);
  // Keep the opaque choice across a roster refresh, never the old response.
  // Re-read through the previously opened page before offering a different job.
  useLayoutEffect(() => {
    if (!verified || !visible) {
      setHistory(undefined);
      setHistoryError(false);
    }
  }, [verified, visible]);
  const nextPage = (history?.page ?? -1) + 1;
  useEffect(() => {
    if (tab !== "log" || !verified || !visible || historyError || nextPage > page || history?.more === false) return;
    const controller = new AbortController();
    // Active reads and the room stream also share the per-user admission limit.
    async function load() {
      const groups = [];
      for (const current of [true, false]) {
        controller.signal.throwIfAborted();
        groups.push(await readOfficeAgentHistory(roomId, employeeId, current, nextPage * 10, controller.signal));
      }
      return groups;
    }
    load().then((groups) => {
      if (controller.signal.aborted) return;
      const items = groups.flatMap((group) => group.items);
      setHistory((previous) => ({
        items: [...new Map([...(previous?.items ?? []), ...items].map((item) => [item.assignment.id, item])).values()],
        more: groups.some((group) => group.has_more),
        page: nextPage,
      }));
    }).catch(() => {
      if (!controller.signal.aborted) { setHistory(undefined); setHistoryError(true); }
    });
    return () => controller.abort();
  }, [tab, verified, visible, roomId, employeeId, page, nextPage, history?.more, historyError]);
  const works: Work[] = tab === "now"
    ? active.filter((row) => row.detail_allowed).map((row) => ({ id: row.assignment_id, attempt: row.attempt_no, label: row.message_label }))
    : (history?.items ?? []).map((row) => ({ id: row.assignment.id, attempt: row.assignment.attemptNo, label: row.message_label }));
  // The clicked report can predate the first history page. Fetch only its
  // authorized attempt, even while the independent history list is loading.
  if (tab === "log" && initialAssignment && !works.some(row => row.id === initialAssignment.key))
    works.unshift({ id: initialAssignment.key, attempt: initialAssignment.attempt });
  // The live roster drops finished jobs. Keep the same button and attempt
  // under the pointer while the authorized timeline takes over.
  const viewed = tab === "now" && selection && verified && visible &&
    !active.some(row => row.assignment_id === selection.id)
    ? employeeWorkInView(entries, employeeId, selection) : undefined;
  if (viewed) works.unshift({ ...viewed, label: viewed.label ?? undefined });
  const selected = works.find(row => row.id === selection?.id && row.attempt === selection.attempt)
    ?? (tab === "log" && selection ? undefined : works[0]);
  const id = selected?.id;
  const attempt = selected?.attempt;
  useLayoutEffect(() => {
    if (tab === "log") {
      if (!selection && visible && verified && id && attempt !== undefined) select({ id, attempt });
      return;
    }
    if (!visible) select(undefined);
    else if (verified && id && attempt !== undefined &&
      (selection?.id !== id || selection.attempt !== attempt)) select({ id, attempt });
  }, [tab, verified, visible, id, attempt, selection]);
  // A snapshot reset can land between pointerdown and pointerup. Keep just
  // the opaque key and a disabled element until this exact job is authorized.
  const target = selected ?? selection;
  const openable = verified && visible && selected;
  const openCurrent = tab === "now" && target && (
    <button key={target.id + "/" + target.attempt} type="button"
      className={openable ? "office-record-work" : undefined}
      hidden={!openable} disabled={!openable}
      onClick={() => openable && onWork(openable.id)}>{openable && t("openWork")}</button>
  );
  if (!verified) return <section className="office-employee-record">{openCurrent}</section>;
  const reading = !historyError && nextPage <= page && history?.more !== false;
  const missing = tab === "log" && !selected && !reading && !!selection;
  return (
    <section className="office-employee-record">
      {openCurrent}
      {viewed && <p role="status"><strong>{t("workStatus." + viewed.status)}</strong> {viewed.label}</p>}
      {children}
      {!viewed && <h3>{t(tab === "now" ? "plan" : "timeline")}</h3>}
      {tab === "log" && (historyError || missing) && <p role="status">{t("historyUnavailable")}</p>}
      {tab === "log" && !selected && reading && <p role="status">{t("loading")}</p>}
      {tab === "log" && !!history && !selected && !missing && !reading && <p>{t("noLog")}</p>}
      {tab === "now" && !selected && <p>{t("noPlan")}</p>}
      {(selected || missing) && works.length > 0 && (works.length > 1 || tab === "log") &&
        <label htmlFor={picker}>{t("chooseAssignment")}
          <select id={picker} value={selected?.id ?? ""} onChange={(event) => {
            const next = works.find(item => item.id === event.target.value);
            if (next) select({ id: next.id, attempt: next.attempt });
          }}>
            {missing && <option value="" disabled>{t("chooseAssignment")}</option>}
            {works.map((row) => <option key={row.id} value={row.id}>
              {[t("attempt", { number: row.attempt }), row.label].filter(Boolean).join(" · ")}
            </option>)}
          </select>
        </label>}
      {selected && (
        <>
          {tab === "log" && <button className="office-record-work" type="button"
            onClick={() => onWork(selected.id)}>{t("openWork")}</button>}
          {!viewed && <AssignmentRecord key={selected.id + "/" + selected.attempt} roomId={roomId}
            work={selected} tab={tab} visible={visible} />}
        </>
      )}
      {tab === "log" && history?.more && <button type="button" disabled={reading} onClick={() => setPage(page + 1)}>{t("more")}</button>}
    </section>
  );
}

function AssignmentRecord({ roomId, work, tab, visible }: {
  roomId: string; work: Work; tab: "now" | "log"; visible: boolean;
}) {
  const t = useTranslations("realRoomPeople");
  const locale = useLocale();
  const [record, setRecord] = useState<OfficeWorkRecord>();
  const [error, setError] = useState(false);
  const [runId, selectRun] = useState<string>();
  const [id, attempt] = [work.id, work.attempt];
  useEffect(() => {
    if (!visible) return;
    const session = new AbortController();
    let reading = false;
    async function read() {
      if (reading || document.hidden) return;
      reading = true;
      try {
        const result = await readOfficeWorkRecord(roomId, id, attempt, session.signal);
        if (session.signal.aborted) return;
        setRecord(result);
        setError(false);
      } catch {
        if (!session.signal.aborted) { setRecord(undefined); setError(true); }
      } finally { reading = false; }
    }
    void read();
    const timer = window.setInterval(read, 5000);
    window.addEventListener("focus", read);
    return () => {
      session.abort();
      window.clearInterval(timer);
      window.removeEventListener("focus", read);
    };
  }, [roomId, id, attempt, visible]);
  if (error) return <p role="status">{t("historyUnavailable")}</p>;
  if (!record) return <p role="status">{t("loading")}</p>;
  const run = record.runs.find((row) => row.id === runId) ?? record.runs[0];
  const stamp = new Intl.DateTimeFormat(locale, { dateStyle: "short", timeStyle: "short" });
  const status = (state: string) => t.has("workStatus." + state) ? t("workStatus." + state) : state;
  if (tab === "now")
    return run?.plan.length
      ? <ol className="office-plan-list">{run.plan.map((row, index) => (
          <li key={index} data-status={row.status}>
            <span aria-hidden="true">{row.status === "completed" ? "☑" : "☐"}</span>
            <span className="appearance-visually-hidden">{t("planStatus." + row.status)}</span>{row.content}
          </li>
        ))}</ol>
      : <p>{t("noPlan")}</p>;
  return <>
    {record.moments.length ? <ol className="office-record-list">{record.moments.map((moment, index) =>
      <li key={index}><time dateTime={moment.at}>{stamp.format(new Date(moment.at))}</time> {status(moment.state)}</li>)}</ol> : <p>{t("noLog")}</p>}
    {record.runs.length > 1 && <label>{t("chooseRun")}
      <select value={run?.id} onChange={(event) => selectRun(event.target.value)}>
        {record.runs.map((row) => <option key={row.id} value={row.id}>{stamp.format(new Date(row.started_at))} · {status(row.status)}</option>)}
      </select></label>}
    {run?.tools.length ? <details key={run.id}>
      <summary>{t("trace")}</summary>
      <ol className="office-record-list">{run.tools.map((item, index) => <li key={index}>
        <strong>{t.has("tools." + item.name) ? t("tools." + item.name) : item.name}</strong> {status(item.status)}
        <time dateTime={item.at}>{stamp.format(new Date(item.at))}</time>
      </li>)}</ol>
    </details> : <p>{t("noTrace")}</p>}
  </>;
}
