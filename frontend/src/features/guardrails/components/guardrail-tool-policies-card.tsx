'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'

import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Input } from '@/components/ui/input'
import { EmergencyStopButton } from '@/features/approvals/components/emergency-stop-button'
import {
  RuleEditor,
  SELECT_CLASS,
} from '@/features/tool-approval/components/tool-approval-settings'
import {
  useSaveToolPolicy,
  useSetToolTier,
  useToolPolicies,
  useToolPolicyImpact,
  useToolPolicyTargets,
} from '@/lib/hooks/use-guardrails'
import type {
  ToolPolicy,
  ToolPolicyImpact,
  ToolPolicyMode,
  ToolPolicyTarget,
  ToolPolicyUpdate,
} from '@/lib/types/guardrails'
import type { ToolApprovalClause } from '@/lib/types/runtime-policy'
import { ToolTierControl } from '@/features/tool-approval/components/tool-tier-control'
import { useGuardrailErrorMessage } from '../lib/labels'

const MODES: readonly ToolPolicyMode[] = ['always', 'when', 'never']
const EMPTY: ToolPolicyUpdate = {
  enabled: null,
  default_mode: null,
  allowed_modes: null,
  rule: null,
}
const EMPTY_CLAUSE: ToolApprovalClause = { source: 'args', path: '', op: 'exists' }

interface Editing {
  key: string
  name: string
  riskLevel: string | null
  version: string
  target: ToolPolicyTarget | undefined
  saved: ToolPolicy | null
}

export function GuardrailToolPoliciesCard({
  tenantId,
  isAdmin,
}: {
  tenantId: string
  isAdmin: boolean
}) {
  const t = useTranslations('guardrails.toolPolicies')
  const policies = useToolPolicies(tenantId)
  const targets = useToolPolicyTargets(tenantId, isAdmin)
  const [editing, setEditing] = useState<Editing | null>(null)
  const saved = policies.data?.policies ?? []
  const mixedVersions = targets.data?.some(
    (target) => target.tierVersion != null && target.tierVersion !== policies.data?.version,
  )
  const version = mixedVersions ? null : policies.data?.version
  const byKey = new Map((targets.data ?? []).map((target) => [target.key, target]))
  const free = (targets.data ?? []).filter(
    (target) => !saved.some((policy) => policy.resource_key === target.key),
  )

  function add(key: string) {
    const target = byKey.get(key)
    if (!target || !version) return
    setEditing({
      version,
      target,
      key,
      name: targetLabel(target),
      riskLevel: target.risk_level ?? null,
      saved: null,
    })
  }

  return (
    <SettingsSectionCard
      title={t('title')}
      description={isAdmin ? t('description') : t('readOnly')}
    >
      <div className="space-y-4">
        {saved.length === 0 ? (
          <p className="text-sm text-muted-foreground">{t('empty')}</p>
        ) : (
          <ul className="divide-y divide-border">
            {saved.map((policy) => (
              <li key={policy.resource_key} className="flex flex-wrap items-center gap-2 py-3">
                <p className="min-w-0 flex-1 truncate text-sm text-foreground">
                  {byKey.has(policy.resource_key)
                    ? targetLabel(byKey.get(policy.resource_key) as ToolPolicyTarget)
                    : policy.resource_name}
                </p>
                <PolicySummary policy={policy} />
                {isAdmin && version ? (
                  <Button
                    size="sm"
                    variant="outline"
                    aria-label={t('editOf', { tool: policy.resource_name })}
                    disabled={targets.isPending}
                    onClick={() =>
                      setEditing({
                        key: policy.resource_key,
                        version,
                        target: byKey.get(policy.resource_key),
                        name: policy.resource_name,
                        riskLevel: byKey.get(policy.resource_key)?.risk_level ?? null,
                        saved: policy,
                      })
                    }
                  >
                    {t('edit')}
                  </Button>
                ) : null}
              </li>
            ))}
          </ul>
        )}
        {isAdmin && policies.isSuccess && !version ? (
          <p className="text-sm text-destructive" role="alert">
            {t('missingVersion')}
          </p>
        ) : null}
        {isAdmin && !editing ? (
          <label className="flex flex-wrap items-center gap-2 text-sm">
            <span>{t('add')}</span>
            <select
              className={SELECT_CLASS}
              value=""
              disabled={free.length === 0 || !version}
              onChange={(event) => add(event.target.value)}
            >
              <option value="">{t('pick')}</option>
              {(
                ['mcp_server', 'mcp_tool', 'provider', 'tool', 'builtin', 'skill', 'agent'] as const
              ).map((kind) => {
                const items = free.filter((target) => target.kind === kind)
                return items.length === 0 ? null : (
                  <optgroup key={kind} label={t(`kind.${kind}`)}>
                    {items.map((target) => (
                      <option key={target.key} value={target.key}>
                        {targetLabel(target)}
                      </option>
                    ))}
                  </optgroup>
                )
              })}
            </select>
          </label>
        ) : null}
        {isAdmin && editing ? (
          <ToolPolicyEditor
            key={editing.key}
            tenantId={tenantId}
            editing={editing}
            onClose={() => setEditing(null)}
          />
        ) : null}
      </div>
    </SettingsSectionCard>
  )
}

function targetLabel(target: ToolPolicyTarget): string {
  return target.source ? `${target.source} · ${target.name}` : target.name
}

function PolicySummary({ policy }: { policy: ToolPolicy }) {
  const t = useTranslations('guardrails.toolPolicies')
  const mode = useTranslations('toolApproval.toolMode')
  if (policy.enabled === false) return <Badge variant="destructive">{t('off')}</Badge>
  return (
    <>
      {policy.max_calls_per_minute ? (
        <Badge variant="outline">{t('limitSummary', { count: policy.max_calls_per_minute })}</Badge>
      ) : null}
      {policy.preapproval_stale ? (
        <Badge variant="destructive">{t('preapprovalStale')}</Badge>
      ) : null}
      {policy.preapprove_tier3 ? <Badge variant="secondary">{t('preapproved')}</Badge> : null}
      {policy.enabled ? <Badge variant="outline">{t('on')}</Badge> : null}
      {policy.allowed_modes ? (
        <Badge variant="outline">
          {t('allowedSummary', { modes: policy.allowed_modes.map((m) => mode(m)).join(', ') })}
        </Badge>
      ) : null}
      {policy.default_mode ? (
        <Badge variant="secondary">
          {t('defaultSummary', { mode: mode(policy.default_mode) })}
        </Badge>
      ) : null}
    </>
  )
}

function sameDraft(a: ToolPolicyUpdate, b: ToolPolicyUpdate): boolean {
  return (
    (a.max_calls_per_minute ?? null) === (b.max_calls_per_minute ?? null) &&
    Boolean(a.preapprove_tier3) === Boolean(b.preapprove_tier3) &&
    a.enabled === b.enabled &&
    a.default_mode === b.default_mode &&
    JSON.stringify(a.allowed_modes) === JSON.stringify(b.allowed_modes) &&
    JSON.stringify(a.rule) === JSON.stringify(b.rule)
  )
}

function ToolPolicyEditor({
  tenantId,
  editing,
  onClose,
}: {
  tenantId: string
  editing: Editing
  onClose: () => void
}) {
  const t = useTranslations('guardrails.toolPolicies')
  const mode = useTranslations('toolApproval.toolMode')
  const level = useTranslations('guardrails.toolRisk.level')
  const errorMessage = useGuardrailErrorMessage()
  const save = useSaveToolPolicy(tenantId)
  const setTier = useSetToolTier(tenantId)
  const target = editing.target
  const canLimit =
    target &&
    (['mcp_tool', 'tool', 'provider'].includes(target.kind) ||
      ['builtin:web_search', 'builtin:web_scraper'].includes(target.key))
  const showPreapproval =
    target?.effective_tier === 3 &&
    target.tool_fingerprint &&
    ![
      'builtin:execute_in_skill',
      'builtin:task',
      'builtin:start_async_task',
      'builtin:update_async_task',
      'builtin:cancel_async_task',
    ].includes(editing.key)
  const [confirmed, setConfirmed] = useState(false)
  const impact = useToolPolicyImpact(tenantId)
  const start: ToolPolicyUpdate = editing.saved
    ? {
        ...(editing.saved.preapprove_tier3 ? { preapprove_tier3: true } : {}),
        ...(editing.saved.max_calls_per_minute
          ? { max_calls_per_minute: editing.saved.max_calls_per_minute }
          : {}),
        enabled: editing.saved.enabled,
        default_mode: editing.saved.default_mode,
        allowed_modes: editing.saved.allowed_modes,
        rule: editing.saved.rule,
      }
    : EMPTY
  const [draft, setDraft] = useState<ToolPolicyUpdate>(start)
  const [rate, setRate] = useState(String(start.max_calls_per_minute ?? ''))
  const invalidRate = rate !== '' && (!/^[1-9][0-9]*$/.test(rate) || Number(rate) > 2147483647)
  const [preview, setPreview] = useState<ToolPolicyImpact | null>(null)

  const allowed = draft.allowed_modes ?? MODES
  const clause = draft.default_mode === 'when' ? (draft.rule?.all?.[0] ?? EMPTY_CLAUSE) : null
  const empty = sameDraft(draft, EMPTY)
  const problem = invalidRate
    ? t('invalidLimit')
    : draft.allowed_modes && draft.allowed_modes.length > 1 && !draft.default_mode
      ? t('needsDefault')
      : clause && !clause.path
        ? t('needsRule')
        : null
  const busy = save.isPending || impact.isPending || setTier.isPending
  const needsConsent = draft.preapprove_tier3 && !start.preapprove_tier3
  const riskLabel = (risk: string | null | undefined) =>
    risk && level.has(risk) ? level(risk) : (risk ?? '')

  function change(next: Partial<ToolPolicyUpdate>) {
    setPreview(null)
    if (next.enabled === false && draft.preapprove_tier3) {
      setConfirmed(false)
      setDraft((prev) => ({ ...prev, ...next, preapprove_tier3: false }))
      return
    }
    setDraft((prev) => ({ ...prev, ...next }))
  }

  function toggle(item: ToolPolicyMode, checked: boolean) {
    const next = MODES.filter((m) => (m === item ? checked : allowed.includes(m)))
    if (next.length === 0) return
    const keeps = draft.default_mode && next.includes(draft.default_mode)
    change({
      allowed_modes: next.length === MODES.length ? null : next,
      default_mode: next.length === 1 ? next[0] : keeps ? draft.default_mode : null,
      rule:
        (next.length === 1 ? next[0] : keeps ? draft.default_mode : null) === 'when'
          ? draft.rule
          : null,
    })
  }

  function write(data: ToolPolicyUpdate) {
    save.mutate(
      {
        key: editing.key,
        version: editing.version,
        data: data.preapprove_tier3
          ? { ...data, tool_fingerprint: target?.tool_fingerprint ?? undefined }
          : data,
      },
      {
        onSuccess: (result) => {
          toast.success(result.policy ? t('saved') : t('removed'))
          onClose()
        },
        onError: (err) => toast.error(errorMessage(err)),
      },
    )
  }

  function submit() {
    if (preview) return write(draft)
    impact.mutate(
      { key: editing.key, data: draft },
      {
        onSuccess: (result) => {
          if (result.agents.length === 0 && result.warnings.length === 0) write(draft)
          else setPreview(result)
        },
        onError: (err) => toast.error(errorMessage(err)),
      },
    )
  }

  return (
    <div className="moldy-muted-panel space-y-3 p-3" data-tool-policy-editor={editing.key}>
      <div className="flex flex-wrap items-center gap-2">
        <p className="text-sm font-medium text-foreground">{editing.name}</p>
        {canLimit ? (
          <EmergencyStopButton
            key={tenantId}
            scope="tool"
            tenantId={tenantId}
            targetId={editing.key}
            targetName={editing.name}
          />
        ) : null}
        {editing.riskLevel ? <Badge variant="outline">{riskLabel(editing.riskLevel)}</Badge> : null}
      </div>
      {target ? (
        <ToolTierControl
          admin
          target={target}
          busy={busy || !sameDraft(draft, start)}
          onSave={(data) =>
            setTier.mutate(
              { key: editing.key, data, version: editing.version },
              {
                onSuccess: () => {
                  toast.success(t('tierSaved'))
                  onClose()
                },
                onError: (err) => toast.error(errorMessage(err)),
              },
            )
          }
        />
      ) : null}
      {editing.saved?.preapproval_stale ? (
        <p role="status" className="moldy-status-warn rounded-md p-2 text-sm">
          {t('preapprovalChanged')}
        </p>
      ) : null}
      <label className="flex flex-wrap items-center justify-between gap-2 text-sm">
        <span>{t('enabled.label')}</span>
        <select
          className={SELECT_CLASS}
          value={draft.enabled === null ? 'follow' : draft.enabled ? 'on' : 'off'}
          onChange={(event) =>
            change({
              enabled: event.target.value === 'follow' ? null : event.target.value === 'on',
            })
          }
        >
          <option value="follow">{t('enabled.follow')}</option>
          <option value="on">{t('enabled.on')}</option>
          <option value="off">{t('enabled.off')}</option>
        </select>
      </label>
      {canLimit ? (
        <div className="space-y-1">
          <label className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span>{t('limitLabel')}</span>
            <Input
              className="w-36"
              type="text"
              inputMode="numeric"
              value={rate}
              disabled={busy}
              aria-invalid={invalidRate}
              placeholder={t('unlimited')}
              onChange={(event) => {
                const next = event.target.value
                setRate(next)
                change({ max_calls_per_minute: next === '' ? null : Number(next) })
              }}
            />
          </label>
          <p className="text-xs text-muted-foreground">{t('limitHint')}</p>
        </div>
      ) : null}
      {draft.enabled === false ? (
        <p className="text-xs text-muted-foreground">{t('offHint')}</p>
      ) : (
        <>
          {showPreapproval ? (
            <div className="space-y-2 text-sm">
              <label className="flex items-center gap-2">
                <Checkbox
                  checked={Boolean(draft.preapprove_tier3)}
                  disabled={busy}
                  onCheckedChange={(checked) => {
                    setConfirmed(false)
                    change({ preapprove_tier3: checked === true })
                  }}
                />
                {t('preapprove')}
              </label>
              <p className="text-xs text-muted-foreground">{t('preapproveHint')}</p>
              {needsConsent ? (
                <label className="moldy-status-warn flex items-center gap-2 rounded-md p-2">
                  <Checkbox
                    checked={confirmed}
                    disabled={busy}
                    onCheckedChange={(checked) => setConfirmed(checked === true)}
                  />
                  {t('preapproveConfirm')}
                </label>
              ) : null}
            </div>
          ) : null}
          <fieldset className="space-y-1.5">
            <legend className="text-sm">{t('allowed')}</legend>
            <div className="flex flex-wrap gap-4">
              {MODES.map((item) => (
                <label key={item} className="flex items-center gap-2 text-sm">
                  <Checkbox
                    checked={allowed.includes(item)}
                    onCheckedChange={(checked) => toggle(item, checked === true)}
                  />
                  {mode(item)}
                </label>
              ))}
            </div>
            <p className="text-xs text-muted-foreground">{t('allowedHint')}</p>
          </fieldset>
          <label className="flex flex-wrap items-center justify-between gap-2 text-sm">
            <span>{t('default')}</span>
            <select
              className={SELECT_CLASS}
              value={draft.default_mode ?? 'none'}
              disabled={allowed.length === 1}
              onChange={(event) => {
                const next = event.target.value === 'none' ? null : event.target.value
                change({
                  default_mode: next as ToolPolicyMode | null,
                  rule: next === 'when' ? draft.rule : null,
                })
              }}
            >
              <option value="none">{t('defaultNone')}</option>
              {allowed.map((item) => (
                <option key={item} value={item}>
                  {mode(item)}
                </option>
              ))}
            </select>
          </label>
          {clause ? (
            <RuleEditor
              tool={`company:${editing.key}`}
              clause={clause}
              onChange={(next) => change({ rule: { all: [next] } })}
            />
          ) : null}
        </>
      )}
      {problem ? <p className="text-sm text-muted-foreground">{problem}</p> : null}
      {preview ? (
        <div className="space-y-2" role="status" data-tool-policy-impact>
          {preview.warnings.map((warning) => (
            <p key={warning.code} className="moldy-status-warn rounded-md p-2 text-sm">
              {t(`warning.${warning.code}`, { level: riskLabel(warning.risk_level) })}
            </p>
          ))}
          {preview.agents.length > 0 ? (
            <>
              <p className="text-sm text-foreground">
                {t('impactTitle', { count: preview.total })}
              </p>
              <ul className="space-y-1 text-sm text-muted-foreground">
                {preview.agents.map((agent) => (
                  <li key={`${agent.id}:${agent.tool_key}`}>
                    {t(`impact.${agent.reason}`, {
                      agent: agent.name,
                      tool: agent.tool_name,
                      mode: mode(agent.mode),
                    })}
                  </li>
                ))}
              </ul>
            </>
          ) : null}
        </div>
      ) : null}
      <div className="flex flex-wrap gap-2">
        <Button
          size="sm"
          disabled={
            busy ||
            problem !== null ||
            (needsConsent && !confirmed) ||
            (empty && !editing.saved) ||
            sameDraft(draft, start)
          }
          onClick={submit}
        >
          {preview ? t('confirm') : t('save')}
        </Button>
        {editing.saved ? (
          <Button size="sm" variant="outline" disabled={busy} onClick={() => write(EMPTY)}>
            {t('remove')}
          </Button>
        ) : null}
        <Button size="sm" variant="ghost" disabled={busy} onClick={onClose}>
          {t('cancel')}
        </Button>
      </div>
    </div>
  )
}
