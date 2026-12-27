'use client'

import { useLayoutEffect, useRef, useState } from 'react'
import { useTranslations } from 'next-intl'

import { useConfirmDialog } from '@/components/shared/confirm-dialog'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { stringifyCaseJson } from '@/lib/skill-case-json'
import { escapeWithin } from '@/lib/display/escape-within'
import { cn } from '@/lib/utils'
import type { SkillEvaluationSet } from '@/lib/types/skill-evaluation'
import { draftCase, newCase } from '@/lib/skill-case-draft'
import { CaseFields } from './skill-case-fields'
import { useEvaluationAlertFocus } from './use-evaluation-alert-focus'
import { useSkillCaseEditor, type EditorProps } from '@/lib/hooks/use-skill-case-editor'

type CaseEditorProps = Omit<EditorProps, 'onClose'> & { readonly onClose?: () => void }

export function CaseEditor(props: CaseEditorProps) {
  const t = useTranslations('skill.intake')
  const [open, setOpen] = useState(false)
  const trigger = useRef<HTMLButtonElement>(null)
  if (props.onClose) return <EditCases key={props.skillId} {...props} onClose={props.onClose} />

  return (
    <div className="mt-2">
      <Button
        ref={trigger}
        type="button"
        variant="outline"
        className="h-auto min-h-11 max-w-full whitespace-normal"
        aria-expanded={open}
        disabled={open}
        onClick={() => setOpen(true)}
      >
        {t(props.proposals ? 'reviewProposal' : props.set ? 'edit' : 'add')}
      </Button>
      {open && (
        <EditCases
          key={props.skillId}
          {...props}
          onClose={() => {
            setOpen(false)
            requestAnimationFrame(() => trigger.current?.focus())
          }}
        />
      )}
    </div>
  )
}

function LatestVersion({
  set,
  onConfirm,
}: {
  readonly set: SkillEvaluationSet
  readonly onConfirm: () => void
}) {
  const t = useTranslations('skill.intake')
  const title = useRef<HTMLHeadingElement>(null)
  useLayoutEffect(() => {
    title.current?.focus()
  }, [])
  return (
    <section
      className="min-w-0 space-y-3 rounded-lg bg-muted/40 p-3 wrap-anywhere"
      aria-label={t('caseEditor.latest')}
    >
      <h4 ref={title} tabIndex={-1} className="text-heading">
        {t('caseEditor.latest')}
      </h4>
      <p>{t('caseEditor.compare')}</p>
      <strong>{set.name}</strong>
      {set.description && <p>{set.description}</p>}
      {set.evals.map((value, index) => {
        const row = draftCase(value)
        return (
          <div key={index} className="space-y-1 border-t pt-2 whitespace-pre-wrap">
            <p className="text-caption">
              {t('input')} {index + 1}
            </p>
            <p>{row.input.text}</p>
            {row.expected.text && (
              <>
                <p className="text-caption">{t('expected')}</p>
                <p>{row.expected.text}</p>
              </>
            )}
            {row.negative && <p>{t('negative')}</p>}
            <details>
              <summary className="min-h-11 cursor-pointer">{t('caseEditor.details')}</summary>
              <pre className="text-caption whitespace-pre-wrap">{stringifyCaseJson(value, 2)}</pre>
            </details>
          </div>
        )
      })}
      <Button
        type="button"
        variant="outline"
        className="h-auto min-h-11 max-w-full whitespace-normal"
        onClick={onConfirm}
      >
        {t('caseEditor.confirmLatest')}
      </Button>
    </section>
  )
}

const refreshErrors = {
  saved: 'caseEditor.savedRefreshFailed',
  hidden: 'caseEditor.hiddenRefreshFailed',
  revision: 'caseEditor.refreshFailed',
  access: 'caseEditor.accessFailed',
} as const

function EditCases(props: EditorProps) {
  const t = useTranslations('skill.intake')
  const agent = useTranslations('skill.detailDialog.evaluation.agent')
  const { ask, dialog } = useConfirmDialog(props.skillId)
  const {
    base,
    draft,
    edit,
    dirty,
    canSave,
    canHide,
    hiding,
    activity,
    state,
    submit,
    close,
    acceptLatest,
  } = useSkillCaseEditor(props)
  const name = useRef<HTMLInputElement>(null)
  const [composing, setComposing] = useState(false)
  useLayoutEffect(() => {
    name.current?.focus()
  }, [])
  const rows = draft.rows
  const reviewing = state.kind === 'review'
  const refresh = state.kind === 'reload' ? state : null
  const creating = state.kind === 'create'
  const problem = creating || state.kind === 'editing' ? state.problem : undefined
  const saveButton = useRef<HTMLButtonElement>(null)
  const hideButton = useRef<HTMLButtonElement>(null)
  const alert = useEvaluationAlertFocus(
    activity ? null : problem,
    problem === 'hideFailed' ? hideButton : saveButton,
  )

  async function requestClose() {
    if (!dirty || (await ask(t('caseEditor.discard')))) close()
  }
  async function requestHide() {
    if (await ask(t(dirty ? 'caseEditor.hideDiscard' : 'caseEditor.hide'), t('hide'))) {
      await submit('hide')
    }
  }

  return (
    <div
      className="mt-2 grid min-w-0 gap-3 rounded-lg border p-3 text-body"
      onCompositionStart={() => setComposing(true)}
      onCompositionEnd={() => setComposing(false)}
      {...escapeWithin(dialog || composing ? undefined : requestClose)}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-heading">{t('caseEditor.draft')}</h3>
        <Button type="button" variant="ghost" className="min-h-11" onClick={requestClose}>
          {t('caseEditor.close')}
        </Button>
      </div>
      {activity && (
        <p role="status">
          {activity === 'checking' ? agent('reviewAccess') : t(`caseEditor.${activity}`)}
        </p>
      )}
      {refresh && !activity && (
        <div className="space-y-2">
          <p role="alert">
            {refresh.failed
              ? t(refreshErrors[refresh.request.kind])
              : t(
                  refresh.request.kind === 'revision' && refresh.request.code === 'version_required'
                    ? 'caseEditor.versionRequired'
                    : 'setChanged',
                )}
          </p>
          <Button
            type="button"
            variant="outline"
            className="h-auto min-h-11 max-w-full whitespace-normal"
            onClick={() => submit('reload')}
          >
            {t(refresh.failed ? 'caseEditor.retry' : 'reloadSets')}
          </Button>
        </div>
      )}
      {!activity && problem && (
        <p
          ref={alert}
          tabIndex={-1}
          role="alert"
          className="rounded-sm text-status-danger-text focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-hidden"
        >
          {t(`caseEditor.${problem}`)}
        </p>
      )}
      {creating && !activity && <p role="status">{t('caseEditor.hidden')}</p>}
      {!activity && state.kind === 'changed' && (
        <p role="status">{t('caseEditor.changedDuringSave')}</p>
      )}
      <div className={cn('grid min-w-0 items-start gap-3', reviewing && 'lg:grid-cols-2')}>
        <fieldset disabled={hiding} className="grid min-w-0 gap-3">
          <label>
            {t('name')}
            <Input
              ref={name}
              value={draft.name}
              className="min-h-11"
              maxLength={160}
              onChange={(e) => edit({ name: e.target.value })}
            />
          </label>
          {rows.map((row, i) => (
            <CaseFields
              key={i}
              row={row}
              index={i}
              slug={props.slug}
              onlyCase={rows.length === 1}
              onChange={(value) => edit({ rows: rows.map((item, k) => (i === k ? value : item)) })}
              onRemove={() => edit({ rows: rows.filter((_, k) => k !== i) })}
            />
          ))}
          <div className="flex min-w-0 flex-wrap gap-2">
            <Button
              type="button"
              variant="outline"
              className="min-h-11"
              disabled={rows.length >= 50}
              onClick={() => edit({ rows: [...rows, newCase(props.slug)] })}
            >
              {t('addCase')}
            </Button>
            <Button
              type="button"
              variant="outline"
              className="h-auto min-h-11 max-w-full whitespace-normal"
              ref={saveButton}
              disabled={!canSave}
              onClick={() => submit('save')}
            >
              {t(creating ? 'caseEditor.createFromDraft' : 'save')}
            </Button>
          </div>
        </fieldset>
        {reviewing && (
          <LatestVersion
            set={state.latest}
            onConfirm={() => {
              acceptLatest()
              name.current?.focus()
            }}
          />
        )}
      </div>
      {base && !creating && (
        <div className="border-t pt-2">
          <Button
            type="button"
            variant="ghost"
            ref={hideButton}
            disabled={!canHide}
            className="h-auto min-h-11 max-w-full whitespace-normal"
            onClick={requestHide}
          >
            {t('hide')}
          </Button>
        </div>
      )}
      {dialog}
    </div>
  )
}
