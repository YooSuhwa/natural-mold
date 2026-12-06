import { useLayoutEffect, useRef, useState } from "react";
import type { OfficeRoomReader, OfficeRoomState } from "./room-reader";
import { findRoomObject, type OfficeRoomObject } from "./room-collaboration";

function remembered(scope: string): OfficeRoomObject | null {
  const value = history.state?.officeRoomObject;
  if (
    value?.scope !== scope ||
    !["board", "handoff", "published", "approval"].includes(value.kind) ||
    typeof value.id !== "string"
  )
    return null;
  return { kind: value.kind, id: value.id };
}

function rowSelector(selection: OfficeRoomObject) {
  return `[data-office-collaboration-kind="${selection.kind}"][data-office-collaboration-id="${CSS.escape(selection.id)}"]`;
}

export function useRoomObject(
  reader: OfficeRoomReader,
  state: OfficeRoomState,
  scope: string,
  suspended: boolean,
  departed: boolean,
) {
  const [selection, select] = useState(() => remembered(scope));
  const approvalCount = useRef<number>(
    selection?.kind === "approval" &&
      Number.isSafeInteger(history.state?.officeRoomObject?.count)
      ? history.state.officeRoomObject.count
      : 0,
  );
  const requestedPage = useRef(-1);
  const [result, setResult] = useState<"idle" | "opening" | "failed">("idle");
  const request = useRef<AbortController | null>(null);
  const opener = useRef<HTMLElement | null>(null);
  const projection = !suspended && !departed ? state.collaboration : undefined;
  const row = selection && projection && findRoomObject(projection, selection);
  const selected = row ? selection : null;
  const ready = !!projection && state.status === "ready";
  const approvals = projection?.approvals;
  const checkingApproval =
    selection?.kind === "approval" &&
    !!approvals &&
    !row &&
    (!approvals.complete ||
      approvals.items.length <
        Math.min(approvalCount.current, approvals.total));

  function cancelOpen() {
    request.current?.abort();
    request.current = null;
    setResult("idle");
  }

  function clear() {
    cancelOpen();
    opener.current = null;
    requestedPage.current = -1;
    select(null);
  }

  useLayoutEffect(() => {
    if (!row) opener.current = null;
    if (!ready || !row?.canOpen) cancelOpen();
    if (!selection || departed) return;
    if (
      suspended ||
      state.status === "denied" ||
      state.status === "error" ||
      (!row && state.status === "retrying" && !state.replacingRoster) ||
      (ready && !row && !checkingApproval)
    ) {
      clear();
    }
  }, [
    reader,
    suspended,
    departed,
    ready,
    !!row,
    row?.canOpen,
    selection,
    state.status,
    state.replacingRoster,
    checkingApproval,
  ]);

  useLayoutEffect(() => {
    if (!ready || !checkingApproval || !approvals?.complete) return;
    // A history entry can point to an approval the user had paged into view.
    // Read only as far as the list previously shown in this scope.
    const offset = approvals.items.length;
    if (requestedPage.current === offset) return;
    requestedPage.current = offset;
    void reader.loadMoreApprovals();
  }, [reader, ready, checkingApproval, approvals]);

  useLayoutEffect(() => {
    if (
      departed ||
      checkingApproval ||
      (selection && !suspended && !projection && state.status === "loading")
    )
      return;
    history.replaceState(
      {
        ...history.state,
        officeRoomObject:
          ready && selected
            ? {
                scope,
                ...selected,
                ...(selected.kind === "approval"
                  ? { count: approvalCount.current }
                  : {}),
              }
            : null,
      },
      "",
    );
  }, [
    scope,
    ready,
    selected,
    departed,
    suspended,
    !!projection,
    selection,
    state.status,
    checkingApproval,
  ]);

  useLayoutEffect(() => {
    const abort = () => request.current?.abort();
    window.addEventListener("pagehide", abort, true);
    return () => {
      abort();
      window.removeEventListener("pagehide", abort, true);
    };
  }, [reader]);

  function choose(next: OfficeRoomObject, button?: HTMLElement) {
    if (!ready || !projection || !findRoomObject(projection, next)) return;
    cancelOpen();
    approvalCount.current =
      next.kind === "approval" ? projection.approvals.items.length : 0;
    requestedPage.current = -1;
    opener.current =
      button ?? document.querySelector<HTMLElement>(rowSelector(next));
    select({ kind: next.kind, id: next.id });
  }

  function close() {
    const previous = opener.current;
    clear();
    if (selected)
      requestAnimationFrame(() => {
        const fallback = document.querySelector<HTMLElement>(
          rowSelector(selected),
        );
        (previous?.isConnected ? previous : fallback)?.focus();
      });
  }

  async function open(
    next: OfficeRoomObject,
    material?: { resultId: string; version: number },
  ) {
    if (
      !ready ||
      !row?.canOpen ||
      selected?.kind !== next.kind ||
      selected.id !== next.id
    )
      return;
    request.current?.abort();
    const active = new AbortController();
    request.current = active;
    setResult("opening");
    try {
      const target = await reader.openCollaborationTarget(
        next,
        active.signal,
        material,
      );
      if (active.signal.aborted || request.current !== active) return;
      const now = reader.getSnapshot();
      if (
        !target ||
        now.status !== "ready" ||
        !now.collaboration ||
        !findRoomObject(now.collaboration, next)?.canOpen
      ) {
        setResult("failed");
        return;
      }
      const href =
        target.kind === "room"
          ? target.href
          : `/projects/${reader.roomId}?${new URLSearchParams({ panel: "file:" + target.fileVersionId })}`;
      window.location.assign(href);
    } catch {
      if (!active.signal.aborted) setResult("failed");
    } finally {
      if (request.current === active) request.current = null;
    }
  }

  return {
    projection,
    ready,
    selected,
    choose,
    close,
    clear,
    open,
    opening: result === "opening",
    openError: result === "failed",
  };
}
