'use client'
import dressUp from './dress-up.module.css'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Input } from '@/components/ui/input'
import { isTint, mixTint, readTint, type TintMix } from '@/lib/agents/dress-up/tint'
import { cssVariables } from './css-variables'

const TRACK_DEPTH = 0.45
const HUES = Array.from({ length: 13 }, (_, index) =>
  mixTint({ hue: index * 30, depth: TRACK_DEPTH }),
)
const DEPTHS = [0, 0.25, 0.5, 0.75, 1]

interface TintMixerProps {
  id: string
  tint: string
  onTint: (tint: string, sliding: boolean) => void
  onSettled: () => void
}

export function TintMixer({ id, tint, onTint, onSettled }: TintMixerProps) {
  const t = useTranslations('agent.dressUp.mixer')
  const hint = useId()
  const [mix, setMix] = useState(() => readTint(tint))
  const [code, setCode] = useState(tint)
  const [seen, setSeen] = useState(tint)
  if (seen !== tint) {
    setSeen(tint)
    setCode(tint)
    if (mixTint(mix) !== tint) setMix(readTint(tint))
  }
  const wrong = !isTint(code)

  function slide(change: Partial<TintMix>) {
    const next = { ...mix, ...change }
    setMix(next)
    onTint(mixTint(next), true)
  }

  return (
    <div id={id} className={dressUp.mixer}>
      <label>
        <span>{t('hue')}</span>
        <input
          ref={cssVariables({
            '--dress-up-track': HUES.join(','),
            '--dress-up-knob': mixTint({ hue: mix.hue, depth: TRACK_DEPTH }),
          })}
          type="range"
          aria-label={t('hue')}
          min={0}
          max={359}
          value={mix.hue}
          onChange={(event) => slide({ hue: Number(event.target.value) })}
          onPointerUp={onSettled}
          onKeyUp={onSettled}
        />
      </label>
      <label>
        <span>{t('depth')}</span>
        <input
          ref={cssVariables({
            '--dress-up-track': DEPTHS.map((depth) => mixTint({ hue: mix.hue, depth })).join(','),
            '--dress-up-knob': mixTint(mix),
          })}
          type="range"
          aria-label={t('depth')}
          min={0}
          max={100}
          value={Math.round(mix.depth * 100)}
          onChange={(event) => slide({ depth: Number(event.target.value) / 100 })}
          onPointerUp={onSettled}
          onKeyUp={onSettled}
        />
      </label>
      <label>
        <span>{t('code')}</span>
        <Input
          className={dressUp.code}
          spellCheck={false}
          maxLength={7}
          value={code}
          aria-invalid={wrong}
          aria-describedby={wrong ? hint : undefined}
          onChange={(event) => {
            const next = event.target.value.trim().toLowerCase()
            setCode(next)
            if (isTint(next)) onTint(next, false)
          }}
          onBlur={() => setCode(tint)}
        />
      </label>
      {wrong ? (
        <p id={hint} className={dressUp.codeHint}>
          {t('codeHint')}
        </p>
      ) : null}
    </div>
  )
}
