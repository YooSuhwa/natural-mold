'use client'

import { Fragment, type ReactNode } from 'react'
import { useTranslations } from 'next-intl'

import { PageHeader } from '@/components/shared/page-header'
import { EmptyState } from '@/components/shared/empty-state'
import { Skeleton } from '@/components/ui/skeleton'
import { useActiveOrganization } from '@/lib/hooks/use-organizations'
import type { OrganizationSummary } from '@/lib/types/organization'

interface OrgPageFrameProps {
  title: string
  heading?: 'h1' | 'h2'
  description: string
  children: (organization: OrganizationSummary) => ReactNode
}

export function OrgPageFrame({ title, description, children, heading }: OrgPageFrameProps) {
  const t = useTranslations('orgAdmin.common')
  const { activeOrganization, isLoading } = useActiveOrganization()

  return (
    <div className="space-y-4">
      <PageHeader heading={heading} title={title} description={description} />
      {isLoading ? (
        <Skeleton className="h-32 w-full" />
      ) : activeOrganization ? (
        <Fragment key={activeOrganization.id}>{children(activeOrganization)}</Fragment>
      ) : (
        <EmptyState title={t('noOrganization')} description={t('noOrganizationDescription')} />
      )}
    </div>
  )
}
