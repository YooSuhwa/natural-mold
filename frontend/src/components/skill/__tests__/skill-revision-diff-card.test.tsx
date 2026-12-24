import { beforeEach, describe, expect, it, vi } from 'vitest'

import { render, screen, userEvent } from '../../../../tests/test-utils'
import type { SkillRevisionDetail } from '@/lib/types/skill-revision'

import { SkillRevisionDiffCard } from '../skill-revision-diff-card'

type Files = Readonly<Record<string, string>>

const versions: Record<string, Files> = {}
let pruned: string | null = null

vi.mock('@/lib/hooks/use-skill-revisions', () => ({
  useSkillRevisionFiles: (_skillId: string, revisionId: string | null) => ({
    data: revisionId && {
      snapshot_pruned: revisionId === pruned,
      files: Object.keys(revisionId === pruned ? {} : versions[revisionId]).map((path) => ({
        path,
        size: 1,
        is_binary: false,
      })),
    },
    isLoading: false,
    isError: false,
  }),
  useSkillRevisionFileContent: (_skillId: string, revisionId: string | null, path: string) => {
    const content = revisionId ? versions[revisionId][path] : undefined
    return {
      data: content === undefined ? undefined : { path, content },
      isLoading: false,
      isError: revisionId !== null && content === undefined,
    }
  },
}))

function show(changed: readonly string[] | null) {
  const revision: SkillRevisionDetail = {
    id: 'after',
    skill_id: 'skill-1',
    revision_number: 2,
    operation: 'manual_file_update',
    size_bytes: 1,
    file_count: 2,
    created_at: '2026-12-25T00:00:00Z',
    parent_revision_id: 'before',
    changed_files: changed?.map((path) => ({ path, operation: 'update' })) ?? null,
    metadata_json: {},
  }
  render(<SkillRevisionDiffCard skillId="skill-1" revision={revision} detail={revision} />)
}

describe('SkillRevisionDiffCard', () => {
  beforeEach(() => {
    pruned = null
    versions.before = { 'SKILL.md': '설명', 'run.py': '이전 줄' }
    versions.after = { 'SKILL.md': '설명', 'run.py': '새 줄' }
  })

  it('compares the file that changed, not only SKILL.md', () => {
    show(['run.py'])

    expect(screen.getByText('- 이전 줄')).toBeInTheDocument()
    expect(screen.getByText('+ 새 줄')).toBeInTheDocument()
  })

  it('shows an added and a removed file in full', () => {
    versions.after = { 'SKILL.md': '설명', 'more.md': '더한 줄' }
    show(['more.md'])
    expect(screen.getByText('+ 더한 줄')).toBeInTheDocument()

    show(['run.py'])
    expect(screen.getByText('- 이전 줄')).toBeInTheDocument()
  })

  it('does not call a file new when the version before it is no longer kept', () => {
    pruned = 'before'
    show(['run.py'])

    expect(screen.getByText('이전 리비전 스냅샷이 없어 비교할 수 없습니다.')).toBeInTheDocument()
  })

  it('lets every file be compared when the version does not say what changed', async () => {
    show(null)
    expect(screen.getByText('SKILL.md에는 바뀐 내용이 없어요.')).toBeInTheDocument()

    const user = userEvent.setup()
    await user.click(screen.getByRole('combobox', { name: '비교할 파일' }))
    await user.click(await screen.findByRole('option', { name: 'run.py' }))

    expect(screen.getByText('+ 새 줄')).toBeInTheDocument()
  })
})
