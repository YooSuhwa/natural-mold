'use client'

import type { ReactNode } from 'react'
import { useTranslations } from 'next-intl'

import type { SkillDetailTabSlots } from '@/components/skill/skill-detail-tab-shell'

import { renderSkillStudioTabShell } from './skill-studio-tab-shell'

function ReadOnlyNotice() {
  const t = useTranslations('common')
  return (
    <p role="note" className="mb-3 text-xs text-muted-foreground">
      {t('readOnly')}
    </p>
  )
}

export function renderSkillReadOnlyTabShell(slots: SkillDetailTabSlots): ReactNode {
  return renderSkillStudioTabShell({
    ...slots,
    body: (
      <>
        <ReadOnlyNotice />
        <fieldset disabled className="contents" data-testid="skill-read-only">
          {slots.body}
        </fieldset>
      </>
    ),
    footer: null,
    overlay: null,
  })
}
