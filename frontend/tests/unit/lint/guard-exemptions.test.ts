import { describe, expect, it } from 'vitest'

import { findE2eHygieneIssues } from '../../../scripts/check-e2e-hygiene.mjs'
import { findTypeSafetyIssues } from '../../../scripts/check-type-safety.mjs'

const EXPECT_ERROR = '@ts-' + 'expect-error'
const TS_IGNORE = '@ts-' + 'ignore'

function suppressionRules(source: string, filePath: string): string[] {
  return findTypeSafetyIssues(source, filePath)
    .filter((issue) => issue.rule === 'ts-suppression-comment')
    .map((issue) => issue.rule)
}

describe('type-safety guard: test-file expect-error exemption', () => {
  const reasoned = `// ${EXPECT_ERROR} - SSR 환경 시뮬레이션을 위해 window를 제거한다.\nexport const x = 1\n`

  it('allows a reasoned expect-error in *.test.ts and __tests__/ files', () => {
    expect(suppressionRules(reasoned, 'src/lib/chat/__tests__/foo.test.ts')).toEqual([])
    expect(suppressionRules(reasoned, 'tests/unit/foo.spec.tsx')).toEqual([])
    expect(suppressionRules(reasoned, 'src/lib/chat/__tests__/helpers.ts')).toEqual([])
  })

  it('still flags a reasoned expect-error in production files', () => {
    expect(suppressionRules(reasoned, 'src/lib/chat/foo.ts')).toEqual(['ts-suppression-comment'])
  })

  it('still flags a bare expect-error even in test files', () => {
    const bare = `// ${EXPECT_ERROR}\nexport const x = 1\n`
    expect(suppressionRules(bare, 'src/lib/chat/__tests__/foo.test.ts')).toEqual([
      'ts-suppression-comment',
    ])
  })

  it('rejects separator-only pseudo-reasons', () => {
    const dashes = `// ${EXPECT_ERROR} ---\nexport const x = 1\n`
    expect(suppressionRules(dashes, 'src/lib/chat/__tests__/foo.test.ts')).toEqual([
      'ts-suppression-comment',
    ])
  })

  it('still flags ts-ignore in test files even with a reason', () => {
    const ignored = `// ${TS_IGNORE} - reasons do not rehabilitate ts-ignore\nexport const x = 1\n`
    expect(suppressionRules(ignored, 'src/lib/chat/__tests__/foo.test.ts')).toEqual([
      'ts-suppression-comment',
    ])
  })
})

describe('e2e-hygiene guard: captures fixed-timeout exemption', () => {
  const timeoutSource = `import { test } from '@playwright/test'
test('tour', async ({ page }) => {
  await page.waitForTimeout(600)
})
`

  it('allows waitForTimeout only under e2e/captures/', () => {
    expect(findE2eHygieneIssues(timeoutSource, 'e2e/captures/tour.spec.ts')).toEqual([])
  })

  it('still flags waitForTimeout outside e2e/captures/', () => {
    const rules = findE2eHygieneIssues(timeoutSource, 'e2e/regular.spec.ts').map(
      (issue) => issue.rule,
    )
    expect(rules).toEqual(['fixed-timeout'])
  })

  it('still flags focused tests inside e2e/captures/', () => {
    const focused = `import { test } from '@playwright/test'
test.only('tour', async ({ page }) => {
  await page.goto('/')
})
`
    const rules = findE2eHygieneIssues(focused, 'e2e/captures/tour.spec.ts').map(
      (issue) => issue.rule,
    )
    expect(rules).toEqual(['focused-test'])
  })
})

it('rejects literal NUL bytes and accepts escaped source separators', () => {
  const check = (source: string) => findTypeSafetyIssues(source, 'src/ids.ts').map((i) => i.rule)
  expect(check("const id = 'a" + String.fromCharCode(0) + "b'")).toEqual(['literal-nul'])
  expect(check(String.raw`const id = 'a\u0000b'`)).toEqual([])
})

it('rejects a page-wide sent prompt and accepts a bubble-scoped assertion', () => {
  const check = (source: string) =>
    findE2eHygieneIssues(source, 'e2e/chat.spec.ts').map((i) => i.rule)
  expect(check('expect(page.getByText(prompt)).toBeVisible()')).toEqual(['unscoped-chat-message'])
  expect(
    check('sendMessage(page, "hello"); expect(page.getByText("hello")).toBeVisible()'),
  ).toEqual(['unscoped-chat-message'])
  expect(check('expect(bubble.getByText(prompt)).toBeVisible()')).toEqual([])
  expect(check('expect(page.getByText("Settings")).toBeVisible()')).toEqual([])
})

describe('scripted model selection', () => {
  it('rejects the provider-only chat-interactions lookup and names its replacement', () => {
    const path = 'e2e/chat-interactions.spec.ts'
    const source = "const scripted = models.find((m) => m.provider === 'e2e_scripted')"
    expect(findE2eHygieneIssues(source, path)).toMatchObject([
      { rule: 'scripted-model-selection', message: expect.stringContaining('scriptedModelId(request)') },
    ])
    expect(findE2eHygieneIssues('const id = await scriptedModelId(request)', path)).toEqual([])
  })
})
