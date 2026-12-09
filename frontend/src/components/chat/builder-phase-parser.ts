export type PhaseTransition = 'started' | 'completed'

export type PhaseSegment =
  | { kind: 'text'; text: string }
  | { kind: 'event'; phaseId: number; transition: PhaseTransition }

interface PatternMatch {
  start: number
  end: number
  phaseId: number
  transition: PhaseTransition
}

const COMPLETED_PATTERNS: RegExp[] = [/\[Phase\s+(\d+)\s+완료\][^\n.!?]*[.!?]?\s*/g]

const STARTED_PATTERNS: RegExp[] = [
  /이제\s+Phase\s+(\d+)[^\n.!?]*?(?:시작|진행)(?:하겠습니다|합니다|할게요)?[.!?]?\s*/g,
  /Phase\s+(\d+)\s*[:·][^\n.!?]*[.!?]?\s*/g,
]

function collectMatches(
  text: string,
  patterns: RegExp[],
  transition: PhaseTransition,
): PatternMatch[] {
  const matches: PatternMatch[] = []
  for (const re of patterns) {
    re.lastIndex = 0
    let m: RegExpExecArray | null
    while ((m = re.exec(text)) !== null) {
      const phaseId = Number.parseInt(m[1] ?? '', 10)
      if (!Number.isFinite(phaseId) || phaseId < 1 || phaseId > 8) continue
      matches.push({
        start: m.index,
        end: m.index + m[0].length,
        phaseId,
        transition,
      })
    }
  }
  return matches
}

export function parsePhaseNarration(text: string): PhaseSegment[] {
  if (!text) return []

  const all: PatternMatch[] = [
    ...collectMatches(text, COMPLETED_PATTERNS, 'completed'),
    ...collectMatches(text, STARTED_PATTERNS, 'started'),
  ]
  if (all.length === 0) return [{ kind: 'text', text }]

  all.sort((a, b) => a.start - b.start || b.end - a.end)
  const merged: PatternMatch[] = []
  let lastEnd = -1
  for (const m of all) {
    if (m.start >= lastEnd) {
      merged.push(m)
      lastEnd = m.end
    }
  }

  const segments: PhaseSegment[] = []
  let cursor = 0
  let lastEvent: { phaseId: number; transition: PhaseTransition } | null = null
  for (const m of merged) {
    if (m.start > cursor) {
      const slice = text.slice(cursor, m.start).trim()
      if (slice) segments.push({ kind: 'text', text: slice })
    }
    const isDup =
      lastEvent !== null && lastEvent.phaseId === m.phaseId && lastEvent.transition === m.transition
    if (!isDup) {
      segments.push({ kind: 'event', phaseId: m.phaseId, transition: m.transition })
      lastEvent = { phaseId: m.phaseId, transition: m.transition }
    }
    cursor = m.end
  }
  if (cursor < text.length) {
    const slice = text.slice(cursor).trim()
    if (slice) segments.push({ kind: 'text', text: slice })
  }
  return segments
}
