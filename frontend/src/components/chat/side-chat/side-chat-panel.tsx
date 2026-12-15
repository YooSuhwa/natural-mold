'use client'

import { useSyncExternalStore } from 'react'
import { Provider as JotaiProvider } from 'jotai'
import { MessageSquarePlusIcon, LoaderCircleIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { MoldyChat } from '@/components/chat/moldy-chat'
import { PreviewPageHost } from '@/lib/hooks/use-preview-page'
import { ChatRightRail } from '@/components/chat/right-rail/chat-right-rail'
import { DialogShell } from '@/components/shared/dialog-shell'
import { IconButton } from '@/components/shared/icon-button'
import { Button } from '@/components/ui/button'
import type { Agent } from '@/lib/types'
import type { User } from '@/lib/types/user'
import { useSideChat } from './side-chat-context'
import { SideChatToolbar } from './side-chat-toolbar'
import styles from './side-chat.module.css'

const subscribe = (notify: () => void) => {
  const media = window.matchMedia('(min-width: 1280px)')
  media.addEventListener('change', notify)
  return () => media.removeEventListener('change', notify)
}
const desktopSnapshot = () => window.matchMedia('(min-width: 1280px)').matches
const serverSnapshot = () => false

export function SideChatPanel({
  agent,
  agentId,
  user,
}: {
  readonly agentId: string
  readonly agent?: Agent
  readonly user?: User | null
}) {
  const workspace = useSideChat()
  const t = useTranslations('chat.sideChat')
  const desktop = useSyncExternalStore(subscribe, desktopSnapshot, serverSnapshot)
  if (!workspace) return null
  const content = workspace.sideId ? (
    <JotaiProvider key={workspace.sideId}>
      <SideChatRun conversationId={workspace.sideId} agentId={agentId} agent={agent} user={user} />
    </JotaiProvider>
  ) : (
    <div className="flex h-full flex-col items-center justify-center gap-3 p-6 text-center">
      {workspace.loading ? (
        <LoaderCircleIcon className="size-5 animate-spin motion-reduce:animate-none" />
      ) : null}
      <p className="text-sm text-muted-foreground">
        {t(workspace.error ? 'loadFailed' : 'loading')}
      </p>
      {workspace.error ? <Button onClick={workspace.show}>{t('retry')}</Button> : null}
      <Button variant="ghost" onClick={workspace.close}>
        {t('close')}
      </Button>
    </div>
  )
  if (desktop)
    return (
      <aside
        aria-label={t('title')}
        hidden={!workspace.open}
        className={`moldy-panel min-h-0 overflow-hidden bg-background ${styles.panel}`}
      >
        {workspace.sideId || workspace.open ? content : null}
      </aside>
    )
  return (
    <DialogShell
      open={workspace.open}
      onOpenChange={(open) => {
        if (!open) workspace.close()
      }}
      size="xl"
      height="fixed"
    >
      <DialogShell.Header title={t('title')} srOnly />
      <div className="min-h-0 flex-1">{content}</div>
    </DialogShell>
  )
}

function SideChatRun({
  conversationId,
  agent,
  agentId,
  user,
}: {
  readonly conversationId: string
  readonly agentId: string
  readonly agent?: Agent
  readonly user?: User | null
}) {
  const t = useTranslations('chat.sideChat')
  return (
    <MoldyChat
      preset="quote"
      conversationId={conversationId}
      agentId={agentId}
      agent={agent}
      user={user}
      threadHeader={<SideChatToolbar agentId={agentId} />}
      emptyContent={
        <div className="flex h-full min-h-56 flex-col items-center justify-center gap-3 px-6 py-12 text-center">
          <MessageSquarePlusIcon className="size-7 text-muted-foreground" />
          <h2 className="text-base font-medium">{t('title')}</h2>
          <p className="max-w-72 break-keep text-sm leading-relaxed text-muted-foreground">
            {t('emptyDescription')}
          </p>
          <p className="max-w-72 break-keep text-xs leading-relaxed text-muted-foreground">
            {t('storageNotice')}
          </p>
        </div>
      }
    />
  )
}

export function SideChatToggle() {
  const workspace = useSideChat()
  const t = useTranslations('chat.sideChat')
  if (!workspace?.mainId) return null
  return (
    <IconButton
      variant={workspace.open ? 'secondary' : 'ghost'}
      size="icon-sm"
      label={t('title')}
      aria-expanded={workspace.open}
      onClick={() => (workspace.open ? workspace.close() : workspace.show())}
    >
      <MessageSquarePlusIcon className="size-4" />
    </IconButton>
  )
}

export function ConversationDetailRail({
  conversationId,
}: {
  readonly conversationId: string | null
}) {
  const workspace = useSideChat()
  return (
    <PreviewPageHost key={conversationId}>
      {!workspace?.open && (
        <ChatRightRail conversationId={conversationId} className="moldy-panel overflow-hidden" />
      )}
    </PreviewPageHost>
  )
}
