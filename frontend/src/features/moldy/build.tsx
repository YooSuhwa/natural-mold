'use client'

import { MainChangesLocked, type MenuPanel } from './home-panels'
import { useContext, useCallback, useRef, useState } from 'react'
import Link from 'next/link'
import { Directory } from './search'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import { useSession } from '@/lib/auth/session'
import { useTranslations } from 'next-intl'
import { MoldyChat } from '@/components/chat/moldy-chat'
import { Button, buttonVariants } from '@/components/ui/button'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from '@/components/ui/sheet'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { apiFetch } from '@/lib/api/client'
import { currentOrgScope, isOrgScopeCurrent } from '@/lib/org-scope/org-scope-signal'
import { conversationGateFailureFromError } from '@/lib/chat-runs/conversation-gate-error'

export type Build = {
  work_id: string
  session_id: string
  agent_id: string | null
  status: 'building' | 'streaming' | 'preview' | 'confirming' | 'completed' | 'failed'
}

type Props = {
  panel?: MenuPanel
  execution: string
  main: MainContext
  source: string | null
  builder: Build | null
  refresh: () => Promise<unknown>
}

type CreatedProps = Pick<Props, 'execution' | 'main'> & {
  created: { workId: string; agentId: string }
}

function CreatedDirectory({ execution, main, created }: CreatedProps) {
  const { data: user } = useSession()
  const org = useActiveOrganization().activeOrganization?.id
  if (!user || !org) return null
  return (
    <Directory
      key={org + user.id + created.workId}
      orgId={org}
      owner={user.id}
      main={main}
      conversation={execution}
      created={created}
    />
  )
}

function CreatedSkills(props: CreatedProps) {
  const t = useTranslations('moldyHome.resourceLink')
  const [open, setOpen] = useState(false)
  return (
    <>
      <Button variant="outline" aria-expanded={open} onClick={() => setOpen((v) => !v)}>
        {t('createdSkills')}
      </Button>
      {open && (
        <div className="min-h-0 overflow-y-auto">
          <CreatedDirectory {...props} />
        </div>
      )}
    </>
  )
}

export function BuildSheet({ panel, execution, main, source, builder, refresh }: Props) {
  const locked = useContext(MainChangesLocked)
  const t = useTranslations('moldyHome')
  const [open, setOpen] = useState(false)
  const [active, setActive] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const request = useRef<{ id: string; source: string } | null>(null)
  const onCompleted = useCallback(() => {
    void refresh()
  }, [refresh])
  const failure = useTranslations('chat.page.recovery')
  async function start() {
    if (!source || pending) return
    if (request.current?.source !== source) request.current = { id: crypto.randomUUID(), source }
    const scope = currentOrgScope()
    setPending(true)
    setError(null)
    try {
      const result = await apiFetch<Build>('/api/moldy/builds', {
        method: 'POST',
        body: JSON.stringify({
          request_id: request.current.id,
          operation: 'agent.draft',
          conversation_id: execution,
          main,
          typed_args: { instruction_ref: source },
        }),
      })
      if (isOrgScopeCurrent(scope)) setActive(result.session_id)
    } catch (cause) {
      if (!isOrgScopeCurrent(scope)) return
      const notice = conversationGateFailureFromError(cause)
      setError(notice ? failure(notice.notice) : t('buildChanged'))
    } finally {
      if (isOrgScopeCurrent(scope)) {
        await refresh()
        setPending(false)
      }
    }
  }
  return (
    <Sheet
      handle={panel?.handle}
      open={open}
      onOpenChange={(next) => {
        setOpen(next)
        if (!next) {
          setActive(null)
          setError(null)
        } else {
          setPending(true)
          void refresh().finally(() => setPending(false))
        }
      }}
    >
      {!panel && <SheetTrigger render={<Button variant="outline" />}>{t('build')}</SheetTrigger>}
      <SheetContent
        finalFocus={panel?.focus}
        data-moldy-pilot="home"
        className="flex w-full flex-col sm:max-w-2xl"
      >
        <SheetHeader>
          <SheetTitle>{t('build')}</SheetTitle>
          <SheetDescription>{t('buildHelp')}</SheetDescription>
        </SheetHeader>
        <div className="flex min-h-0 flex-1 flex-col gap-3 px-4 pb-4">
          {error && <p role="alert">{error}</p>}
          {locked && <p role="status">{t('nav.locked')}</p>}
          {builder?.agent_id && (
            <Link
              data-slot="button"
              href={`/agents/${builder.agent_id}`}
              className={buttonVariants({ variant: 'outline' })}
            >
              {t('buildResult')}
            </Link>
          )}
          {!locked && builder?.agent_id && builder.status === 'completed' && (
            <CreatedSkills
              key={JSON.stringify([execution, main, builder.work_id, builder.agent_id])}
              execution={execution}
              main={main}
              created={{ workId: builder.work_id, agentId: builder.agent_id }}
            />
          )}
          {source && (
            <Button disabled={locked || pending} onClick={() => void start()}>
              {t('buildStart')}
            </Button>
          )}
          {builder &&
            !builder.agent_id &&
            (!locked && open && active === builder.session_id ? (
              <MoldyChat
                key={builder.session_id}
                preset="agentBuilder"
                sessionId={builder.session_id}
                onCompleted={onCompleted}
              />
            ) : (
              <Button disabled={locked || pending} onClick={() => setActive(builder.session_id)}>
                {t('buildResume')}
              </Button>
            ))}
        </div>
      </SheetContent>
    </Sheet>
  )
}
