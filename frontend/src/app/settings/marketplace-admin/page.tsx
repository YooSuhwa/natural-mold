'use client'

import Link from 'next/link'
import { useRouter } from 'next/navigation'
import { useLocale } from 'next-intl'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { CheckCircle2Icon, ShieldIcon } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { Skeleton } from '@/components/ui/skeleton'
import { EmptyState } from '@/components/shared/empty-state'
import { PageHeader } from '@/components/shared/page-header'
import { OriginBadge } from '@/components/marketplace/badges/origin-badge'
import { PublicationBadge } from '@/components/marketplace/badges/publication-badge'
import { useSession } from '@/lib/auth/session'
import { ApiError } from '@/lib/api/client'
import {
  useAdminSetListed,
  useDisableItem,
  useKSkillSyncStatus,
  useModerationQueue,
} from '@/lib/hooks/use-marketplace'
import { formatMediumDate } from '@/lib/utils/format-relative-time'
import { SettingsShell } from '../_components/settings-shell'

export default function MarketplaceAdminPage() {
  const locale = useLocale()

  const t = useTranslations('marketplace.moderation')
  const router = useRouter()
  const { data: user, isLoading: userLoading } = useSession()
  const superUser = !!user?.is_super_user
  const { data: queue, isLoading } = useModerationQueue(superUser)
  const { data: kSkillStatus } = useKSkillSyncStatus(superUser)
  const disable = useDisableItem()
  const setListed = useAdminSetListed()

  if (userLoading) {
    return (
      <SettingsShell>
        <Skeleton className="h-8 w-48" />
      </SettingsShell>
    )
  }

  if (!superUser) {
    return (
      <SettingsShell>
        <EmptyState
          icon={<ShieldIcon className="size-6" />}
          title={t('denied.title')}
          description={t('denied.description')}
          action={<Button onClick={() => router.push('/marketplace')}>{t('back')}</Button>}
        />
      </SettingsShell>
    )
  }

  async function handleDisable(itemId: string) {
    try {
      await disable.mutateAsync(itemId)
      toast.success(t('toast.disabled'))
    } catch (err) {
      toast.error(err instanceof ApiError ? err.message : t('toast.disableFailed'))
    }
  }

  async function handleApprove(itemId: string) {
    try {
      await setListed.mutateAsync({ itemId, isListed: true })
      toast.success(t('toast.approved'))
    } catch (err) {
      toast.error(
        err instanceof ApiError && err.status === 404
          ? t('toast.unavailable')
          : err instanceof ApiError
            ? err.message
            : t('toast.approveFailed'),
      )
    }
  }

  return (
    <SettingsShell>
      <div className="flex flex-col gap-6">
        <PageHeader title={t('title')} description={t('description')} />

        <Card className="border border-border bg-card">
          <CardHeader>
            <CardTitle className="text-sm">{t('queueTitle')}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-2">
            {isLoading ? (
              <Skeleton className="h-32 w-full" />
            ) : !queue || queue.length === 0 ? (
              <EmptyState
                icon={<CheckCircle2Icon className="size-5" />}
                title={t('queueEmpty.title')}
                description={t('queueEmpty.description')}
              />
            ) : (
              <ul className="divide-y divide-border/60">
                {queue.map((item) => (
                  <li
                    key={item.id}
                    className="flex flex-col items-stretch gap-3 py-3 sm:flex-row sm:items-center sm:justify-between"
                  >
                    <div className="min-w-0 flex-1">
                      <Link
                        href={`/marketplace/${item.id}`}
                        className="break-words text-sm font-medium hover:text-primary-strong-text"
                      >
                        {item.name}
                      </Link>
                      <p className="flex flex-wrap gap-x-1 text-xs text-muted-foreground">
                        <span>{item.resource_type}</span>
                        <span aria-hidden>·</span>
                        <span className="whitespace-nowrap">
                          {formatMediumDate(item.created_at, locale)}
                        </span>
                      </p>
                      <div className="mt-1 flex flex-wrap items-center gap-1">
                        <OriginBadge summary={item.origin_summary} />
                        <PublicationBadge summary={item.publication_summary} />
                      </div>
                    </div>
                    <div className="flex flex-wrap gap-1 sm:shrink-0">
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => router.push(`/marketplace/${item.id}`)}
                      >
                        {t('actions.review')}
                      </Button>
                      <Button
                        size="sm"
                        disabled={setListed.isPending}
                        onClick={() => handleApprove(item.id)}
                      >
                        {t('actions.approve')}
                      </Button>
                      <Button
                        size="sm"
                        variant="outline"
                        disabled={disable.isPending}
                        onClick={() => handleDisable(item.id)}
                      >
                        {t('actions.disable')}
                      </Button>
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </CardContent>
        </Card>

        <Card className="border border-border bg-card">
          <CardHeader>
            <CardTitle className="text-sm">{t('syncTitle')}</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3 text-sm">
            {kSkillStatus ? (
              <>
                <p>
                  <span className="text-muted-foreground">{t('sync.count')} </span>
                  <span className="font-medium">{kSkillStatus.count}</span>
                </p>
                <p>
                  <span className="text-muted-foreground">{t('sync.lastUpdated')} </span>
                  <span className="font-medium">
                    {kSkillStatus.last_updated_at
                      ? formatMediumDate(kSkillStatus.last_updated_at, locale)
                      : '-'}
                  </span>
                </p>
              </>
            ) : (
              <p className="text-muted-foreground">{t('loading')}</p>
            )}
            <pre className="overflow-x-auto rounded-md bg-muted px-3 py-2 text-xs">
              {t('sync.command')}
            </pre>
            <p className="break-keep text-pretty text-xs text-muted-foreground">
              {t('sync.cliOnly')}
            </p>
          </CardContent>
        </Card>
      </div>
    </SettingsShell>
  )
}
