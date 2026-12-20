'use client'

import type { ReactNode } from 'react'
import { useTranslations } from 'next-intl'
import { ShuffleIcon, Undo2Icon } from 'lucide-react'
import {
  appearanceOptions,
  randomAppearance,
  selectableOptions,
  tints,
  type Appearance,
} from '@moldy/moldy-character/appearance'
import { Button } from '@/components/ui/button'

export type AppearanceSlot = keyof typeof appearanceOptions
export const APPEARANCE_SLOTS: AppearanceSlot[] = ['shape', 'top', 'head', 'face', 'neck', 'hand']
const SELECT_CLASS = 'h-9 w-full rounded-md border border-input bg-background px-3 text-sm'

export function sameAppearance(a: Appearance | null, b: Appearance | null) {
  if (!a || !b) return a === b
  return (
    a.tint.toLowerCase() === b.tint.toLowerCase() &&
    APPEARANCE_SLOTS.every((slot) => a[slot] === b[slot])
  )
}

interface AppearanceEditorPanelProps {
  appearance: Appearance
  onChange: (next: Appearance | null) => void
  disabled?: boolean
  resetLabel?: string
  /** Extra buttons placed before Random and Reset, such as a new suggestion. */
  actions?: ReactNode
  /** Show the Random and Reset row above the fields instead of below them. */
  actionsFirst?: boolean
}

export function AppearanceEditorPanel({
  appearance,
  onChange,
  disabled = false,
  resetLabel,
  actions,
  actionsFirst = false,
}: AppearanceEditorPanelProps) {
  const t = useTranslations('agent.settings.appearance')
  const actionRow = (
    <div className="flex flex-wrap gap-2">
      {actions}
      <Button type="button" variant="ghost" size="sm" onClick={() => onChange(randomAppearance())}>
        <ShuffleIcon className="size-4" />
        {t('random')}
      </Button>
      <Button type="button" variant="ghost" size="sm" onClick={() => onChange(null)}>
        <Undo2Icon className="size-4" />
        {resetLabel ?? t('reset')}
      </Button>
    </div>
  )
  return (
    <fieldset className="flex flex-col gap-4" disabled={disabled}>
      <legend className="sr-only">{t('wardrobe')}</legend>
      {actionsFirst ? actionRow : null}
      <div className="flex flex-col gap-2" role="group" aria-label={t('presets')}>
        <div className="flex items-center justify-between gap-2 text-xs font-medium">
          <label className="flex items-center gap-2">
            {t('tint')}
            <input
              type="color"
              aria-label={t('tint')}
              className="h-8 w-10 cursor-pointer rounded-md border border-input bg-background"
              value={appearance.tint}
              onChange={(event) => onChange({ ...appearance, tint: event.target.value })}
            />
          </label>
          <span className="font-mono text-muted-foreground">{appearance.tint.toUpperCase()}</span>
        </div>
        <div className="flex flex-wrap gap-2">
          {tints.map((color) => (
            <button
              type="button"
              key={color}
              ref={(node) => node?.style.setProperty('--appearance-swatch', color)}
              className="agent-appearance-swatch size-7 rounded-full border border-border aria-pressed:ring-2 aria-pressed:ring-ring aria-pressed:ring-offset-2"
              aria-label={t('chooseTint', { color: t(`tintNames.${color.slice(1)}`) })}
              aria-pressed={appearance.tint.toLowerCase() === color.toLowerCase()}
              onClick={() => onChange({ ...appearance, tint: color })}
            />
          ))}
        </div>
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        {APPEARANCE_SLOTS.map((slot) => (
          <label key={slot} className="flex flex-col gap-1 text-xs font-medium">
            {t(`fields.${slot}`)}
            <select
              className={SELECT_CLASS}
              value={appearance[slot]}
              onChange={(event) => onChange({ ...appearance, [slot]: event.target.value })}
            >
              {selectableOptions(slot, appearance[slot], appearance).map((option) => (
                <option key={option} value={option}>
                  {t(`items.${slot}.${option}`)}
                </option>
              ))}
            </select>
          </label>
        ))}
      </div>
      {actionsFirst ? null : actionRow}
    </fieldset>
  )
}
