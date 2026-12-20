'use client'

import { useMemo } from 'react'
import { useTranslations } from 'next-intl'
import type { ChatCommandCopy } from '@/lib/chat/commands/chat-command-types'

export function useCommandCopy() {
  const tCommands = useTranslations('chat.commands')
  return useMemo<ChatCommandCopy>(
    () => ({
      search: { label: tCommands('search.label'), description: tCommands('search.description') },
      export: { label: tCommands('export.label'), description: tCommands('export.description') },
      files: { label: tCommands('files.label'), description: tCommands('files.description') },
      attach: { label: tCommands('attach.label'), description: tCommands('attach.description') },
      new: { label: tCommands('new.label'), description: tCommands('new.description') },
      retry: { label: tCommands('retry.label'), description: tCommands('retry.description') },
      compact: { label: tCommands('compact.label'), description: tCommands('compact.description') },
      stop: { label: tCommands('stop.label'), description: tCommands('stop.description') },
      help: { label: tCommands('help.label'), description: tCommands('help.description') },
    }),
    [tCommands],
  )
}
