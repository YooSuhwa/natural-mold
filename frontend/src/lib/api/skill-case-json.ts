import { LosslessNumber, parse, stringify } from 'lossless-json'

import type { SkillCaseValue, SkillEvaluationSet } from '@/lib/types/skill-evaluation'
import { apiFetchText } from './client'

function readNumber(source: string) {
  const value = Number(source)
  return String(value) === source ? value : new LosslessNumber(source)
}

export function parseCaseJson(text: string): SkillCaseValue {
  return parse(text, null, readNumber) as SkillCaseValue
}

export function stringifyCaseJson(value: unknown, space?: number): string {
  const text = stringify(value, null, space)
  if (text === undefined) throw new TypeError('invalid_case_json')
  return text
}

type Cases = Pick<SkillEvaluationSet, 'evals'>

export async function fetchEvaluationSet(
  path: string,
  options: RequestInit,
): Promise<SkillEvaluationSet> {
  const text = await apiFetchText(path, options)
  const set: SkillEvaluationSet = JSON.parse(text)
  const { evals } = parse(text, null, readNumber) as Cases
  return { ...set, evals }
}

export async function fetchEvaluationSets(
  path: string,
  options: RequestInit,
): Promise<SkillEvaluationSet[]> {
  const text = await apiFetchText(path, options)
  const sets: SkillEvaluationSet[] = JSON.parse(text)
  const cases = parse(text, null, readNumber) as Cases[]
  return sets.map((set, index) => ({ ...set, evals: cases[index].evals }))
}
