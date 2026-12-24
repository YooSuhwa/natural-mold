'use client'

import { useEffect, useLayoutEffect, useRef, useSyncExternalStore } from 'react'
import type { AssistantRuntime } from '@assistant-ui/react'
import { replaceEqualDeep } from '@tanstack/react-query'
import { ApiError } from '@/lib/api/errors'
import {
  isMoldyBranchSwitchedEvent,
  MOLDY_BRANCH_SWITCHED_EVENT,
} from '@/lib/chat/branch-switch-events'
import { reportClientWarning } from '@/lib/logging/client-logger'
import { SupersededHistoryRead, type createAgUiChatSession } from './chat-history'
import type { MoldyAgUiAgent } from './moldy-agent'
import { watchSilentReader } from './silent-reader'

interface HistoryOptions {
  readonly runtime: AssistantRuntime
  readonly session: ReturnType<typeof createAgUiChatSession>
  readonly conversationId: string
  readonly agent: MoldyAgUiAgent
  readonly waitForInputReceipt?: boolean
  readonly readOnly?: boolean
  readonly refreshRevision?: number
  readonly serverActiveRunId?: string | null
  readonly onSettled?: () => void
}

export function useDurableAgUiHistory({
  runtime,
  session,
  conversationId,
  agent,
  waitForInputReceipt = true,
  readOnly = false,
  serverActiveRunId,
  refreshRevision,
  onSettled,
}: HistoryOptions): boolean {
  const thread = runtime.thread
  const isRunning = useSyncExternalStore(
    thread.subscribe,
    () => thread.getState().isRunning,
    () => false,
  )
  const hasActiveRun = useSyncExternalStore(
    session.subscribe,
    () => session.getSnapshot().activeRunId !== null,
    () => false,
  )
  const settled = useRef(onSettled)
  const currentReadOnly = useRef(readOnly)
  const readOnlyChanged = useRef<(() => void) | null>(null)
  const refresh = useRef<(() => void) | null>(null)
  const previousRevision = useRef(refreshRevision)
  const previousServerRun = useRef(serverActiveRunId)
  useEffect(() => {
    settled.current = onSettled
  }, [onSettled])
  useLayoutEffect(() => {
    currentReadOnly.current = readOnly
    readOnlyChanged.current?.()
  }, [readOnly])

  useEffect(() => {
    let mounted = true
    let scheduled = false
    let needsRead = false
    let completedTurn: string | undefined
    let wasRunning = false
    let attaching = false
    let displayedRunId: string | null = null
    let refreshRejected = false
    let historyCleared = false
    let lastReset = session.getSnapshot().reconcileSequence
    let lastTerminal = session.getSnapshot().terminalSequence
    let notifiedTerminal = lastTerminal
    let read: symbol | null = null
    let readScope = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    let retryDelay = 200
    let interruptTimer: ReturnType<typeof setTimeout> | undefined

    function schedule() {
      if (scheduled || !mounted) return
      scheduled = true
      queueMicrotask(() => {
        scheduled = false
        if (mounted) reconcile()
      })
    }

    function retry() {
      needsRead = true
      clearTimeout(timer)
      timer = setTimeout(() => {
        timer = undefined
        schedule()
      }, retryDelay)
      retryDelay = Math.min(5000, retryDelay * 2)
    }

    function requestFreshHistory() {
      clearTimeout(timer)
      timer = undefined
      retryDelay = 200
      needsRead = true
      completedTurn = undefined
      schedule()
    }

    async function refreshIfIdle() {
      if (read) return
      const expanding = session.pendingExpansion()
      if (expanding && !(await expanding)) return
      if (mounted && !agent.documentDetached && !read) requestFreshHistory()
    }

    async function importCurrentBranch(backgroundRefresh = false) {
      const previous = session.getSnapshot().snapshot
      const request = Symbol()
      const signal = readScope.signal
      read = request
      needsRead = false
      const turnRunId = completedTurn
      completedTurn = undefined
      try {
        const repo = await session.refreshRepository({ signal, turnRunId, keepWindow: true })
        if (
          read !== request ||
          signal.aborted ||
          !mounted ||
          thread.getState().isRunning ||
          agent.isRunning
        )
          return
        const state = session.getSnapshot()
        if (
          state.activeRunId &&
          state.activeRunId === state.terminalRunId &&
          lastTerminal > notifiedTerminal
        ) {
          retry()
          return
        }
        refreshRejected = false
        retryDelay = 200
        if (
          !backgroundRefresh ||
          !previous ||
          replaceEqualDeep(previous, state.snapshot) !== previous
        ) {
          if (previous && previous.outputPolicyVersion !== state.snapshot?.outputPolicyVersion)
            thread.unstable_notifySessionReset()
          thread.import(repo)
        }
        const disconnectedRunSettled = displayedRunId && state.activeRunId !== displayedRunId
        if (lastTerminal > notifiedTerminal || disconnectedRunSettled) {
          displayedRunId = null
          notifiedTerminal = lastTerminal
          settled.current?.()
        }
      } catch (error) {
        if (
          read !== request ||
          signal.aborted ||
          !mounted ||
          error instanceof SupersededHistoryRead
        )
          return
        if (session.getSnapshot().readPaused) {
          retry()
          return
        }
        if (
          error instanceof ApiError &&
          error.status >= 400 &&
          error.status < 500 &&
          error.status !== 429
        ) {
          refreshRejected = true
          reportClientWarning('AgUiHistory', 'Unable to read the selected conversation.')
          return
        }
        if (!backgroundRefresh) retry()
      } finally {
        if (read === request) {
          read = null
          schedule()
        }
      }
    }

    async function attach(publicRunId: string) {
      attaching = true
      displayedRunId = publicRunId
      const sequence = session.getSnapshot().terminalSequence
      const parentId = thread.getState().messages.at(-1)?.id ?? null
      try {
        await thread.resumeRun({
          parentId,
          runConfig: { custom: { moldy: { attachRunId: publicRunId } } },
        })
      } catch {}
      if (!mounted) return
      attaching = false
      const state = session.getSnapshot()
      if (!state.readDenied && !state.readPaused && state.attachBlockedRunId !== publicRunId) {
        if (sequence === state.terminalSequence) retry()
        else {
          needsRead = true
          retryDelay = 200
        }
      }
      schedule()
    }

    function interruptRefreshDelay() {
      const state = session.getSnapshot()
      const native = thread.getState()
      if (
        currentReadOnly.current ||
        document.visibilityState !== 'visible' ||
        state.readDenied ||
        state.readPaused ||
        state.activeRunId ||
        native.isLoading ||
        native.isRunning ||
        agent.isRunning
      )
        return null
      if (state.interrupts.some((slot) => slot.reason === 'moldy.workflow_wait')) return 5_000
      if (
        state.snapshot?.interruptRunId &&
        state.interrupts.some((slot) => slot.metadata?.moldy?.legacyInterruptAccess === true)
      )
        return 15_000
      return null
    }

    function watchInterrupts() {
      const delay = interruptRefreshDelay()
      if (delay === null) {
        clearTimeout(interruptTimer)
        interruptTimer = undefined
      } else if (interruptTimer === undefined) {
        interruptTimer = setTimeout(() => {
          interruptTimer = undefined
          if (mounted && !read && !needsRead && !attaching && interruptRefreshDelay() !== null) {
            void importCurrentBranch(true)
          } else schedule()
        }, delay)
      }
    }

    function reconcile() {
      if (agent.documentDetached) return
      watchInterrupts()
      const state = session.getSnapshot()
      const native = thread.getState()
      if ((state.readDenied || state.readPaused) && !historyCleared) {
        if (agent.isRunning) agent.abortRun()
        if (native.isRunning) return
        historyCleared = true
        wasRunning = false
        displayedRunId = null
        completedTurn = undefined
        thread.unstable_notifySessionReset()
        thread.import({ headId: null, messages: [] })
      }
      if (state.readDenied) {
        needsRead = false
        clearTimeout(timer)
        timer = undefined
        return
      }
      if (!state.readPaused) historyCleared = false
      if (state.reconcileSequence !== lastReset) {
        lastReset = state.reconcileSequence
        completedTurn = undefined
        needsRead = true
      }
      if (state.terminalSequence !== lastTerminal) {
        lastTerminal = state.terminalSequence
        completedTurn = !needsRead ? (state.followupRunId ?? undefined) : undefined
        needsRead = true
      }
      if (native.isRunning || agent.isRunning) {
        wasRunning = true
        displayedRunId = state.activeRunId ?? displayedRunId
        return
      }
      if (wasRunning) {
        wasRunning = false
        needsRead = true
      }
      if (native.isLoading || attaching || read || timer !== undefined) return
      if (state.readPaused && document.visibilityState === 'hidden') return
      if (state.readPaused && !needsRead) {
        retry()
        return
      }
      if (needsRead) {
        void importCurrentBranch()
        return
      }
      if (
        !currentReadOnly.current &&
        !state.readDenied &&
        !refreshRejected &&
        state.activeRunId !== state.attachBlockedRunId &&
        state.activeRunId &&
        state.activeRunId === state.snapshot?.activeRunId
      ) {
        void attach(state.activeRunId)
      }
    }

    function threadChanged() {
      if (thread.getState().isRunning) {
        wasRunning = true
        if (read) {
          session.invalidateHistoryRead()
          read = null
          needsRead = true
        }
        completedTurn = undefined
      }
      schedule()
    }
    function branchChanged(event: Event) {
      if (!isMoldyBranchSwitchedEvent(event) || event.detail.conversationId !== conversationId)
        return
      session.invalidateApproval()
      session.invalidateHistoryRead()
      read = null
      if (agent.isRunning) agent.abortRun()
      if (!thread.getState().isLoading) requestFreshHistory()
    }
    function visible() {
      if (document.visibilityState === 'visible') void refreshIfIdle()
      else schedule()
    }
    function pageHidden() {
      agent.detachDocument()
      session.cancelHistoryReads()
      readScope.abort()
      read = null
      clearTimeout(timer)
      clearTimeout(interruptTimer)
      timer = undefined
      interruptTimer = undefined
    }
    function pageShown(event: PageTransitionEvent) {
      if (!event.persisted) return
      agent.restoreDocument()
      if (readScope.signal.aborted) readScope = new AbortController()
      requestFreshHistory()
    }
    refresh.current = () => {
      session.invalidateHistoryRead()
      if (!thread.getState().isLoading) requestFreshHistory()
    }
    readOnlyChanged.current = () => {
      if (currentReadOnly.current && agent.isRunning) {
        agent.abortRun()
        needsRead = true
      }
      schedule()
    }
    readOnlyChanged.current()
    const offSession = session.subscribe(schedule)
    const offLocalInput = agent.bindLocalInput({
      policyVersion: () =>
        session.getSnapshot().snapshot?.outputPolicyVersion ??
        (waitForInputReceipt ? null : undefined),
      replace(id, text, outputPolicyVersion, attachmentIds) {
        const repository = thread.export()
        const index = repository.messages.findIndex((item) => item.message.id === id)
        const item = repository.messages[index]
        if (!item || item.message.role !== 'user') return
        const { message } = item
        if (message.metadata.custom.moldyOutputPolicyVersion !== undefined) return
        const messages = [...repository.messages]
        messages[index] = {
          ...item,
          message: {
            ...message,
            content: [{ type: 'text', text }],
            attachments:
              outputPolicyVersion === null
                ? message.attachments.filter((attachment) => attachmentIds?.includes(attachment.id))
                : [],
            metadata: {
              custom:
                outputPolicyVersion === undefined
                  ? {}
                  : { moldyOutputPolicyVersion: outputPolicyVersion },
            },
          },
        }
        thread.import({ ...repository, messages })
      },
    })
    const offThread = thread.subscribe(threadChanged)
    const stopWatching = watchSilentReader(agent, session, conversationId)
    const agentEvents = agent.subscribe({ onRunFinalized: schedule })
    window.addEventListener(MOLDY_BRANCH_SWITCHED_EVENT, branchChanged)
    window.addEventListener('pagehide', pageHidden)
    window.addEventListener('pageshow', pageShown)
    window.addEventListener('online', refreshIfIdle)
    window.addEventListener('focus', visible)
    document.addEventListener('visibilitychange', visible)
    schedule()
    return () => {
      mounted = false
      readOnlyChanged.current = null
      refresh.current = null
      readScope.abort()
      clearTimeout(timer)
      clearTimeout(interruptTimer)
      offSession()
      offLocalInput()
      offThread()
      stopWatching()
      agentEvents.unsubscribe()
      window.removeEventListener(MOLDY_BRANCH_SWITCHED_EVENT, branchChanged)
      window.removeEventListener('pagehide', pageHidden)
      window.removeEventListener('pageshow', pageShown)
      window.removeEventListener('online', refreshIfIdle)
      window.removeEventListener('focus', visible)
      document.removeEventListener('visibilitychange', visible)
    }
  }, [session, thread, agent, conversationId, waitForInputReceipt])

  useEffect(() => {
    if (
      serverActiveRunId === previousServerRun.current &&
      previousRevision.current === refreshRevision
    )
      return
    const current = session.getSnapshot()
    const snapshot = current.snapshot
    const alreadyLoaded =
      previousRevision.current === refreshRevision &&
      !!serverActiveRunId &&
      !current.activeRunId &&
      !current.readPaused &&
      !current.readDenied &&
      snapshot?.runStatus === 'completed' &&
      (snapshot.latestPhysicalRunId === serverActiveRunId ||
        snapshot.messageLinks.some((link) => link.physicalRunId === serverActiveRunId))
    previousRevision.current = refreshRevision
    previousServerRun.current = serverActiveRunId
    if (!alreadyLoaded) refresh.current?.()
  }, [serverActiveRunId, refreshRevision, session])
  return isRunning || (!readOnly && hasActiveRun)
}
