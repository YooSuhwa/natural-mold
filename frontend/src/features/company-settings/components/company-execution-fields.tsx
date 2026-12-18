import { useTranslations } from 'next-intl'

import { FormFieldShell } from '@/components/shared/form-field-shell'
import { Input } from '@/components/ui/input'
import type { CompanyExecutionSettings } from '@/lib/types/tenant-admin'

const capabilityOptions = ['enabled', 'opt_in', 'disabled'] as const
const registrationOptions = ['default_org', 'invite_only', 'closed'] as const
const selectClass = 'h-9 w-full rounded-md border border-input bg-background px-3 text-sm'

export function CompanyExecutionFields({
  value,
  onChange,
  readOnly,
}: {
  value: CompanyExecutionSettings
  onChange: (value: CompanyExecutionSettings) => void
  readOnly: boolean
}) {
  const t = useTranslations('orgAdmin.companySettings.policies.execution')
  const skillApprovals = value.runtime.skill_approvals ?? 'verified'
  return (
    <>
      <FormFieldShell id="company-timezone" label={t('timezone')} description={t('zoneHint')}>
        <Input
          id="company-timezone"
          value={value.timezone}
          disabled={readOnly}
          onChange={(e) => onChange({ ...value, timezone: e.target.value })}
        />
      </FormFieldShell>
      <FormFieldShell id="company-schedules" label={t('schedules')} description={t('scheduleHint')}>
        <Input
          id="company-schedules"
          type="number"
          min={1}
          value={value.schedules_max_per_user ?? ''}
          disabled={readOnly}
          onChange={(e) =>
            onChange({
              ...value,
              schedules_max_per_user: e.target.value ? e.target.valueAsNumber : null,
            })
          }
        />
      </FormFieldShell>
      <FormFieldShell id="company-registration" label={t('registration')}>
        <select
          id="company-registration"
          className={selectClass}
          disabled={readOnly}
          value={value.registration_policy ?? ''}
          onChange={(e) =>
            onChange({
              ...value,
              registration_policy:
                registrationOptions.find((item) => item === e.target.value) ?? null,
            })
          }
        >
          <option value="">{t('inherit')}</option>
          {registrationOptions.map((item) => (
            <option key={item} value={item}>
              {t(item)}
            </option>
          ))}
        </select>
      </FormFieldShell>
      <FormFieldShell
        id="company-skill-approvals"
        label={t('skills')}
        description={t(skillApprovals === 'verified' ? 'verifiedHint' : 'legacyHint')}
      >
        <select
          id="company-skill-approvals"
          className={selectClass}
          disabled={readOnly}
          value={skillApprovals}
          onChange={(e) =>
            onChange({
              ...value,
              runtime: {
                ...value.runtime,
                skill_approvals: e.target.value === 'verified' ? 'verified' : 'legacy',
              },
            })
          }
        >
          <option value="legacy">{t('keep')}</option>
          <option value="verified">{t('verified')}</option>
        </select>
      </FormFieldShell>
      {(['artifact_write', 'todo'] as const).map((key) => (
        <FormFieldShell
          key={key}
          id={`company-runtime-${key}`}
          label={t(key)}
          description={t('runtimeHint')}
        >
          <select
            id={`company-runtime-${key}`}
            className={selectClass}
            disabled={readOnly}
            value={value.runtime[key]}
            onChange={(e) => {
              const mode = capabilityOptions.find((item) => item === e.target.value)
              if (mode) onChange({ ...value, runtime: { ...value.runtime, [key]: mode } })
            }}
          >
            {capabilityOptions.map((item) => (
              <option key={item} value={item}>
                {t(item)}
              </option>
            ))}
          </select>
        </FormFieldShell>
      ))}
    </>
  )
}
