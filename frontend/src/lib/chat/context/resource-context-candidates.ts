import type { ResourceContextCandidate } from './resource-context'

type FileCandidateSource = {
  readonly source: 'generated' | 'attached'
  readonly id: string
  readonly title?: string | null
  readonly name: string
  readonly mime_type: string
  readonly created_at?: string
}

type ArtifactCandidateSource = {
  readonly status: 'writing' | 'ready' | 'deleted' | 'failed'
  readonly id: string
  readonly conversation_title?: string | null
  readonly version_id: string
  readonly version_number?: number
  readonly display_name: string
  readonly mime_type: string
  readonly created_at?: string
}

type SkillCandidateSource = {
  readonly id: string
  readonly name: string
  readonly description?: string | null
}

type ConversationCandidateSource = {
  readonly id: string
  readonly title: string | null
}

function describeSource(title: string | null | undefined, mime: string, created?: string) {
  return [title || mime, created?.slice(0, 10)].filter(Boolean).join(' · ')
}

export function buildResourceContextCandidates({
  files,
  artifacts,
  skills,
  conversations,
}: {
  readonly files: readonly FileCandidateSource[]
  readonly artifacts: readonly ArtifactCandidateSource[]
  readonly skills: readonly SkillCandidateSource[]
  readonly conversations: readonly ConversationCandidateSource[]
}): readonly ResourceContextCandidate[] {
  const seen = new Set<string>()
  const attachedFiles: ResourceContextCandidate[] = files
    .filter((file) => file.source === 'attached' && !seen.has(file.id) && seen.add(file.id))
    .map((file) => ({
      kind: 'file',
      id: file.id,
      label: file.name,
      description: describeSource(file.title, file.mime_type, file.created_at),
    }))
  const artifactRefs: ResourceContextCandidate[] = artifacts
    .filter((artifact) => artifact.status === 'ready')
    .map((artifact) => ({
      kind: 'artifact',
      id: artifact.id,
      version_id: artifact.version_id,
      label: artifact.version_number
        ? `${artifact.display_name.slice(0, 240)} v${artifact.version_number}`
        : artifact.display_name,
      description: describeSource(
        artifact.conversation_title,
        artifact.mime_type,
        artifact.created_at,
      ),
    }))
  const skillRefs: ResourceContextCandidate[] = skills.map((skill) => ({
    kind: 'skill',
    id: skill.id,
    label: skill.name,
    ...(skill.description ? { description: skill.description } : {}),
  }))
  const conversationRefs: ResourceContextCandidate[] = conversations.map((conversation) => ({
    kind: 'conversation',
    id: conversation.id,
    label: conversation.title?.trim() || conversation.id,
  }))

  return [...attachedFiles, ...artifactRefs, ...skillRefs, ...conversationRefs]
}
