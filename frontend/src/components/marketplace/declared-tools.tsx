'use client'

import { useTranslations } from 'next-intl'

import { describeDeclaration } from '@/lib/display/tool-labels'
import type { ExecutionProfile } from '@/lib/types/marketplace'

export function DeclaredTools({
  label,
  tools,
}: {
  readonly label: string
  readonly tools: NonNullable<ExecutionProfile['tool_dependencies']>
}) {
  const t = useTranslations('marketplace.installWizard')
  const catalog = useTranslations('tool.catalog')
  return (
    <ul aria-label={label} className="space-y-1.5">
      {[...new Set(tools)].map((tool) => {
        const { name, reason } = describeDeclaration(tool, catalog)
        const { key, required } = typeof tool === 'string' ? { key: tool, required: true } : tool
        return (
          <li key={key} className="wrap-anywhere">
            <span className="font-medium text-foreground">{name}</span>
            {required === false ? ` ${t('optional')}` : null}
            {reason ? <span className="block text-xs">{reason}</span> : null}
          </li>
        )
      })}
    </ul>
  )
}
