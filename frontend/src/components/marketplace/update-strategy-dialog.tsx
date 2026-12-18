'use client'

import { useRouter } from 'next/navigation'
import { useIntakeAction, useIntakeOptions } from '@/lib/hooks/use-skill-intakes'
import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { DialogShell } from '@/components/shared/dialog-shell'
import { ApiError } from '@/lib/api/client'
import { PlanReview } from './install-wizard'
import { useMarketplaceVersion, useUpdateInstallation } from '@/lib/hooks/use-marketplace'
import type { InstallationReview, MarketplaceItem, UpdateStrategy } from '@/lib/types/marketplace'
import { cn } from '@/lib/utils'

interface UpdateStrategyDialogProps {
  item: MarketplaceItem | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

interface StrategyOption {
  value: UpdateStrategy
  labelKey: string
  descriptionKey: string
  destructiveWhenDirty?: boolean
}

const STRATEGIES: StrategyOption[] = [
  {
    value: 'overwrite',
    labelKey: 'strategies.overwrite.label',
    descriptionKey: 'strategies.overwrite.description',
    destructiveWhenDirty: true,
  },
  {
    value: 'install_new_copy',
    labelKey: 'strategies.install_new_copy.label',
    descriptionKey: 'strategies.install_new_copy.description',
  },
  {
    value: 'keep_current',
    labelKey: 'strategies.keep_current.label',
    descriptionKey: 'strategies.keep_current.description',
  },
]

export function UpdateStrategyDialog({ item, open, onOpenChange }: UpdateStrategyDialogProps) {
  if (!open || !item) return null
  return (
    <UpdateStrategyDialogInner
      key={item?.installation.installation_id ?? 'closed'}
      item={item}
      open={open}
      onOpenChange={onOpenChange}
    />
  )
}

function UpdateStrategyDialogInner({ item, open, onOpenChange }: UpdateStrategyDialogProps) {
  const t = useTranslations('marketplace.updateStrategy')
  const dirty = !!item?.installation.dirty
  const [strategy, setStrategy] = useState<UpdateStrategy>(dirty ? 'install_new_copy' : 'overwrite')
  const [errorMessage, setErrorMessage] = useState<string | null>(null)
  const installationId = item?.installation.installation_id ?? ''
  const [reviewing, setReviewing] = useState(false)
  const version = useMarketplaceVersion(item?.latest_version?.id)
  const update = useUpdateInstallation(installationId)
  const options = useIntakeOptions()
  const inspect = item?.resource_type === 'skill' && options.enforced
  const intake = useIntakeAction()
  const ti = useTranslations('skill.intake')
  const router = useRouter()

  if (!item) return null

  if (reviewing && version.data)
    return (
      <PlanReview
        key={version.data.id}
        version={version.data.id}
        detail={version.data}
        installationId={installationId}
        item={item}
        open={open}
        onOpenChange={onOpenChange}
        onApprove={(proof) => void handleConfirm(proof)}
        busy={intake.isPending || update.isPending}
        problem={errorMessage}
      />
    )
  async function handleConfirm(review?: InstallationReview) {
    if (!item || !installationId) return
    if (strategy === 'keep_current') {
      onOpenChange(false)
      return
    }
    setErrorMessage(null)
    if (
      !review &&
      (version.data?.payload?.manifest_version === 2 || version.data?.payload?.dependency_graph)
    ) {
      setReviewing(true)
      return
    }
    try {
      if (inspect) {
        await intake.mutateAsync({
          path: '/marketplace',
          key: review?.client_request_id,
          body: {
            item_id: item.id,
            review,
            installation_id: installationId,
            version_id: item.latest_version?.id,
            install_mode: strategy === 'overwrite' ? 'overwrite_existing' : 'new_copy',
          },
        })
        onOpenChange(false)
        toast.success(ti('received'))
        router.push('/skills')
        return
      }
      await update.mutateAsync({ strategy, ...review })
      toast.success(
        strategy === 'overwrite'
          ? t('toast.updated', { name: item.name })
          : t('toast.installedNewCopy', { name: item.name }),
      )
      onOpenChange(false)
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorMessage(
          err.code === 'marketplace_dirty_installation'
            ? t('errors.dirty')
            : err.code === 'marketplace_item_disabled'
              ? t('errors.disabled')
              : err.message || t('errors.failed'),
        )
      } else {
        setErrorMessage(t('errors.network'))
      }
    }
  }

  return (
    <DialogShell open={open} onOpenChange={onOpenChange} size="md" height="auto">
      <DialogShell.Header
        title={t('title', { name: item.name })}
        description={dirty ? t('description.dirty') : t('description.default')}
      />

      <DialogShell.Body>
        {version.isError && <p role="alert">{version.error.message}</p>}
        {errorMessage ? (
          <div className="mb-3 rounded-md border border-destructive/40 bg-status-danger-bg p-3 text-sm text-status-danger-text">
            {errorMessage}
          </div>
        ) : null}

        <fieldset className="space-y-2" aria-label={t('ariaLabel')}>
          {STRATEGIES.map((opt) => {
            const selected = strategy === opt.value
            const warning = dirty && opt.destructiveWhenDirty
            return (
              <label
                key={opt.value}
                className={cn(
                  'flex cursor-pointer items-start gap-3 rounded-md border p-3 transition-colors',
                  selected
                    ? 'border-primary-strong/60 bg-primary/10'
                    : 'border-border hover:bg-muted/50',
                )}
              >
                <input
                  type="radio"
                  aria-label={t(opt.labelKey)}
                  name="update-strategy"
                  value={opt.value}
                  checked={selected}
                  onChange={() => setStrategy(opt.value)}
                  className="mt-0.5"
                />
                <div className="flex-1 text-sm">
                  <p className="font-medium text-foreground">{t(opt.labelKey)}</p>
                  <p className="mt-0.5 text-xs text-muted-foreground">{t(opt.descriptionKey)}</p>
                  {warning ? (
                    <p className="mt-1 text-xs text-status-warn">{t('dirtyWarning')}</p>
                  ) : null}
                </div>
              </label>
            )
          })}
        </fieldset>

        {item.latest_version ? (
          <p className="mt-3 text-xs text-muted-foreground">
            {t('latestVersion')}{' '}
            <span className="font-medium text-foreground">
              v{item.latest_version.version_label}
            </span>
          </p>
        ) : null}
      </DialogShell.Body>

      <DialogShell.Footer>
        <Button variant="outline" onClick={() => onOpenChange(false)}>
          {t('actions.cancel')}
        </Button>
        <Button
          onClick={() => void handleConfirm()}
          disabled={
            (strategy !== 'keep_current' && (version.isLoading || version.isError)) ||
            update.isPending ||
            intake.isPending ||
            (item.resource_type === 'skill' &&
              strategy !== 'keep_current' &&
              (!options.data || options.data.stopped))
          }
        >
          {update.isPending
            ? t('actions.updating')
            : inspect && strategy !== 'keep_current'
              ? ti('inspect')
              : t('actions.confirm')}
        </Button>
      </DialogShell.Footer>
    </DialogShell>
  )
}
