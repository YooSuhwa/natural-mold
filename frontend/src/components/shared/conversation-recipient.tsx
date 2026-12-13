'use client'

import { useTranslations } from 'next-intl'
import { z } from 'zod'
import { useVerifiedConversationTitle } from '@/lib/hooks/use-verified-conversation-title'

function CurrentTitle({ id, recipient }: { id: string; recipient: boolean }) {
  const t = useTranslations('chat.inboxMessage')
  const title = useVerifiedConversationTitle(id)
  if (!title) return null
  return (
    <span className="min-w-0 break-words">
      {t(recipient ? 'destination' : 'origin', { title })}
    </span>
  )
}

export function VerifiedConversationTitle({
  id,
  recipient = false,
}: {
  id: unknown
  recipient?: boolean
}) {
  const parsed = z.uuid().safeParse(id)
  return parsed.success ? <CurrentTitle id={parsed.data} recipient={recipient} /> : null
}

export function ConversationRecipient({ id }: { id: unknown }) {
  return <VerifiedConversationTitle id={id} recipient />
}
