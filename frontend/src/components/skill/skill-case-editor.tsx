'use client'
import { skillEvaluationKeys } from '@/lib/hooks/use-skill-evaluations'
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { draftCase, newCase, readyToSave } from './skill-case-draft'
import { CaseFields } from './skill-case-fields'
import { ApiError, apiFetch } from '@/lib/api/client'
import type { JsonValue } from '@/lib/types/json'
import type { SkillEvaluationSet } from '@/lib/types/skill-evaluation'

export function CaseEditor(props: {
  skillId: string
  slug?: string
  set?: SkillEvaluationSet
  proposals?: readonly JsonValue[]
}) {
  const t = useTranslations('skill.intake')
  const [open, setOpen] = useState(false)
  return (
    <div className="mt-2">
      <Button variant="outline" aria-expanded={open} onClick={() => setOpen(!open)}>
        {t(props.proposals ? 'reviewProposal' : props.set ? 'edit' : 'add')}
      </Button>
      {open && <EditCases {...props} close={() => setOpen(false)} />}
    </div>
  )
}

function EditCases({
  skillId,
  proposals,
  set,
  slug,
  close,
}: {
  skillId: string
  proposals?: readonly JsonValue[]
  set?: SkillEvaluationSet
  slug?: string
  close: () => void
}) {
  const t = useTranslations('skill.intake')
  const cache = useQueryClient()
  const [name, setName] = useState(set?.name ?? '')

  const [cases, update] = useState(
    () => (proposals ?? set?.evals)?.map(draftCase) ?? [newCase(slug)],
  )
  const save = useMutation({
    mutationFn: (hide: boolean) =>
      apiFetch('/api/skills/' + skillId + '/evaluations' + (set ? '/' + set.id : ''), {
        method: hide ? 'DELETE' : set ? 'PUT' : 'POST',
        headers: set ? { 'If-Match': '"' + set.id + '"' } : undefined,
        body: hide
          ? undefined
          : JSON.stringify({
              name,
              evals: cases.map((row) => row.source),
              description: set?.description,
            }),
      }),
    onSuccess: async () => {
      await cache.invalidateQueries({ queryKey: skillEvaluationKeys.sets(skillId) })
      close()
    },
  })
  const stale = save.error instanceof ApiError && save.error.status === 412
  return (
    <fieldset
      disabled={save.isPending}
      className="mt-2 grid min-w-0 gap-3 rounded-lg border p-3 text-body"
    >
      <label>
        {t('name')}
        <Input value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      {cases.map((row, i) => (
        <CaseFields
          key={i}
          row={row}
          index={i}
          slug={slug}
          onlyCase={cases.length === 1}
          onChange={(value) => update(cases.map((item, k) => (i === k ? value : item)))}
          onRemove={() => update(cases.filter((_, k) => k !== i))}
        />
      ))}
      <div className="flex flex-wrap gap-2">
        <Button
          variant="outline"
          disabled={cases.length >= 50}
          onClick={() => update([...cases, newCase(slug)])}
        >
          {t('addCase')}
        </Button>
        <Button
          variant="outline"
          disabled={!name.trim() || !cases.length || !cases.every(readyToSave)}
          onClick={() => save.mutate(false)}
        >
          {t('save')}
        </Button>
        {set && (
          <Button variant="outline" onClick={() => save.mutate(true)}>
            {t('hide')}
          </Button>
        )}
      </div>
      {stale ? (
        <>
          <p role="alert">{t('setChanged')}</p>
          <Button
            variant="outline"
            onClick={() => {
              void cache.invalidateQueries({ queryKey: skillEvaluationKeys.sets(skillId) })
              close()
            }}
          >
            {t('reloadSets')}
          </Button>
        </>
      ) : (
        save.isError && <p role="alert">{t('failure')}</p>
      )}
    </fieldset>
  )
}
