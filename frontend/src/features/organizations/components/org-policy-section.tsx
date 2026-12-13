'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { useOrgSectionSave } from './use-org-section-save'

import { FormFieldShell } from '@/components/shared/form-field-shell'
import { SettingsSectionCard } from '@/components/shared/settings-section-card'
import { Button } from '@/components/ui/button'
import { Switch } from '@/components/ui/switch'
import type {
  DefaultMemberRole,
  OrganizationSettings,
  OrganizationView,
  RegistrationPolicy,
} from '@/lib/types/organization'
import { OrgImagePolicySection } from './org-image-policy-section'
import { OrgSelectField } from './org-select-field'

const MEMBER_ROLES: readonly DefaultMemberRole[] = ['member', 'builder']
type RegistrationChoice = RegistrationPolicy | 'inherit'
const REGISTRATION: readonly RegistrationChoice[] = [
  'inherit',
  'invite_only',
  'default_org',
  'closed',
]

export function OrgPolicySection({ view, canEdit }: { view: OrganizationView; canEdit: boolean }) {
  return (
    <>
      <OrgPolicyForm key={view.id} view={view} canEdit={canEdit} />
      <OrgImagePolicySection
        key={JSON.stringify([view.id, canEdit])}
        view={view}
        canEdit={canEdit}
      />
    </>
  )
}

function OrgPolicyForm({ view, canEdit }: { view: OrganizationView; canEdit: boolean }) {
  const t = useTranslations('orgAdmin.settings.policy')
  const review = useTranslations('orgAdmin.settings.review')
  type Policy = Pick<
    OrganizationSettings,
    'default_member_role' | 'registration_policy' | 'allow_public_share_links'
  >
  const initial = view.settings
  const [draft, setDraft] = useState<{ base: Policy; changes: Partial<Policy> } | null>(null)
  const changes = canEdit ? (draft?.changes ?? {}) : {}
  const next: Policy = {
    default_member_role: initial.default_member_role,
    registration_policy: initial.registration_policy ?? null,
    allow_public_share_links: initial.allow_public_share_links,
    ...changes,
  }
  const fields = (Object.keys(changes) as Array<keyof Policy>).filter(
    (key) => changes[key] !== initial[key],
  )
  const dirty = Boolean(fields.length)
  function change<K extends keyof Policy>(key: K, value: Policy[K]) {
    const updated = { ...changes, [key]: value }
    if (value === initial[key]) delete updated[key]
    setDraft(
      Object.keys(updated).length ? { base: draft?.base ?? initial, changes: updated } : null,
    )
  }
  const save = useOrgSectionSave(view, canEdit, dirty, () => setDraft(null), t('saved'))
  const describe = (field: string, before: string, after: string) =>
    review('diff', { field, before, after })
  const lines = fields.map((key) => {
    switch (key) {
      case 'default_member_role':
        return describe(
          t('defaultRole'),
          t('role.' + initial.default_member_role),
          t('role.' + next.default_member_role),
        )
      case 'registration_policy':
        return describe(
          t('registration'),
          t('registrationOption.' + (initial.registration_policy ?? 'inherit')),
          t('registrationOption.' + (next.registration_policy ?? 'inherit')),
        )
      case 'allow_public_share_links':
        return describe(
          t('publicLinks'),
          review(initial.allow_public_share_links ? 'on' : 'off'),
          review(next.allow_public_share_links ? 'on' : 'off'),
        )
    }
  })
  const summary = [
    ...lines,
    review('impact'),
    ...(fields.includes('allow_public_share_links')
      ? [review(next.allow_public_share_links ? 'enable' : 'disable')]
      : []),
  ].join('\n')
  function submit() {
    save.submit(
      { settings: next },
      summary,
      fields.some((key) => draft?.base[key] !== initial[key]),
      true,
    )
  }

  return (
    <SettingsSectionCard title={t('title')} description={t('description')}>
      <div className="space-y-4">
        <OrgSelectField
          id="org-default-role"
          label={t('defaultRole')}
          description={t('defaultRoleHint')}
          value={next.default_member_role}
          options={MEMBER_ROLES}
          optionLabel={(value) => t(`role.${value}`)}
          disabled={!canEdit || save.busy}
          onChange={(value) => change('default_member_role', value)}
        />
        <OrgSelectField
          id="org-registration"
          label={t('registration')}
          description={t('registrationHint')}
          value={next.registration_policy ?? 'inherit'}
          options={REGISTRATION}
          optionLabel={(value) => t(`registrationOption.${value}`)}
          disabled={!canEdit || save.busy}
          onChange={(value) => change('registration_policy', value === 'inherit' ? null : value)}
        />
        <FormFieldShell
          id="org-public-links"
          label={t('publicLinks')}
          description={t('publicLinksHint')}
          layout="inline"
        >
          <Switch
            id="org-public-links"
            checked={next.allow_public_share_links}
            aria-describedby="org-public-links-description"
            disabled={!canEdit || save.busy}
            onCheckedChange={(value) => change('allow_public_share_links', value)}
          />
        </FormFieldShell>
        {save.stale && (
          <p role="status" className="whitespace-pre-line">
            {summary}
          </p>
        )}
        {save.error && <p role="alert">{save.error}</p>}
        {save.review}
        {canEdit ? (
          <Button variant="outline" onClick={submit} disabled={!dirty || save.busy}>
            {t('submit')}
          </Button>
        ) : (
          <p className="text-xs text-muted-foreground">{t('readOnly')}</p>
        )}
      </div>
    </SettingsSectionCard>
  )
}
