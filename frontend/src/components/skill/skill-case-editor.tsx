'use client'
import { skillEvaluationKeys } from '@/lib/hooks/use-skill-evaluations'
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Checkbox } from '@/components/ui/checkbox'
import { Textarea } from '@/components/ui/textarea'
import { ApiError, apiFetch } from '@/lib/api/client'
import type { JsonValue, JsonObject } from '@/lib/types/json'
import type { SkillEvaluationSet } from '@/lib/types/skill-evaluation'

function record(item: JsonValue | undefined): item is JsonObject {
  return !!item && typeof item === 'object' && !Array.isArray(item)
}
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
  const [cases, update] = useState<JsonObject[]>(
    () =>
      (proposals ?? set?.evals)?.map((item) => (record(item) ? item : { input: String(item) })) ?? [
        { input: '', expected_skill: slug ?? '' },
      ],
  )
  const save = useMutation({
    mutationFn: (hide: boolean) =>
      apiFetch('/api/skills/' + skillId + '/evaluations' + (set ? '/' + set.id : ''), {
        method: hide ? 'DELETE' : set ? 'PUT' : 'POST',
        headers: set ? { 'If-Match': '"' + set.id + '"' } : undefined,
        body: hide
          ? undefined
          : JSON.stringify({ name, evals: cases, description: set?.description }),
      }),
    onSuccess: async () => {
      await cache.invalidateQueries({ queryKey: skillEvaluationKeys.sets(skillId) })
      close()
    },
  })
  const stale = save.error instanceof ApiError && save.error.status === 412
  function modify(i: number, patch: JsonObject) {
    update(
      cases.map((v, k) => {
        if (i !== k) return v
        const next = { ...v, ...patch }
        for (const [field, aliases] of Object.entries({
          input: ['prompt', 'question'],
          expected: ['expected_output', 'ground_truth'],
        })) {
          if (field in patch)
            for (const alias of aliases) if (alias in v) next[alias] = patch[field]
        }
        if (record(v.metadata)) {
          const meta = { ...v.metadata }
          for (const field of Object.keys(next)) if (field in meta) meta[field] = next[field]
          next.metadata = meta
        }
        return next
      }),
    )
  }
  return (
    <fieldset
      disabled={save.isPending}
      className="mt-2 grid min-w-0 gap-3 rounded-lg border p-3 text-body"
    >
      <label>
        {t('name')}
        <Input value={name} onChange={(e) => setName(e.target.value)} />
      </label>
      {cases.map((item, i) => {
        const meta = record(item.metadata) ? item.metadata : {}
        const target = 'expected_skill' in item ? item.expected_skill : meta.expected_skill
        return (
          <div key={i} className="grid gap-2 border-t pt-2">
            <label>
              {t('input')} {i + 1}
              <Textarea
                value={String(item.input ?? '')}
                onChange={(e) => modify(i, { input: e.target.value })}
              />
            </label>
            <label>
              {t('expected')}
              <Textarea
                value={String(item.expected ?? '')}
                onChange={(e) => modify(i, { expected: e.target.value })}
              />
            </label>
            <label className="flex min-h-11 items-center gap-2">
              <Checkbox
                checked={target === null || target === ''}
                onCheckedChange={(v) => modify(i, { expected_skill: v ? null : (slug ?? '') })}
              />
              {t('negative')}
            </label>
            <Button
              variant="outline"
              disabled={cases.length === 1}
              onClick={() => update(cases.filter((_, k) => k !== i))}
            >
              {t('remove')}
            </Button>
          </div>
        )
      })}
      <div className="flex flex-wrap gap-2">
        <Button
          variant="outline"
          disabled={cases.length >= 50}
          onClick={() => update([...cases, { input: '', expected_skill: slug ?? '' }])}
        >
          {t('addCase')}
        </Button>
        <Button
          variant="outline"
          disabled={!name.trim() || cases.some((row) => !String(row.input ?? '').trim())}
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
