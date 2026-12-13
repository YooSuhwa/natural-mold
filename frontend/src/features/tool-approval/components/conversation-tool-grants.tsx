'use client'

import { useParams } from 'next/navigation'
import { ShieldCheckIcon, XIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { permissionToolName } from '@/lib/display/tool-labels'
import { toast } from 'sonner'

import { useChatConversationId } from '@/components/chat/conversation-context'
import { ApiError } from '@/lib/api/client'
import {
  useToolApproval,
  useToolGrantMutations,
  useToolGrants,
} from '@/lib/hooks/use-tool-approval'

function useAgentId(): string | undefined {
  const params = useParams<{ agentId?: string }>()
  return typeof params?.agentId === 'string' ? params.agentId : undefined
}

export function ConversationGrantButton({ tool }: { tool: string | undefined }) {
  const agentId = useAgentId()
  const conversationId = useChatConversationId() ?? undefined
  if (!agentId || !conversationId || !tool) return null
  return <GrantButton agentId={agentId} conversationId={conversationId} tool={tool} />
}

function GrantButton({
  agentId,
  conversationId,
  tool,
}: {
  agentId: string
  conversationId: string
  tool: string
}) {
  const t = useTranslations('toolApproval.grant')
  const view = useToolApproval(agentId)
  const catalog = useTranslations('tool.catalog')
  const grants = useToolGrants(conversationId)
  const { grant } = useToolGrantMutations(conversationId)
  const named = view.data?.tools.filter((item) => item.name === tool) ?? []
  const row = named.length === 1 ? named[0] : undefined
  if (!row?.grantable) return null
  if (grants.data?.some((item) => item.tool_name === row.key || item.tool_name === tool)) {
    return null
  }
  return (
    <button
      type="button"
      className="text-xs text-primary-strong-text underline disabled:opacity-50"
      disabled={grant.isPending}
      onClick={() =>
        grant.mutate(row.key, {
          onSuccess: () => toast.success(t('done', { tool: permissionToolName(tool, catalog) })),
          onError: (error) => toast.error(error instanceof ApiError ? error.message : t('failed')),
        })
      }
    >
      {t('button')}
    </button>
  )
}

export function ConversationToolGrantChips() {
  const conversationId = useChatConversationId()
  const agentId = useAgentId()
  return conversationId ? <GrantChips conversationId={conversationId} agentId={agentId} /> : null
}

function GrantChips({ conversationId, agentId }: { conversationId: string; agentId?: string }) {
  const t = useTranslations('toolApproval.grant')
  const view = useToolApproval(agentId)
  const catalog = useTranslations('tool.catalog')
  const label = (key: string) => {
    const row = view.data?.tools.find((item) => item.key === key)
    const name = permissionToolName(row?.name ?? key, catalog)
    return row?.source ? `${name} (${row.source})` : name
  }
  const grants = useToolGrants(conversationId)
  const { revoke } = useToolGrantMutations(conversationId)
  const items = grants.data ?? []
  if (items.length === 0) return null
  return (
    <div
      className="flex flex-wrap items-center gap-2 border-b px-4 py-1.5 text-xs"
      role="region"
      aria-label={t('chipsLabel')}
    >
      <ShieldCheckIcon className="size-3.5 text-muted-foreground" aria-hidden />
      <span className="text-muted-foreground">{t('chipsLabel')}</span>
      {items.map((item) => (
        <span
          key={item.id}
          className="moldy-status-surface moldy-status-info flex items-center gap-1 rounded-full px-2 py-0.5"
        >
          <span className="wrap-anywhere">{label(item.tool_name)}</span>
          <button
            type="button"
            className="inline-flex size-6 items-center justify-center rounded-full hover:bg-accent"
            aria-label={t('revoke', { tool: label(item.tool_name) })}
            disabled={revoke.isPending}
            onClick={() => revoke.mutate(item.tool_name)}
          >
            <XIcon className="size-3" aria-hidden />
          </button>
        </span>
      ))}
    </div>
  )
}
