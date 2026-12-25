'use client'

import Link from 'next/link'
import { useTranslations } from 'next-intl'

import { ApiErrorState } from '@/components/shared/api-error-state'
import { buttonVariants } from '@/components/ui/button'
import { isSkillHeldError } from '@/lib/api/client'
import { useIntakeOptions } from '@/lib/hooks/use-skill-intakes'
import { cn } from '@/lib/utils'

export function SkillContentUnavailable({
  skillId,
  error,
  onRetry,
}: {
  readonly skillId: string
  readonly error: unknown
  readonly onRetry: () => void
}) {
  const t = useTranslations('skill.studio')
  const { data: inspection } = useIntakeOptions()
  if (!isSkillHeldError(error)) return <ApiErrorState error={error} onRetry={onRetry} />
  return (
    <div className="mx-auto max-w-md space-y-3 py-10 text-center">
      <div role="status" className="space-y-3">
        <h2 className="text-heading">{t('contentClosedTitle')}</h2>
        <p className="text-sm break-keep text-muted-foreground">
          {t(inspection?.mode === 'enforce' ? 'contentHeldHint' : 'contentClosedHint')}
        </p>
      </div>
      <Link
        href={`/skills/${skillId}/versions`}
        className={cn(buttonVariants({ variant: 'outline' }))}
      >
        {t('openVersions')}
      </Link>
    </div>
  )
}
