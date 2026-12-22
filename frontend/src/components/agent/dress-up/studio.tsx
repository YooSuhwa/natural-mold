'use client'
import dressUp from './dress-up.module.css'

import {
  useEffect,
  useId,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  type RefObject,
} from 'react'
import { useTranslations } from 'next-intl'
import { Tabs as TabsPrimitive } from '@base-ui/react/tabs'
import { DicesIcon, Loader2Icon, Redo2Icon, RotateCcwIcon, Undo2Icon } from 'lucide-react'
import { sameAppearance, type Appearance, type ItemSlot } from '@moldy/moldy-character/appearance'
import type { DressUpStage } from '@moldy/moldy-character/dress-up'
import { DialogShell } from '@/components/shared/dialog-shell'
import { IconButton } from '@/components/shared/icon-button'
import { Button } from '@/components/ui/button'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { supportsWebGL } from '@/lib/agents/avatar-capture'
import { moveHistory, startHistory } from '@/lib/agents/dress-up/history'
import { DRESS_UP_PARTS, randomOutfit, wear, type DressUpPart } from '@/lib/agents/dress-up/outfit'
import { useDressUpNames } from '@/lib/agents/dress-up/use-names'
import { BodyPicker } from './body-picker'
import { shadeVariables } from './css-variables'
import { ItemPicker } from './item-picker'
import { PartPicture, usePortrait } from './picture'
import { StageArea } from './stage-area'
import { useSettled } from './use-settled'
import { useTintShades } from './use-tint-shades'

const CHEER_MS = 900
const NOTICE_MS = 6_000
const TINT_SETTLE_MS = 160
const PORTRAIT_SETTLE_MS = 240

export interface DressUpWords {
  title: string
  save: string
  note: string
}

export interface StudioProps {
  agentId: string
  look: Appearance
  basic: Appearance
  words: DressUpWords
  start: DressUpPart
  saveUnchanged: boolean
  photoFollows: boolean
  firstTab: RefObject<HTMLButtonElement | null>
  onDraft: (state: { changed: boolean; saving: boolean }) => void
  onSave: (look: Appearance, cheer: () => Promise<void>) => Promise<string | null>
  onCancel: () => void
  onSaved: () => void
}

function ProfilePhoto({ look, note }: { look: Appearance; note: string }) {
  const t = useTranslations('agent.dressUp')
  const url = usePortrait(useSettled(look, PORTRAIT_SETTLE_MS))
  if (url === null) return <span />
  return (
    <div className={dressUp.photo}>
      <span className={dressUp.photoFace}>
        {url ? (
          // eslint-disable-next-line @next/next/no-img-element
          <img key={url} src={url} alt={t('photoAlt')} />
        ) : null}
      </span>
      <p>
        <b>{t('photo')}</b>
        <span>{note}</span>
      </p>
    </div>
  )
}

export function Studio({
  agentId,
  look: before,
  basic,
  words,
  start,
  saveUnchanged,
  photoFollows,
  firstTab,
  onDraft,
  onSave,
  onCancel,
  onSaved,
}: StudioProps) {
  const t = useTranslations('agent.dressUp')
  const names = useDressUpNames()
  const [history, move] = useReducer(moveHistory, before, startHistory)
  const { now, manner } = history
  const [part, setPart] = useState(start)
  const [stage, setStage] = useState<DressUpStage | null>(null)
  const [available, setAvailable] = useState(supportsWebGL)
  const [notice, setNotice] = useState<string | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const problemId = useId()
  const root = useRef<HTMLDivElement>(null)
  const saveButton = useRef<HTMLButtonElement>(null)
  const shades = useTintShades(now.tint)
  const tint = useSettled(now.tint, TINT_SETTLE_MS)
  const changed = !sameAppearance(now, before)

  useLayoutEffect(() => shadeVariables(shades)(root.current), [shades])
  useEffect(() => onDraft({ changed, saving }), [onDraft, changed, saving])
  useEffect(() => {
    if (!notice) return
    const timer = setTimeout(() => setNotice(null), NOTICE_MS)
    return () => clearTimeout(timer)
  }, [notice])

  useEffect(() => {
    if (problem && document.activeElement === document.body) saveButton.current?.focus()
  }, [problem])

  useEffect(() => {
    const host = root.current
    if (!host || saving) return
    const rewindByKey = (event: KeyboardEvent) => {
      if (!(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'z') return
      if (event.target instanceof HTMLInputElement && event.target.type !== 'range') return
      event.preventDefault()
      setNotice(null)
      setProblem(null)
      move({ type: event.shiftKey ? 'redo' : 'undo' })
    }
    host.addEventListener('keydown', rewindByKey)
    return () => host.removeEventListener('keydown', rewindByKey)
  }, [saving])

  function change(look: Appearance, how: 'pick' | 'swirl' | 'slide' = 'pick') {
    setNotice(null)
    setProblem(null)
    move({ type: 'change', look, manner: how })
  }
  function rewind(type: 'undo' | 'redo') {
    setNotice(null)
    setProblem(null)
    move({ type })
  }
  function pickItem(slot: ItemSlot, id: string) {
    const { look, removed } = wear(now, slot, id)
    change(look)
    if (!removed.length) return
    const items = removed.map((item) => names.item(item.slot, item.id)).join(', ')
    setNotice(t('removed', { items }))
  }
  async function cheer() {
    if (!stage || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    stage.face()
    stage.cheer()
    await new Promise((resolve) => setTimeout(resolve, CHEER_MS))
  }
  async function save() {
    setNotice(null)
    setProblem(null)
    setSaving(true)
    const failure = await onSave(now, cheer)
    setSaving(false)
    if (failure) setProblem(failure)
    else onSaved()
  }

  const tabs = useMemo(
    () => DRESS_UP_PARTS.map((id) => ({ id, name: names.part(id), worn: names.worn(id, now) })),
    [names, now],
  )

  return (
    <div ref={root} className={dressUp.studio}>
      <DialogShell.Header title={words.title} className={dressUp.header} />
      <div className={dressUp.stage}>
        <StageArea
          agentId={agentId}
          look={now}
          manner={manner}
          view={part}
          shades={shades}
          available={available}
          stage={stage}
          onStage={setStage}
          onUnavailable={() => setAvailable(false)}
        />
        <div className={dressUp.noticeArea} aria-live="polite">
          {notice ? (
            <div key={history.past.length} className={dressUp.notice}>
              <span>{notice}</span>
              <button type="button" onClick={() => rewind('undo')}>
                {t('undo')}
              </button>
            </div>
          ) : null}
        </div>
        <div className={dressUp.tools} role="group" aria-label={t('tools')}>
          <span>
            <IconButton
              label={t('undo')}
              size="icon-lg"
              disabled={!history.past.length || saving}
              onClick={() => rewind('undo')}
            >
              <Undo2Icon />
            </IconButton>
            <IconButton
              label={t('redo')}
              size="icon-lg"
              disabled={!history.future.length || saving}
              onClick={() => rewind('redo')}
            >
              <Redo2Icon />
            </IconButton>
          </span>
          <span>
            <Button
              type="button"
              variant="ghost"
              size="lg"
              disabled={saving}
              onClick={() => change(randomOutfit(now), 'swirl')}
            >
              <DicesIcon aria-hidden />
              {t('random')}
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="lg"
              disabled={saving || sameAppearance(now, basic)}
              onClick={() => change(basic, 'swirl')}
            >
              <RotateCcwIcon aria-hidden />
              {t('basic')}
            </Button>
          </span>
        </div>
      </div>

      <Tabs
        className={dressUp.panel}
        value={part}
        onValueChange={(value) => setPart(value as DressUpPart)}
      >
        <TabsList activateOnFocus className={dressUp.tabs} aria-label={t('picker')}>
          {tabs.map(({ id, name, worn }) => (
            <TabsTrigger
              key={id}
              ref={id === start ? firstTab : undefined}
              value={id}
              className={dressUp.tab}
              aria-label={t('part', { part: name, item: worn })}
            >
              <PartPicture part={id} id={now[id]} tint={tint} />
              <span>{name}</span>
            </TabsTrigger>
          ))}
          <TabsPrimitive.Indicator className={dressUp.tabMark} />
        </TabsList>
        {tabs.map(({ id }) => (
          <TabsContent
            key={id}
            value={id}
            tabIndex={-1}
            className={dressUp.scroll}
            data-dress-up-scroll
          >
            <fieldset disabled={saving} className={dressUp.page}>
              {id === 'shape' ? (
                <BodyPicker
                  look={now}
                  tint={tint}
                  onTint={(color, sliding) =>
                    change({ ...now, tint: color }, sliding ? 'slide' : 'pick')
                  }
                  onTintSettled={() => move({ type: 'settle' })}
                  onShape={(shape) => change({ ...now, shape })}
                />
              ) : (
                <ItemPicker
                  slot={id}
                  look={now}
                  tint={tint}
                  onPick={(item) => pickItem(id, item)}
                />
              )}
            </fieldset>
          </TabsContent>
        ))}
        <div className={dressUp.footer}>
          {problem ? (
            <p id={problemId} role="alert" className={dressUp.problem}>
              {problem}
            </p>
          ) : null}
          {photoFollows ? (
            <ProfilePhoto look={now} note={words.note} />
          ) : (
            <p className={dressUp.footNote}>{words.note}</p>
          )}
          <div className={dressUp.actions}>
            <Button type="button" variant="ghost" size="lg" disabled={saving} onClick={onCancel}>
              {t('cancel')}
            </Button>
            <Button
              ref={saveButton}
              type="button"
              size="lg"
              disabled={saving || (!changed && !saveUnchanged)}
              aria-busy={saving}
              aria-describedby={problem ? problemId : undefined}
              onClick={() => void save()}
            >
              {saving ? <Loader2Icon className="animate-spin" aria-hidden /> : null}
              {saving ? t('saving') : words.save}
            </Button>
          </div>
        </div>
      </Tabs>
    </div>
  )
}
