'use client'

import { useRef, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { apiFetch } from '@/lib/api/client'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { BriefingSheet } from './briefings'
import { Delegation } from './delegation'
import styles from './home.module.css'

export type Proposal = { source: string; request_id: string } & (
  | { kind: 'self' | 'monitor' }
  | { kind: 'delegate'; target_id: string; name: string }
  | { kind: 'briefing'; recurrence: 'daily' | 'weekdays'; local_time: string }
)

type Props = {
  proposal: Proposal
  main: MainContext
  execution: string
  owner: string
  orgId: string
  refresh: () => Promise<unknown>
}

export function ProposedAction({ proposal, main, execution, owner, orgId, refresh }: Props) {
  const t = useTranslations('moldyHome.proposal')
  const [state, setState] = useState<'ready' | 'busy' | 'started' | 'unknown'>('ready')
  const busy = useRef(false)
  async function start() {
    if (busy.current || proposal.kind !== 'self') return
    busy.current = true
    const scope = currentOrgScope()
    setState('busy')
    try {
      await apiFetch('/api/moldy/work', {
        method: 'POST',
        signal: AbortSignal.timeout(30000),
        body: JSON.stringify({
          operation: 'task.start',
          main,
          conversation_id: execution,
          request_id: proposal.request_id,
          typed_args: { format: 'text', instruction_ref: proposal.source },
        }),
      })
      if (isOrgScopeCurrent(scope)) setState('started')
    } catch {
      if (isOrgScopeCurrent(scope)) setState('unknown')
    } finally {
      if (isOrgScopeCurrent(scope)) await refresh()
      busy.current = false
    }
  }
  return (
    <div
      className={
        styles.actionPanel +
        ' flex min-w-0 flex-wrap items-center gap-2 rounded-lg border p-3 text-sm'
      }
    >
      {proposal.kind === 'monitor' && <p role="status">{t('monitor')}</p>}
      {proposal.kind === 'self' && (
        <>
          <p className="min-w-0 flex-1 basis-52" role="status">
            {t(state === 'started' ? 'started' : state === 'unknown' ? 'unknown' : 'self')}
          </p>
          {state !== 'started' && (
            <Button disabled={state === 'busy'} onClick={() => void start()}>
              {t('start')}
            </Button>
          )}
        </>
      )}
      {proposal.kind === 'delegate' && (
        <>
          <p className="min-w-0 flex-1 basis-52 break-words">
            {t('delegate', { name: proposal.name })}
          </p>
          <Delegation
            main={main}
            execution={execution}
            source={proposal.source}
            target={proposal.target_id}
            refresh={refresh}
            proposalKey={proposal.request_id}
          />
        </>
      )}
      {proposal.kind === 'briefing' && (
        <>
          <p className="min-w-0 flex-1 basis-52">
            {t(proposal.recurrence, { time: proposal.local_time })}
          </p>
          <BriefingSheet
            main={main}
            execution={execution}
            owner={owner}
            orgId={orgId}
            suggestion={proposal}
            refresh={refresh}
          />
        </>
      )}
    </div>
  )
}
