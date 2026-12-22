'use client'
import dressUp from './dress-up.module.css'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'
import { PipetteIcon } from 'lucide-react'
import { appearanceOptions, tints, type Appearance } from '@moldy/moldy-character/appearance'
import { IconButton } from '@/components/shared/icon-button'
import { useDressUpNames } from '@/lib/agents/dress-up/use-names'
import { Choice, Choices } from './choices'
import { cssVariables } from './css-variables'
import { TintMixer } from './tint-mixer'

interface BodyPickerProps {
  look: Appearance
  tint: string
  onTint: (tint: string, sliding: boolean) => void
  onTintSettled: () => void
  onShape: (shape: Appearance['shape']) => void
}

export function BodyPicker({ look, tint, onTint, onTintSettled, onShape }: BodyPickerProps) {
  const t = useTranslations('agent.dressUp')
  const names = useDressUpNames()
  const current = look.tint.toLowerCase()
  const preset = tints.some((color) => color === current)
  const [mixing, setMixing] = useState(false)
  const mixer = useId()
  return (
    <>
      <div>
        <p className={dressUp.heading}>
          {t('tint')}
          <span>{names.tint(current)}</span>
        </p>
        <div className={dressUp.swatches}>
          <Choices label={t('tint')} className={dressUp.unboxed}>
            {tints.map((color, index) => (
              <Choice
                key={color}
                part="tint"
                id={color}
                tint={color}
                label={names.tint(color)}
                selected={current === color}
                reachable={preset ? current === color : index === 0}
                onPick={() => onTint(color, false)}
              />
            ))}
          </Choices>
          <IconButton
            ref={cssVariables({ '--dress-up-swatch': preset ? 'transparent' : current })}
            label={t('mixer.open')}
            className={dressUp.mixerToggle}
            aria-expanded={mixing}
            aria-controls={mixer}
            data-on={preset ? undefined : ''}
            onClick={() => setMixing((open) => !open)}
          >
            <span className={dressUp.mixerFace}>
              <PipetteIcon />
            </span>
          </IconButton>
        </div>
        {mixing ? (
          <TintMixer id={mixer} tint={current} onTint={onTint} onSettled={onTintSettled} />
        ) : null}
      </div>
      <div>
        <p className={dressUp.heading}>{t('shape')}</p>
        <Choices label={t('shape')} className={dressUp.choices}>
          {appearanceOptions.shape.map((shape) => (
            <Choice
              key={shape}
              part="shape"
              id={shape}
              tint={tint}
              label={names.shape(shape)}
              selected={look.shape === shape}
              onPick={() => onShape(shape)}
            />
          ))}
        </Choices>
      </div>
    </>
  )
}
