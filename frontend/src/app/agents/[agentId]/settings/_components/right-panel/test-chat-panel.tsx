'use client'

import { MoldyChat } from '@/components/chat/moldy-chat'
import type { SettingsTestChatOptions } from '@/components/chat/presets/settings-test-chat'

export function TestChatPanel(props: SettingsTestChatOptions) {
  return <MoldyChat preset="settingsTest" {...props} />
}
