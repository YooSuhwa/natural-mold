import { isLosslessNumber } from 'lossless-json'

import { parseCaseJson, stringifyCaseJson } from '@/lib/api/skill-case-json'
import type { SkillCaseObject, SkillCaseValue } from '@/lib/types/skill-evaluation'

const fields = {
  input: ['input', 'prompt', 'question'],
  expected: ['expected', 'expected_output', 'ground_truth'],
  expected_skill: ['expected_skill'],
} as const

const limitedFields = [...fields.input, ...fields.expected]

type Field = keyof typeof fields
type EditableValue = {
  readonly text: string
  readonly structured: boolean
  readonly invalid: boolean
}

export type DraftCase = {
  readonly source: SkillCaseObject
  readonly input: EditableValue
  readonly expected: EditableValue
  readonly negative: boolean
}

export function isCaseRecord(value: SkillCaseValue | undefined): value is SkillCaseObject {
  return (
    value !== null && typeof value === 'object' && !Array.isArray(value) && !isLosslessNumber(value)
  )
}

function read(source: SkillCaseObject, key: Field): SkillCaseValue | undefined {
  const nested = isCaseRecord(source.metadata) ? source.metadata : {}
  for (const row of [source, nested]) {
    for (const alias of fields[key]) if (Object.hasOwn(row, alias)) return row[alias]
  }
}

function replace(
  source: SkillCaseObject,
  key: Field,
  value: SkillCaseValue | undefined,
): SkillCaseObject {
  const next = { ...source }
  const nested = isCaseRecord(source.metadata) ? { ...source.metadata } : null
  for (const alias of fields[key]) {
    delete next[alias]
    if (nested) delete nested[alias]
  }
  if (nested) next.metadata = nested
  if (value !== undefined) next[key] = value
  return next
}

function editable(value: SkillCaseValue | undefined): EditableValue {
  const structured = value != null && typeof value !== 'string'
  const text = structured ? stringifyCaseJson(value, 2) : (value ?? '')
  return { text, structured, invalid: false }
}

export function draftCase(value: SkillCaseValue): DraftCase {
  const source = isCaseRecord(value) ? value : { input: String(value) }
  const target = read(source, 'expected_skill')
  return {
    source,
    input: editable(read(source, 'input')),
    expected: editable(read(source, 'expected')),
    negative: target === null || target === '',
  }
}

export function newCase(slug?: string) {
  return draftCase(slug ? { input: '', expected_skill: slug } : { input: '' })
}

function caseType(value: SkillCaseValue | undefined) {
  if (isLosslessNumber(value)) return 'number'
  return Array.isArray(value) ? 'array' : typeof value
}

export function editCaseText(row: DraftCase, key: 'input' | 'expected', text: string): DraftCase {
  const field = { ...row[key], text, invalid: false }
  const original = read(row.source, key)
  let value: SkillCaseValue = text
  if (field.structured) {
    try {
      value = parseCaseJson(text)
      field.invalid =
        value === null ||
        caseType(value) !== caseType(original) ||
        (key === 'input' && (!isCaseRecord(value) || !Object.keys(value).length))
    } catch {
      field.invalid = true
    }
  }
  return {
    ...row,
    [key]: field,
    source: field.invalid ? row.source : replace(row.source, key, value),
  }
}

export function setNegative(row: DraftCase, negative: boolean, slug?: string): DraftCase {
  return {
    ...row,
    negative,
    source: replace(row.source, 'expected_skill', negative ? null : slug || undefined),
  }
}

export function readyToSave(row: DraftCase): boolean {
  return Boolean(row.input.text.trim() && !row.input.invalid && !row.expected.invalid)
}

export function hasOversizedCase(rows: readonly DraftCase[]) {
  const encoder = new TextEncoder()
  const bytes = (value: SkillCaseValue | undefined) =>
    value === undefined ? 0 : encoder.encode(stringifyCaseJson(value)).byteLength
  const hasOversizedField = (source: SkillCaseObject) =>
    limitedFields.some((key) => bytes(source[key]) > 16_384)
  return rows.some(
    ({ source }) =>
      bytes(source) > 32_768 ||
      hasOversizedField(source) ||
      (isCaseRecord(source.metadata) && hasOversizedField(source.metadata)),
  )
}
