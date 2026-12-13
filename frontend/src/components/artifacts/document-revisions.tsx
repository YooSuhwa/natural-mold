'use client'

import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ArtifactPreview } from '@/components/chat/artifacts/artifact-preview'
import { useDocumentRevisions } from '@/lib/hooks/use-document-revisions'
import { resolveImageUrl } from '@/lib/utils'
import type { ArtifactSummary } from '@/lib/types'

export function DocumentRevisions({
  current,
  pin,
  setPin,
  onSaved,
}: {
  current: ArtifactSummary
  pin: string
  setPin: (id: string) => void
  onSaved: (id: string) => void
}) {
  const t = useTranslations('artifacts.revision')
  const {
    edit,
    setEdit,
    before,
    setBefore,
    fields,
    fieldPath,
    setFieldPath,
    value,
    setValue,
    proposal,
    versions,
    old,
    selected,
    action,
  } = useDocumentRevisions(current, pin, setPin, onSaved)
  const isOld = selected.version_id !== current.version_id
  const canEdit = current.extension === 'docx' || current.mime_type.startsWith('text/')
  return (
    <>
      {versions.data?.items.length && !versions.isError ? (
        <div className="mb-4 flex flex-col gap-2 border-b border-border pb-3">
          <div className="flex flex-wrap items-center gap-2">
            <select
              className="h-8 rounded-md border border-border bg-background px-2 text-sm"
              aria-label={t('version')}
              disabled={!!proposal || action.isPending}
              value={selected.version_id}
              onChange={(e) => {
                setPin(e.target.value)
                setEdit(false)
                setFieldPath('')
                setBefore('')
                setValue('')
                action.reset()
              }}
            >
              {versions.data.items.map((v) => (
                <option key={v.version_id} value={v.version_id}>
                  {t('number', { number: v.version_number })}
                </option>
              ))}
            </select>
            {!proposal ? (
              <>
                <Button
                  size="sm"
                  variant="outline"
                  disabled={action.isPending}
                  onClick={() => action.mutate('copy')}
                >
                  {t('copy')}
                </Button>
                {isOld ? (
                  <Button
                    size="sm"
                    disabled={action.isPending}
                    onClick={() => action.mutate('restore')}
                  >
                    {t('restore')}
                  </Button>
                ) : canEdit ? (
                  <Button size="sm" variant="outline" onClick={() => setEdit(!edit)}>
                    {t('edit')}
                  </Button>
                ) : null}
              </>
            ) : null}
          </div>
          {edit && !proposal ? (
            <>
              {fields.data?.items.length ? (
                <select
                  className="h-9 max-w-full rounded-md border border-border bg-background px-2 text-sm"
                  aria-label={t('field')}
                  value={fieldPath}
                  disabled={action.isPending}
                  onChange={(event) => {
                    const path = event.target.value
                    setFieldPath(path)
                    setBefore(fields.data.items.find((item) => item.path === path)?.value ?? '')
                    setValue('')
                    action.reset()
                  }}
                >
                  <option value="">{t('field')}</option>
                  {fields.data.items.map((field, index) => (
                    <option value={field.path} key={field.path}>
                      {index + 1} · {field.value.slice(0, 90)}
                    </option>
                  ))}
                </select>
              ) : fields.isError ? (
                <p className="text-sm">{t('copyOnly')}</p>
              ) : null}
              <Input
                disabled={action.isPending || !!fieldPath}
                placeholder={t('before')}
                aria-label={t('before')}
                value={before}
                onChange={(e) => setBefore(e.target.value)}
              />
              <Input
                disabled={action.isPending}
                placeholder={t('after')}
                aria-label={t('after')}
                value={value}
                onChange={(e) => setValue(e.target.value)}
              />
              <Button
                size="sm"
                disabled={!before || before === value || action.isPending || fields.isError}
                onClick={() => action.mutate('edit')}
              >
                {t('review')}
              </Button>
            </>
          ) : null}
          {proposal ? (
            <div className="moldy-muted-panel flex flex-wrap items-center gap-2 p-3 text-sm">
              <strong>{t(proposal.mode)}</strong>
              {proposal.mode === 'edit' ? (
                <span className="break-all">
                  <del>{before}</del> → <ins>{value}</ins>
                </span>
              ) : null}
              {proposal.validation?.preserved_fields !== undefined ? (
                <span>{t('preserved', { count: proposal.validation.preserved_fields })}</span>
              ) : null}
              <a
                className="underline"
                download={current.display_name}
                href={resolveImageUrl(proposal.preview_url) ?? undefined}
              >
                {t('inspect')}
              </a>
              <Button
                size="sm"
                disabled={action.isPending}
                onClick={() => action.mutate('confirm')}
              >
                {t('confirm')}
              </Button>
              <Button
                size="sm"
                variant="ghost"
                disabled={action.isPending}
                onClick={() => action.mutate('cancel')}
              >
                {t('cancel')}
              </Button>
            </div>
          ) : null}
          {action.isError ? (
            <p role="alert" className="text-sm text-destructive">
              {t('error')}
            </p>
          ) : null}
        </div>
      ) : null}
      <ArtifactPreview key={selected.version_id} artifact={pin && !old ? null : selected} />
    </>
  )
}
