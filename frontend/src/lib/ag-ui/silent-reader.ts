import { conversationRunsApi } from '@/lib/api/conversation-runs'
import type { createAgUiChatSession } from './chat-history'
import type { MoldyAgUiAgent } from './moldy-agent'

const QUIET_MS = 12_000
const DRAIN_MS = 1_500
const SETTLED = new Set(['completed', 'interrupted', 'failed', 'canceled', 'stale'])

export function watchSilentReader(
  agent: MoldyAgUiAgent,
  session: ReturnType<typeof createAgUiChatSession>,
  conversationId: string,
) {
  let timer: ReturnType<typeof setTimeout> | undefined
  let probe: AbortController | undefined
  let revision = 0

  function stop() {
    revision++
    clearTimeout(timer)
    timer = undefined
    probe?.abort()
    probe = undefined
  }

  function progress() {
    stop()
    timer = setTimeout(check, QUIET_MS)
  }

  function available() {
    const state = session.getSnapshot()
    return (
      agent.isRunning &&
      !agent.documentDetached &&
      !state.readPaused &&
      !state.readDenied &&
      document.visibilityState === 'visible'
    )
  }

  async function check() {
    if (!agent.isRunning || agent.documentDetached) return
    if (!available()) return progress()
    const { activeRunId, physicalRunId } = session.getSnapshot()
    if (!activeRunId || !physicalRunId) return progress()
    const observed = revision
    const controller = new AbortController()
    probe = controller
    const timeout = setTimeout(() => controller.abort(), QUIET_MS)
    const run = await conversationRunsApi
      .get(conversationId, physicalRunId, controller.signal)
      .catch(() => null)
      .finally(() => clearTimeout(timeout))
    if (observed !== revision) return
    if (controller.signal.aborted) return progress()
    if (
      run?.id === physicalRunId &&
      run.conversation_id === conversationId &&
      SETTLED.has(run.status)
    ) {
      timer = setTimeout(() => {
        const current = session.getSnapshot()
        if (observed !== revision) return
        if (
          !available() ||
          current.activeRunId !== activeRunId ||
          current.physicalRunId !== physicalRunId
        )
          return progress()
        void agent.detachActiveRun()
        agent.abortRun()
      }, DRAIN_MS)
      return
    }
    progress()
  }

  const events = agent.subscribe({
    onRunInitialized: progress,
    onEvent: progress,
    onRunFinalized: stop,
  })
  if (agent.isRunning) progress()
  return () => {
    stop()
    events.unsubscribe()
  }
}
