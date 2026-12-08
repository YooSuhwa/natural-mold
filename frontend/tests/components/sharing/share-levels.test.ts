import { expect, it } from 'vitest'
import { shareLevelsFor } from '@/components/sharing/share-backend'
import type { ShareResourceType } from '@/lib/types/grant'
import levels from '../../fixtures/share-levels.json'

it('offers the levels accepted by the sharing API for every resource type', () => {
  const contract = levels satisfies Record<ShareResourceType, readonly string[]>
  for (const type of Object.keys(contract) as (keyof typeof contract)[]) {
    expect(shareLevelsFor(type)).toEqual(contract[type])
  }
})
