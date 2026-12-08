import { diffLines } from 'diff'

export type RevisionDiffLine = {
  readonly type: 'added' | 'removed' | 'context'
  readonly text: string
}

export function computeRevisionDiffLines(
  before: string,
  after: string,
): readonly RevisionDiffLine[] {
  const lines: RevisionDiffLine[] = []
  for (const change of diffLines(before, after, {
    stripTrailingCr: true,
    ignoreNewlineAtEof: true,
  })) {
    const type = change.added ? 'added' : change.removed ? 'removed' : 'context'
    const chunk = change.value.endsWith('\n') ? change.value.slice(0, -1) : change.value
    for (const text of chunk.split('\n')) {
      lines.push({ type, text })
    }
  }
  return lines
}

export function hasRevisionDiffChanges(lines: readonly RevisionDiffLine[]): boolean {
  return lines.some((line) => line.type !== 'context')
}
