import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Checkbox } from '@/components/ui/checkbox'
import { ROOM_INSTRUCTION_FILE_LIMIT } from '@/lib/ag-ui/room-command-limits'
import type { RoomFileVersion } from '@/lib/types/room-file'

export interface InstructionFiles {
  pins: readonly string[]
  versions?: readonly RoomFileVersion[]
  failed: boolean
}

export function PublishedInstructionFiles({ files }: { files: InstructionFiles }) {
  const t = useTranslations('roomFiles')
  const labels = files.versions?.filter((file) => files.pins.includes(file.id)) ?? []
  if (!labels.length) return null
  return (
    <ul className="mt-3 list-inside list-disc space-y-1 text-sm text-muted-foreground">
      {labels.map((file) => (
        <li key={file.id}>{t('nameVersion', { name: file.name, version: file.version })}</li>
      ))}
    </ul>
  )
}

export function SelectInstructionFiles({
  files,
  selected,
  busy,
  missing,
  onChange,
}: {
  files: InstructionFiles
  selected: readonly string[]
  busy: boolean
  missing: boolean
  onChange: (ids: string[]) => void
}) {
  const t = useTranslations('roomMetadata.pins')
  const tFile = useTranslations('roomFiles')
  return (
    <fieldset className="min-w-0 space-y-2" disabled={busy}>
      <legend className="text-sm font-medium">{t('title')}</legend>
      {files.versions?.length ? (
        <ul className="max-h-48 space-y-2 overflow-y-auto">
          {files.versions.map((file) => {
            const checked = selected.includes(file.id)
            const label = tFile('nameVersion', { name: file.name, version: file.version })
            return (
              <li key={file.id}>
                <label className="flex items-center gap-2 text-sm">
                  <Checkbox
                    checked={checked}
                    disabled={busy || (!checked && selected.length >= ROOM_INSTRUCTION_FILE_LIMIT)}
                    onCheckedChange={(next) =>
                      onChange(
                        next ? [...selected, file.id] : selected.filter((id) => id !== file.id),
                      )
                    }
                  />
                  <span className="min-w-0 break-all">{label}</span>
                </label>
              </li>
            )
          })}
        </ul>
      ) : (
        <p className="text-sm text-muted-foreground">
          {tFile(files.versions ? 'empty' : files.failed ? 'unavailable' : 'loading')}
        </p>
      )}
      {missing && (
        <p role="status" className="text-sm text-muted-foreground">
          {t('changed')}
        </p>
      )}
      {selected.length >= ROOM_INSTRUCTION_FILE_LIMIT && (
        <p role="status" className="text-sm text-muted-foreground">
          {t('limit', { count: ROOM_INSTRUCTION_FILE_LIMIT })}
        </p>
      )}
      <Button type="button" variant="ghost" size="sm" onClick={() => onChange([])}>
        {t('clear')}
      </Button>
    </fieldset>
  )
}
