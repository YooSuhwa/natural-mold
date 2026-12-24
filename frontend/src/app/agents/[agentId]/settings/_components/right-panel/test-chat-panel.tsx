'use client'

import { useTranslations } from 'next-intl'
import { MoldyChat } from '@/components/chat/moldy-chat'
import type { SettingsTestChatOptions } from '@/components/chat/presets/settings-test-chat'
import { useToolApproval } from '@/lib/hooks/use-tool-approval'

export function TestChatPanel({ savedVersion, ...props }: SettingsTestChatOptions) {
  const t = useTranslations('agent.settings')
  const approval = useToolApproval(props.agentId)
  if (approval.isPending) {
    return (
      <p role="status" className="p-4 text-sm text-muted-foreground">
        {t('testStarting')}
      </p>
    )
  }
  const version = `${savedVersion ?? ''}:${approval.data?.revision ?? ''}`
  return <MoldyChat key={version} preset="settingsTest" {...props} savedVersion={version} />
}
