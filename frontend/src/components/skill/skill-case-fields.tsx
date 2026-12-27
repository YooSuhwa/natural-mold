import { useId } from 'react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { Textarea } from '@/components/ui/textarea'
import { editCaseText, setNegative, type DraftCase } from '@/lib/skill-case-draft'

export function CaseFields({
  row,
  index,
  slug,
  onlyCase,
  onChange,
  onRemove,
}: {
  readonly row: DraftCase
  readonly index: number
  readonly slug?: string
  readonly onlyCase: boolean
  readonly onChange: (value: DraftCase) => void
  readonly onRemove: () => void
}) {
  const t = useTranslations('skill.intake')
  const id = useId()
  return (
    <fieldset className="grid min-w-0 gap-2 border-t pt-2">
      <legend className="sr-only">
        {t('input')} {index + 1}
      </legend>
      {(['input', 'expected'] as const).map((key) => {
        const field = row[key]
        const inputId = id + key
        return (
          <div key={key}>
            <label htmlFor={inputId}>
              {t(key)}
              {key === 'input' ? ` ${index + 1}` : ''}
            </label>
            <Textarea
              id={inputId}
              value={field.text}
              aria-invalid={field.invalid}
              aria-describedby={field.structured ? inputId + '-format' : undefined}
              onChange={(event) => onChange(editCaseText(row, key, event.target.value))}
            />
            {field.structured && (
              <p
                id={inputId + '-format'}
                className="text-caption"
                role={field.invalid ? 'alert' : undefined}
              >
                {t(field.invalid ? 'caseEditor.invalidJson' : 'caseEditor.structured')}
              </p>
            )}
          </div>
        )
      })}
      <label className="flex min-h-11 items-center gap-2">
        <Checkbox
          checked={row.negative}
          onCheckedChange={(checked) => onChange(setNegative(row, checked, slug))}
        />
        {t('negative')}
      </label>
      <Button
        type="button"
        variant="outline"
        className="min-h-11"
        disabled={onlyCase}
        onClick={onRemove}
      >
        {t('remove')}
      </Button>
    </fieldset>
  )
}
