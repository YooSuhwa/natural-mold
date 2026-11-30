import type { ReactNode } from 'react'
import { ScopedIntlProvider } from '@/i18n/scoped-messages'

// `credentials`/`shared`: the S23 connection dialog creates a credential in place (G-04).
const AGENT_MESSAGE_NAMESPACES = [
  'agent',
  'chat',
  'approvals',
  'model',
  'skill',
  'usage',
  'credentials',
  'shared',
  // The agent guardrail card shares rule, action and stage names with company settings.
  'guardrails',
  // The emergency stop button of the agent settings (plan 17.4).
  'emergencyStop',
  // Workflow chat tools: the chat card, its approval and the settings panel (workflow-tool-plan).
  'workflows',
  // Tool approval: the settings panel, the approval card's grant and the chips (approval-modes-plan).
  'toolApproval',
  // The agent settings say why a toggle is locked while its organization feature is off.
  'featureSettings',
] as const

export default function AgentsLayout({ children }: { children: ReactNode }) {
  return <ScopedIntlProvider namespaces={AGENT_MESSAGE_NAMESPACES}>{children}</ScopedIntlProvider>
}
