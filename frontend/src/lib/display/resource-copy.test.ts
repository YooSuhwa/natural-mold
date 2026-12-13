import { expect, it } from 'vitest'
import { marketCopy, presetCopy } from './resource-copy'

const t = (key: string) => key
it('localizes only built-in publications and never changes the object', () => {
  const source = {
    slug: 'docx-document',
    resource_type: 'skill',
    is_system: true,
    name: 'DOCX Document',
    description: 'Generate DOCX report artifacts from structured content.',
  }
  expect(marketCopy(source, t).name).toBe('builtins.docx-document.name')
  expect(source.name).toBe('DOCX Document')
  for (const patch of [
    { is_system: false },
    { resource_type: 'agent' },
    { slug: 'custom' },
    { description: '내가 직접 쓴 설명' },
  ]) {
    const item = { ...source, ...patch }
    expect(marketCopy(item, t)).toMatchObject({ name: item.name, description: item.description })
  }
})
it('preserves custom or changed registry descriptions', () => {
  expect(
    presetCopy({ key: 'linear', description: 'Access Linear issues, projects, and teams' }, t),
  ).toBe('presets.linear')
  expect(presetCopy({ key: 'linear', description: 'My issue list' }, t)).toBe('My issue list')
  expect(presetCopy({ key: 'new', description: null }, t)).toBeNull()
})
