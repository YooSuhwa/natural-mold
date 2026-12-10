'use client'

import { createContext, useContext } from 'react'
import type { ToolCallMessagePartProps } from '@assistant-ui/react'
import { useTranslations } from 'next-intl'
import { z } from 'zod'
import { Button } from '@/components/ui/button'

const proposalArgs = z.object({
  proposal_id: z.string().uuid(),
  base_revision: z.number().int().positive(),
  plan: z.array(z.string()),
})

export const WorkflowEditorReviewContext = createContext<{
  review: (proposalId: string, baseRevision: number) => void
  isLoading: boolean
} | null>(null)

export function WorkflowEditorProposal({ args }: ToolCallMessagePartProps<unknown, unknown>) {
  const editor = useContext(WorkflowEditorReviewContext)
  const t = useTranslations('workflows.ai')
  const parsed = proposalArgs.safeParse(args)
  if (!editor || !parsed.success) return null
  const proposal = parsed.data
  return (
    <div role="region" aria-label={t('planTitle')} className="moldy-chat-card p-3">
      <h3 className="text-sm font-semibold">{t('planTitle')}</h3>
      {proposal.plan.length > 0 && (
        <ol className="mt-2 list-decimal pl-5 text-sm">
          {proposal.plan.map((step, index) => (
            <li key={index}>{step}</li>
          ))}
        </ol>
      )}
      <Button
        size="sm"
        className="mt-3"
        disabled={editor.isLoading}
        onClick={() => editor.review(proposal.proposal_id, proposal.base_revision)}
      >
        {t('review')}
      </Button>
    </div>
  )
}
