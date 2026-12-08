import { expect, it } from 'vitest'
import { lostConsumers } from './check-removed-feature.mjs'

const dialog = 'frontend/src/components/dialog.tsx'
const helper = 'frontend/src/lib/preview.ts'
const removed = new Map([[dialog, "import '@/lib/preview'; useTranslations('skill.dialog')"]])
const current = new Map([[helper, 'export const preview = true']])
const catalog = { skill: { dialog: { title: '제목' } } }

it('finds the helper and namespace left by the last deleted consumer', () => {
  expect(lostConsumers(removed, current, catalog)).toEqual([
    'unreferenced message namespace skill.dialog',
    'unreferenced module ' + helper,
  ])
})

it('keeps a helper loaded dynamically and messages used through the parent namespace', () => {
  const kept = new Map(current).set(
    dialog,
    "import('../lib/preview'); useTranslations('skill')('dialog.title')",
  )
  expect(lostConsumers(removed, kept, catalog)).toEqual([])
})
