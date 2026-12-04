import { FileTextIcon } from 'lucide-react'
import { useTranslations } from 'next-intl'

import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import { RoomParticipantAvatar } from './room-author-avatar'
import { selectionKey, type Option } from './room-composer-types'

interface RoomComposerPickerProps {
  roomId: string
  listId: string
  options: readonly Option[]
  active: number
  onActive: (index: number) => void
  onPick: (option: Option) => void
}

export function RoomComposerPicker({
  roomId,
  listId,
  options,
  active,
  onActive,
  onPick,
}: RoomComposerPickerProps) {
  const t = useTranslations('roomComposer')
  const firstFile = options.findIndex((opt) => opt.kind === 'file')
  return (
    <div className="max-h-52 overflow-y-auto rounded-lg border border-border bg-popover p-1">
      <ul role="listbox" aria-label={t('options')} id={listId}>
        {options.map((option, index) => (
          <li key={selectionKey(option)} role="presentation">
            {(index === firstFile || (index === 0 && firstFile !== 0)) && (
              <div
                aria-hidden="true"
                className="px-2 py-1 text-xs font-medium text-muted-foreground"
              >
                {t(option.kind === 'file' ? 'files' : 'people')}
              </div>
            )}
            <Button
              type="button"
              role="option"
              variant="ghost"
              id={`${listId}-${index}`}
              tabIndex={-1}
              aria-selected={index === active}
              aria-disabled={!!option.disabled}
              data-moldy-participant-id={option.kind === 'file' ? undefined : option.id}
              data-moldy-file-option-id={option.kind === 'file' ? option.id : undefined}
              className={cn(
                'h-auto w-full justify-start gap-2 whitespace-normal px-2 py-1.5 text-left',
                index === active && 'bg-accent',
                option.disabled && 'text-muted-foreground',
              )}
              onMouseEnter={() => onActive(index)}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => onPick(option)}
            >
              {option.kind === 'file' ? (
                <FileTextIcon className="size-5" aria-hidden="true" />
              ) : (
                <RoomParticipantAvatar
                  roomId={roomId}
                  participantId={option.id}
                  kind={option.kind}
                  label={option.label}
                  avatarRef={option.avatarUrl}
                  avatarInitials={option.avatarInitials}
                  avatarColor={option.avatarColor}
                />
              )}
              <span className="flex min-w-0 flex-1 flex-col gap-0.5">
                <span className="break-words">{option.label}</span>
                {option.disabled && (
                  <span className="text-xs font-normal">{t(option.disabled)}</span>
                )}
              </span>
              <span className="shrink-0 text-xs text-muted-foreground">{t(option.kind)}</span>
            </Button>
          </li>
        ))}
      </ul>
      {options.length === 0 && (
        <p role="status" className="px-2 py-1 text-sm text-muted-foreground">
          {t('empty')}
        </p>
      )}
    </div>
  )
}
