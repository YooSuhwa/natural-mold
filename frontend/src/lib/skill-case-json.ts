import { LosslessNumber, parse, stringify } from 'lossless-json'

import type { SkillCaseValue } from '@/lib/types/skill-evaluation'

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
