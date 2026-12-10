import { useTranslations } from 'next-intl'
import { Select, SelectContent, SelectItem, SelectTrigger } from '@/components/ui/select'

const formats = { none: 'noResultFile', text: 'textFile', markdown: 'markdownFile' } as const
export type RoomOutputFormat = keyof typeof formats

export function RoomOutputFormatPicker({
  format,
  disabled,
  onChange,
}: {
  format: RoomOutputFormat
  disabled: boolean
  onChange: (format: RoomOutputFormat) => void
}) {
  const t = useTranslations('roomComposer')
  return (
    <Select<RoomOutputFormat>
      value={format}
      disabled={disabled}
      onValueChange={(next) => {
        if (next) onChange(next)
      }}
    >
      <SelectTrigger size="sm" aria-label={t('resultFormat')}>
        {t(formats[format])}
      </SelectTrigger>
      <SelectContent>
        {(Object.entries(formats) as [RoomOutputFormat, (typeof formats)[RoomOutputFormat]][]).map(
          ([value, label]) => (
            <SelectItem key={value} value={value}>
              {t(label)}
            </SelectItem>
          ),
        )}
      </SelectContent>
    </Select>
  )
}
