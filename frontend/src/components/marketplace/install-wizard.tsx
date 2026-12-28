'use client'
import { useRouter } from 'next/navigation'
import { useIntakeOptions, useIntakeAction } from '@/lib/hooks/use-skill-intakes'

import Link from 'next/link'
import { useMemo, useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { DialogShell } from '@/components/shared/dialog-shell'
import { CredentialBadge } from '@/components/marketplace/badges/credential-badge'
import { OriginBadge } from '@/components/marketplace/badges/origin-badge'
import { SupportBadge } from '@/components/marketplace/badges/support-badge'
import { DeclaredTools } from '@/components/marketplace/declared-tools'
import { ApiError } from '@/lib/api/client'
import {
  useReviewInstallation,
  useInstallItem,
  useMarketplaceVersion,
} from '@/lib/hooks/use-marketplace'
import { useCredentials } from '@/lib/hooks/use-credentials'
import type { Credential } from '@/lib/types/credential'
import type {
  CredentialRequirement,
  InstallationReview,
  MarketplaceInstallation,
  MarketplaceItem,
  MarketplaceVersionDetail,
} from '@/lib/types/marketplace'
import { cn } from '@/lib/utils'

type Step = 'review' | 'credentials' | 'confirm' | 'done'

const SKIP_VALUE = '__skip__'

interface InstallWizardProps {
  item: MarketplaceItem | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

export function InstallWizard({ item, open, onOpenChange }: InstallWizardProps) {
  const t = useTranslations('marketplace.installWizard')
  const versionId = item?.latest_version?.id ?? null
  const {
    data: versionDetail,
    isLoading,
    error,
    refetch,
  } = useMarketplaceVersion(open ? versionId : null)

  if (!item || !open) return null

  if (versionId && isLoading) {
    return (
      <DialogShell open={open} onOpenChange={onOpenChange} size="lg" height="fixed">
        <DialogShell.Header title={t('title', { name: item.name })} />
        <DialogShell.Body>
          <p className="text-sm text-muted-foreground">{t('loadingVersion')}</p>
        </DialogShell.Body>
      </DialogShell>
    )
  }

  if (versionId && error && !versionDetail) {
    return (
      <DialogShell open={open} onOpenChange={onOpenChange} size="lg" height="fixed">
        <DialogShell.Header title={t('title', { name: item.name })} />
        <DialogShell.Body>
          <div className="rounded-md border border-destructive/40 bg-status-danger-bg p-3 text-sm text-status-danger-text">
            {t('errors.loadVersion')}
          </div>
        </DialogShell.Body>
        <DialogShell.Footer>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            {t('actions.cancel')}
          </Button>
          <Button onClick={() => void refetch()}>{t('actions.retry')}</Button>
        </DialogShell.Footer>
      </DialogShell>
    )
  }

  if (
    versionDetail &&
    (versionDetail.payload?.manifest_version === 2 || versionDetail.payload?.dependency_graph)
  ) {
    return (
      <PlanReview
        key={versionDetail.id}
        item={item}
        version={versionDetail.id}
        detail={versionDetail}
        open={open}
        onOpenChange={onOpenChange}
      />
    )
  }
  return (
    <InstallWizardInner
      key={item.id}
      item={item}
      versionDetail={versionDetail ?? null}
      open={open}
      onOpenChange={onOpenChange}
    />
  )
}

function parseRequirements(
  raw: Array<Record<string, unknown>> | null | undefined,
): CredentialRequirement[] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter((r): r is Record<string, unknown> => {
      if (!r || typeof r !== 'object') return false
      return typeof r.key === 'string' && typeof r.definition_key === 'string'
    })
    .map((r) => ({
      key: r.key as string,
      definition_key: r.definition_key as string,
      required: (r.required as boolean) ?? true,
      label: (r.label as string) ?? (r.key as string),
      description: (r.description as string | null) ?? null,
      fields: Array.isArray(r.fields) ? (r.fields as string[]) : [],
      injection: (r.injection as CredentialRequirement['injection']) ?? 'env',
      scope: (r.scope as CredentialRequirement['scope']) ?? 'user',
    }))
}

function getInstalledResourceHref(
  item: MarketplaceItem,
  installation?: MarketplaceInstallation | null,
): string | null {
  const installStatus = installation?.install_status ?? item.installation.status
  if (installStatus !== 'active') return null

  const resourceId =
    item.resource_type === 'skill'
      ? (installation?.installed_skill_id ?? item.installation.installed_resource_id)
      : item.resource_type === 'mcp'
        ? (installation?.installed_mcp_server_id ?? item.installation.installed_resource_id)
        : (installation?.installed_agent_blueprint_id ??
          installation?.installed_agent_id ??
          item.installation.installed_resource_id)

  if (!resourceId) return null
  if (item.resource_type === 'skill') return `/skills/${resourceId}/source`
  if (item.resource_type === 'mcp') return `/mcp-servers?detailId=${resourceId}`
  return `/agents/new/template?blueprintId=${resourceId}`
}

interface InstallWizardInnerProps {
  review?: InstallationReview
  item: MarketplaceItem
  versionDetail: MarketplaceVersionDetail | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

function InstallWizardInner({
  review,
  item,
  versionDetail,
  open,
  onOpenChange,
}: InstallWizardInnerProps) {
  const t = useTranslations('marketplace.installWizard')
  const requirements = useMemo(
    () => parseRequirements(versionDetail?.credential_requirements),
    [versionDetail],
  )
  const options = useIntakeOptions()
  const intake = useIntakeAction()
  const inspect =
    item.resource_type === 'skill' && options.enforced && item.installation.status !== 'needs_setup'
  const hasAnyRequirement = !inspect && requirements.length > 0
  const steps: Step[] = hasAnyRequirement
    ? ['review', 'credentials', 'confirm', 'done']
    : ['review', 'confirm', 'done']

  const initialStep: Step =
    item.installation.status === 'needs_setup'
      ? hasAnyRequirement
        ? 'credentials'
        : 'confirm'
      : 'review'

  const [step, setStep] = useState<Step>(initialStep)
  const [nameOverride, setNameOverride] = useState<string>('')
  const [bindings, setBindings] = useState<Record<string, string>>({})
  const [errorMessage, setErrorMessage] = useState<string | null>(null)
  const [installedHref, setInstalledHref] = useState<string | null>(null)
  const router = useRouter()
  const ti = useTranslations('skill.intake')
  const install = useInstallItem(item.id)

  const missingRequiredKeys = requirements
    .filter((r) => r.required && !bindings[r.key])
    .map((r) => r.key)

  async function handleInstall() {
    setErrorMessage(null)
    try {
      if (inspect) {
        await intake.mutateAsync({
          path: '/marketplace',
          key: review?.client_request_id,
          body: {
            item_id: item.id,
            review,
            version_id: item.latest_version?.id,
            install_mode: 'reuse_or_update',
          },
        })
        toast.success(ti('received'))
        onOpenChange(false)
        router.push('/skills')
        return
      }
      const installation = await install.mutateAsync({
        ...review,
        version_id: review ? versionDetail?.id : undefined,
        name_override: nameOverride || undefined,
        credential_bindings: bindings,
        install_missing_credentials: 'needs_setup',
        install_mode: 'reuse_or_update',
      })
      setInstalledHref(getInstalledResourceHref(item, installation))
      setStep('done')
      const willNeedSetup = missingRequiredKeys.length > 0
      toast.success(
        willNeedSetup
          ? t('toast.installedNeedsSetup', { name: item.name })
          : t('toast.installed', { name: item.name }),
      )
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorMessage(
          err.code === 'marketplace_item_not_found'
            ? t('errors.notFound')
            : err.code === 'marketplace_item_disabled'
              ? t('errors.disabled')
              : err.code === 'marketplace_credential_mismatch'
                ? t('errors.credentialMismatch')
                : err.code === 'marketplace_credential_required'
                  ? t('errors.credentialRequired')
                  : err.message || t('errors.failed'),
        )
      } else {
        setErrorMessage(t('errors.network'))
      }
    }
  }

  const stepIndex = steps.indexOf(step)
  const isFirst = stepIndex === 0
  const isLast = step === 'done'

  function goNext() {
    if (stepIndex < steps.length - 1) {
      const next = steps[stepIndex + 1]
      if (next === 'done') {
        void handleInstall()
      } else {
        setStep(next)
      }
    }
  }

  function goBack() {
    if (stepIndex > 0) setStep(steps[stepIndex - 1])
  }

  return (
    <DialogShell open={open} onOpenChange={onOpenChange} size="lg" height="fixed">
      <DialogShell.Header
        title={t('title', { name: item.name })}
        description={item.description ?? undefined}
        actions={
          <>
            <OriginBadge summary={item.origin_summary} />
            <CredentialBadge summary={item.credential_summary} />
            <SupportBadge profile={item.execution_profile} />
          </>
        }
      />

      <DialogShell.Split>
        <DialogShell.Sidebar>
          <ol className="space-y-1 text-sm" role="list">
            {steps.map((s, i) => (
              <li
                key={s}
                aria-current={s === step ? 'step' : undefined}
                className={cn(
                  'flex items-center gap-2 rounded-md px-2 py-1.5',
                  s === step
                    ? 'bg-primary/15 font-medium text-primary-strong-text'
                    : 'text-muted-foreground',
                )}
              >
                <span className="inline-flex size-5 items-center justify-center rounded-full bg-muted text-xs">
                  {i + 1}
                </span>
                <span className="capitalize">{t(`steps.${s}`)}</span>
              </li>
            ))}
          </ol>
        </DialogShell.Sidebar>

        <DialogShell.Body>
          {errorMessage ? (
            <div className="rounded-md border border-destructive/40 bg-status-danger-bg p-3 text-sm text-status-danger-text">
              {errorMessage}
            </div>
          ) : null}

          {step === 'review' ? (
            inspect ? (
              <div className="space-y-4">
                <p>{ti('marketHelp')}</p>
                <ToolsInUse item={item} />
              </div>
            ) : (
              <ReviewStep item={item} nameOverride={nameOverride} setName={setNameOverride} />
            )
          ) : null}

          {step === 'credentials' ? (
            <CredentialsStep
              requirements={requirements}
              bindings={bindings}
              setBindings={setBindings}
            />
          ) : null}

          {step === 'confirm' ? (
            inspect ? (
              <p>{ti('marketConfirm')}</p>
            ) : (
              <ConfirmStep
                item={item}
                nameOverride={nameOverride}
                requirements={requirements}
                bindings={bindings}
                missingRequiredKeys={missingRequiredKeys}
              />
            )
          ) : null}

          {step === 'done' ? (
            <DoneStep
              item={item}
              installedHref={installedHref}
              onClose={() => onOpenChange(false)}
            />
          ) : null}
        </DialogShell.Body>
      </DialogShell.Split>

      <DialogShell.Footer>
        {isLast ? (
          <Button onClick={() => onOpenChange(false)}>{t('actions.close')}</Button>
        ) : (
          <>
            <Button variant="outline" onClick={() => onOpenChange(false)}>
              {t('actions.cancel')}
            </Button>
            {!isFirst ? (
              <Button variant="outline" onClick={goBack}>
                {t('actions.back')}
              </Button>
            ) : null}
            <Button
              onClick={goNext}
              disabled={
                install.isPending ||
                intake.isPending ||
                (item.resource_type === 'skill' && (!options.data || options.data.stopped))
              }
            >
              {stepIndex === steps.length - 2
                ? install.isPending
                  ? t('actions.installing')
                  : inspect
                    ? ti('inspect')
                    : t('actions.install')
                : t('actions.next')}
            </Button>
          </>
        )}
      </DialogShell.Footer>
    </DialogShell>
  )
}

function ReviewStep({
  item,
  nameOverride,
  setName,
}: {
  item: MarketplaceItem
  nameOverride: string
  setName: (v: string) => void
}) {
  const t = useTranslations('marketplace.installWizard.review')
  return (
    <div className="space-y-4">
      <div className="text-sm text-muted-foreground">
        <p>
          {t('resourceType')}{' '}
          <span className="font-medium text-foreground">{item.resource_type}</span>
        </p>
        {item.latest_version ? (
          <p>
            {t('latestVersion')}{' '}
            <span className="font-medium text-foreground">
              v{item.latest_version.version_label}
            </span>
          </p>
        ) : null}
        {item.execution_profile?.support_level ? (
          <p>
            {t('supportLevel')}{' '}
            <span className="font-medium text-foreground">
              {item.execution_profile.support_level}
            </span>
          </p>
        ) : null}
      </div>

      <ToolsInUse item={item} />

      <div className="space-y-1.5">
        <label htmlFor="name-override" className="block">
          {t('customName')}
        </label>
        <Input
          id="name-override"
          value={nameOverride}
          onChange={(e) => setName(e.target.value)}
          placeholder={item.name}
        />
      </div>
    </div>
  )
}

function ToolsInUse({ item }: { item: MarketplaceItem }) {
  const t = useTranslations('marketplace.installWizard.review')
  const tools = item.execution_profile?.tool_dependencies ?? []
  if (tools.length === 0) return null
  return (
    <div className="space-y-1.5 rounded-md border border-border bg-muted/40 px-3 py-2 text-sm text-muted-foreground">
      <p>{t('tools')}</p>
      <DeclaredTools label={t('tools')} tools={tools} />
    </div>
  )
}

function CredentialsStep({
  requirements,
  bindings,
  setBindings,
}: {
  requirements: CredentialRequirement[]
  bindings: Record<string, string>
  setBindings: (b: Record<string, string>) => void
}) {
  const t = useTranslations('marketplace.installWizard')
  const { data: credentials, isLoading } = useCredentials()

  function update(key: string, value: string) {
    if (value === SKIP_VALUE) {
      const next = { ...bindings }
      delete next[key]
      setBindings(next)
    } else {
      setBindings({ ...bindings, [key]: value })
    }
  }

  return (
    <div className="space-y-4 text-sm">
      <p className="text-muted-foreground">
        {t.rich('credentialHelp', {
          code: (chunks) => <code className="font-mono text-xs">{chunks}</code>,
        })}
      </p>

      <ul className="space-y-3">
        {requirements.map((req) => (
          <RequirementRow
            key={req.key}
            requirement={req}
            value={bindings[req.key] ?? SKIP_VALUE}
            onChange={(v) => update(req.key, v)}
            credentials={credentials ?? []}
            isLoading={isLoading}
          />
        ))}
      </ul>
    </div>
  )
}

function RequirementRow({
  requirement,
  value,
  onChange,
  credentials,
  isLoading,
}: {
  requirement: CredentialRequirement
  value: string
  onChange: (v: string) => void
  credentials: Credential[]
  isLoading: boolean
}) {
  const t = useTranslations('marketplace.installWizard')
  const matched = credentials.filter((c) => c.definition_key === requirement.definition_key)
  const hasMatch = matched.length > 0
  const isRequiredAndMissing = requirement.required && value === SKIP_VALUE

  return (
    <li className="rounded-md border border-border bg-background p-3">
      <div className="mb-2 flex items-start justify-between gap-2">
        <div>
          <p className="font-medium text-foreground">
            {requirement.label}
            {requirement.required ? (
              <span className="ml-1.5 text-destructive">*</span>
            ) : (
              <span className="ml-1.5 text-xs font-normal text-muted-foreground">
                {t('optional')}
              </span>
            )}
          </p>
          {requirement.description ? (
            <p className="mt-0.5 text-xs text-muted-foreground">{requirement.description}</p>
          ) : null}
          <p className="mt-0.5 text-xs text-muted-foreground">
            {t('type')} <code className="font-mono">{requirement.definition_key}</code>
          </p>
        </div>
      </div>

      {isLoading ? (
        <p className="text-xs text-muted-foreground">{t('loadingCredentials')}</p>
      ) : hasMatch ? (
        <Select value={value} onValueChange={(v) => onChange(v ?? SKIP_VALUE)}>
          <SelectTrigger>
            <SelectValue placeholder={t('selectCredential')}>
              {value === SKIP_VALUE
                ? t('skip')
                : (matched.find((c) => c.id === value)?.name ?? t('selectCredential'))}
            </SelectValue>
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={SKIP_VALUE}>{t('skip')}</SelectItem>
            {matched.map((c) => (
              <SelectItem key={c.id} value={c.id}>
                {c.name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      ) : (
        <div className="rounded-md border border-dashed border-status-warn/40 bg-status-warn/5 p-2 text-xs">
          <p className="text-status-warn">
            {t.rich('missingType', {
              type: () => <code className="font-mono">{requirement.definition_key}</code>,
            })}
          </p>
          <Link
            href="/settings/credentials"
            className="mt-1 inline-block text-primary-strong-text hover:underline"
          >
            {t('createCredential')}
          </Link>
        </div>
      )}

      {isRequiredAndMissing ? (
        <p className="mt-2 text-xs text-status-warn">
          {t.rich('requiredMissing', {
            code: (chunks) => <code className="font-mono">{chunks}</code>,
          })}
        </p>
      ) : null}
    </li>
  )
}

function ConfirmStep({
  item,
  nameOverride,
  requirements,
  bindings,
  missingRequiredKeys,
}: {
  item: MarketplaceItem
  nameOverride: string
  requirements: CredentialRequirement[]
  bindings: Record<string, string>
  missingRequiredKeys: string[]
}) {
  const t = useTranslations('marketplace.installWizard.confirm')
  const boundCount = Object.keys(bindings).length
  const willNeedSetup = missingRequiredKeys.length > 0

  return (
    <div className="space-y-3 text-sm">
      <p>{t('intro')}</p>
      <ul className="list-inside list-disc space-y-1 text-muted-foreground">
        <li>{t(`create.${item.resource_type}`)}</li>
        <li>{t(`copy.${item.resource_type}`)}</li>
        {boundCount > 0 ? (
          <li>
            {t('bind', { count: boundCount })}{' '}
            {requirements
              .filter((r) => bindings[r.key])
              .map((r) => r.label)
              .join(', ')}
          </li>
        ) : null}
        {willNeedSetup ? (
          <li className="text-status-warn">
            {t('needsSetup', { keys: missingRequiredKeys.join(', ') })}
          </li>
        ) : null}
      </ul>
      <div className="rounded-md bg-muted p-3">
        <p>
          <span className="text-muted-foreground">{t('name')}</span>{' '}
          <span className="font-medium">{nameOverride || item.name}</span>
        </p>
        {item.latest_version ? (
          <p>
            <span className="text-muted-foreground">{t('version')}</span>{' '}
            <span className="font-medium">v{item.latest_version.version_label}</span>
          </p>
        ) : null}
      </div>
    </div>
  )
}

function DoneStep({
  item,
  installedHref,
  onClose,
}: {
  item: MarketplaceItem
  installedHref: string | null
  onClose: () => void
}) {
  const t = useTranslations('marketplace.installWizard.done')
  const tc = useTranslations('marketplace.installWizard.actions')
  return (
    <div className="flex flex-col items-center justify-center space-y-3 text-center">
      <p className="text-base font-medium">{t('title', { name: item.name })}</p>
      <p className="text-sm text-muted-foreground">{t(`description.${item.resource_type}`)}</p>
      <div className="flex flex-wrap items-center justify-center gap-2">
        {installedHref ? (
          <Button variant="default" render={<Link href={installedHref} onClick={onClose} />}>
            {t(`open.${item.resource_type}`)}
          </Button>
        ) : null}
        <Button variant="outline" onClick={onClose}>
          {tc('close')}
        </Button>
      </div>
    </div>
  )
}

export function PlanReview({
  detail,
  installationId,
  onApprove,
  busy,
  problem,
  item,
  version,
  open,
  onOpenChange,
}: {
  item: MarketplaceItem
  version: string
  detail: MarketplaceVersionDetail
  installationId?: string
  onApprove?: (review: InstallationReview) => void
  busy?: boolean
  problem?: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const t = useTranslations('marketplace.installWizard')
  const plan = useReviewInstallation(item.id, version)
  const [token, setToken] = useState(() => crypto.randomUUID())
  const [excludedPaths, setExcludedPaths] = useState<string[]>([])
  const [targets, setTargets] = useState<Record<string, string>>({})
  const [approved, setApproved] = useState<InstallationReview>()
  const options = plan.data?.dependencies.filter((dep) => dep.can_exclude) ?? []
  const reviewed = plan.variables?.excludedPaths ?? []
  const changed =
    JSON.stringify(targets) !== JSON.stringify(plan.variables?.bindings ?? {}) ||
    reviewed.length !== excludedPaths.length ||
    reviewed.some((path) => !excludedPaths.includes(path))
  const currentPlan = changed ? undefined : plan.data
  function review() {
    plan.mutate({
      token,
      excludedPaths,
      ...(Object.keys(targets).length ? { bindings: targets } : {}),
      ...(installationId ? { installationId } : {}),
    })
  }
  function setExcluded(path: string, checked: boolean) {
    setToken(crypto.randomUUID())
    if (checked)
      setTargets((old) =>
        Object.fromEntries(
          Object.entries(old).filter(([key]) => key !== path && !key.startsWith(path + '/')),
        ),
      )
    setExcludedPaths((current) =>
      checked ? [...current, path] : current.filter((value) => value !== path),
    )
  }
  if (approved)
    return (
      <InstallWizardInner
        key={approved.plan_id}
        item={item}
        versionDetail={detail}
        open={open}
        onOpenChange={onOpenChange}
        review={approved}
      />
    )
  const active = currentPlan?.dependencies.filter((p) => p.status !== 'excluded') ?? []
  const ready =
    currentPlan?.enabled &&
    active.length > 0 &&
    active.every(
      (p) => p.status !== 'depth_exceeded' && (p.path === 'root' || currentPlan.bindings[p.path]),
    )
  function approve() {
    if (!currentPlan || !ready) return
    const proof = {
      plan_id: currentPlan.plan_id,
      digest: currentPlan.digest,
      client_request_id: currentPlan.client_request_id,
      consents: active.map((p) => p.path),
      bindings: currentPlan.bindings,
      excluded_paths: excludedPaths,
    }
    if (onApprove) onApprove(proof)
    else setApproved(proof)
  }
  return (
    <DialogShell open={open} onOpenChange={onOpenChange} size="lg" height="fixed">
      <DialogShell.Header title={t('title', { name: item.name })} />
      <DialogShell.Body>
        <p className="text-sm">
          {t(plan.data?.enabled === false ? 'plan.disabled' : 'plan.pending')}
        </p>
        {problem && <p role="alert">{problem}</p>}
        {Object.entries(plan.data?.choices ?? {}).map(([path, choices]) =>
          excludedPaths.some(
            (excluded) => path === excluded || path.startsWith(excluded + '/'),
          ) ? null : (
            <div key={path} className="mt-3 space-y-1 break-all text-sm">
              <p>{path}</p>
              {Object.keys(choices).length ? (
                <Select
                  value={targets[path] ?? ''}
                  onValueChange={(v) => {
                    if (v) {
                      setToken(crypto.randomUUID())
                      setTargets((old) => ({ ...old, [path]: v }))
                    }
                  }}
                >
                  <SelectTrigger aria-label={t('plan.choose', { path })}>
                    <SelectValue placeholder={t('plan.select')} />
                  </SelectTrigger>
                  <SelectContent>
                    {Object.entries(choices).map(([id, name]) => (
                      <SelectItem key={id} value={id}>
                        {name}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              ) : (
                <p>{t('plan.missing')}</p>
              )}
              {currentPlan?.accounts[path] && (
                <p>{t('plan.account', { name: currentPlan.accounts[path] })}</p>
              )}
            </div>
          ),
        )}

        {plan.isPending && <p role="status">{t('plan.checking')}</p>}
        {plan.isError && <p role="alert">{t('plan.error')}</p>}
        {options.length > 0 && (
          <fieldset className="mt-4 space-y-2" disabled={plan.isPending}>
            <legend className="text-sm font-medium">{t('plan.exclude')}</legend>
            {options.map(({ path }) => {
              const inherited = excludedPaths.some((parent) => path.startsWith(parent + '/'))
              return (
                <label key={path} className="flex items-center gap-2 break-all text-sm">
                  <Checkbox
                    checked={inherited || excludedPaths.includes(path)}
                    disabled={inherited}
                    onCheckedChange={(checked) => setExcluded(path, checked)}
                  />
                  {t('plan.excludePath', { path })}
                </label>
              )
            })}
          </fieldset>
        )}
        {plan.data && changed && (
          <p role="status" className="mt-4 text-sm">
            {t('plan.changed')}
          </p>
        )}
        {currentPlan && (
          <p role="status" className="mt-4 text-sm text-muted-foreground">
            {t('plan.reviewed', {
              count: currentPlan.dependencies.filter((dep) => dep.status === 'excluded').length,
            })}
          </p>
        )}
        <ul className="divide-y divide-border">
          {currentPlan?.dependencies
            .filter((dep) => dep.status !== 'binding_required')
            .map((dep) => (
              <li key={dep.path} className="break-all py-3 text-sm">
                {dep.path} · {t(dep.required ? 'plan.required' : 'plan.optional')} ·{' '}
                {t(
                  dep.status === 'excluded'
                    ? 'plan.excluded'
                    : dep.status === 'depth_exceeded'
                      ? 'plan.depth'
                      : 'plan.review',
                )}
              </li>
            ))}
          {currentPlan?.bindings_required?.map((group) => (
            <li key={group.paths[0]} className="space-y-1 break-all py-3 text-sm">
              <p>
                {group.operations.map((op) => t(`plan.${op}`)).join(', ')} ·{' '}
                {t(group.required ? 'plan.required' : 'plan.optional')}
              </p>
              <p className="text-muted-foreground">{group.paths.join(' · ')}</p>
            </li>
          ))}
        </ul>
      </DialogShell.Body>
      <DialogShell.Footer>
        <Button variant="outline" onClick={() => onOpenChange(false)}>
          {t('actions.close')}
        </Button>
        {ready && (
          <Button onClick={approve} disabled={busy || plan.isPending}>
            {t('plan.approve')}
          </Button>
        )}
        {(!plan.data || changed || (!ready && options.length > 0)) && (
          <Button disabled={plan.isPending || (!!plan.data && !changed)} onClick={review}>
            {t(plan.data ? 'plan.apply' : 'plan.check')}
          </Button>
        )}
      </DialogShell.Footer>
    </DialogShell>
  )
}
