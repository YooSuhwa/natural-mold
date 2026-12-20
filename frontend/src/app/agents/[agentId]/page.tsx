'use client'

import { use, useEffect, useState } from 'react'
import { useRouter } from 'next/navigation'
import { Loader2Icon } from 'lucide-react'
import { useTranslations } from 'next-intl'
import { conversationsApi } from '@/lib/api/conversations'

export default function AgentPage({ params }: { params: Promise<{ agentId: string }> }) {
  const { agentId } = use(params)
  const router = useRouter()
  const t = useTranslations('agent.detail')
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const entryPath = `/agents/${agentId}`
    let cancelled = false
    const isCurrentEntry = () => !cancelled && window.location.pathname === entryPath

    async function redirect() {
      try {
        const page = await conversationsApi.page(agentId, { limit: 1 })
        if (!isCurrentEntry()) return
        if (page.items.length > 0) {
          const latest = page.items[0]
          router.replace(`${entryPath}/conversations/${latest.id}`)
        } else {
          router.replace(`${entryPath}/conversations/new`)
        }
      } catch {
        if (isCurrentEntry()) {
          setError(t('loadFailed'))
        }
      }
    }
    redirect()
    return () => {
      cancelled = true
    }
  }, [agentId, router, t])

  if (error) {
    return (
      <div className="flex flex-1 items-center justify-center">
        <p className="text-sm text-destructive">{error}</p>
      </div>
    )
  }

  return (
    <div className="flex flex-1 items-center justify-center">
      <Loader2Icon className="size-6 animate-spin text-muted-foreground" />
    </div>
  )
}
