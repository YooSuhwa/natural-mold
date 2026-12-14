import type { Response } from '@playwright/test'

const chromiumConflicts = new Set([
  'Failed to load resource: the server responded with a status of 409 (Conflict)',
  'Failed to load resource: the server responded with a status of 409 ()',
])

interface Conflict {
  url: string
  thread: string
  requiresSnapshot: boolean
  restored: boolean
}

export function observeHistoryRecovery(apiBase: string) {
  const conflicts: Conflict[] = []
  const origin = new URL(apiBase).origin
  return {
    conflicts,
    unexpectedConsoleErrors(consoleErrors: readonly { text: string; url: string }[]) {
      const recovered = conflicts
        .filter((item) => item.requiresSnapshot && item.restored)
        .map((item) => item.url)
      return consoleErrors
        .filter(({ text, url }) => {
          const index = recovered.indexOf(url)
          if (index < 0 || !chromiumConflicts.has(text)) return true
          recovered.splice(index, 1)
          return false
        })
        .map((item) => item.text)
    },
    observe(response: Response) {
      const url = new URL(response.url())
      const match =
        /^\/api\/conversations\/([^/]+)\/ag-ui\/(snapshot|turn-delta|history-page)$/.exec(
          url.pathname,
        )
      if (url.origin !== origin || !match || response.request().method() !== 'GET') return false
      if (response.status() === 409) {
        const conflict = {
          url: url.href,
          thread: match[1],
          requiresSnapshot: false,
          restored: false,
        }
        conflicts.push(conflict)
        void response
          .json()
          .then((body) => {
            conflict.requiresSnapshot = body?.error?.code === 'AG_UI_SNAPSHOT_REQUIRED'
          })
          .catch(() => {})
        return true
      }
      if (
        response.status() === 200 &&
        match[2] !== 'turn-delta' &&
        !url.searchParams.has('before') &&
        !url.searchParams.has('runId')
      ) {
        const preceding = conflicts.filter((item) => item.thread === match[1] && !item.restored)
        if (preceding.length)
          void response
            .json()
            .then((body) => {
              const snapshot = match[2] === 'history-page' ? body?.history : body
              if (
                snapshot?.threadId === match[1] &&
                snapshot.protocolVersion === '1.0' &&
                Array.isArray(snapshot.messages)
              ) {
                for (const item of preceding) item.restored = true
              }
            })
            .catch(() => {})
      }
      return false
    },
  }
}
