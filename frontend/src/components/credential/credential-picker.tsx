'use client'

import { useMemo } from 'react'
import { useTranslations } from 'next-intl'

import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { useCompanySharedCredentials, useCredentials } from '@/lib/hooks/use-credentials'
import { StatusChip } from '@/components/shared/status-chip'

interface CredentialPickerProps {
  definitionKeys?: string[]
  value?: string | null
  onChange: (id: string | null) => void
  disabled?: boolean
  ariaLabel?: string
  placeholder?: string
  clearable?: boolean
  includeCompany?: boolean
}

export function CredentialPicker({
  definitionKeys,
  value,
  onChange,
  disabled,
  ariaLabel,
  placeholder,
  clearable = true,
  includeCompany = false,
}: CredentialPickerProps) {
  const t = useTranslations('credentials.picker')
  const { data: credentials, isLoading } = useCredentials()
  const { data: companyKeys } = useCompanySharedCredentials(includeCompany)
  const placeholderText = placeholder ?? t('placeholder')

  const filtered = useMemo(() => {
    if (!credentials) return []
    if (!definitionKeys?.length) return credentials
    return credentials.filter((c) => definitionKeys.includes(c.definition_key))
  }, [credentials, definitionKeys])
  const company = useMemo(() => {
    if (!includeCompany || !companyKeys) return []
    if (!definitionKeys?.length) return companyKeys
    return companyKeys.filter((c) => definitionKeys.includes(c.definition_key))
  }, [includeCompany, companyKeys, definitionKeys])

  return (
    <Select
      value={value ?? '__none__'}
      onValueChange={(v) => onChange(v === '__none__' ? null : v)}
      disabled={disabled || isLoading}
    >
      <SelectTrigger aria-label={ariaLabel} className="w-full min-h-9 pointer-coarse:min-h-11">
        <SelectValue placeholder={placeholderText}>
          {(selected) => {
            if (!selected || selected === '__none__') return placeholderText
            const match =
              filtered.find((c) => c.id === selected) ?? company.find((c) => c.id === selected)
            return match ? match.name : placeholderText
          }}
        </SelectValue>
      </SelectTrigger>
      <SelectContent>
        {clearable && <SelectItem value="__none__">{t('none')}</SelectItem>}
        {company.length ? (
          <>
            <SelectGroup>
              <SelectLabel>{t('ownGroup')}</SelectLabel>
              {filtered.map((c) => (
                <SelectItem key={c.id} value={c.id}>
                  <span className="flex items-center gap-2">
                    <span>{c.name}</span>
                    <StatusChip variant={c.status} className="ml-1" />
                  </span>
                </SelectItem>
              ))}
            </SelectGroup>
            <SelectGroup>
              <SelectLabel>{t('companyGroup')}</SelectLabel>
              {company.map((c) => (
                <SelectItem key={c.id} value={c.id}>
                  {c.name}
                </SelectItem>
              ))}
            </SelectGroup>
          </>
        ) : (
          filtered.map((c) => (
            <SelectItem key={c.id} value={c.id}>
              <span className="flex items-center gap-2">
                <span>{c.name}</span>
                <StatusChip variant={c.status} className="ml-1" />
              </span>
            </SelectItem>
          ))
        )}
      </SelectContent>
    </Select>
  )
}
