import { getExternalStoreMessages } from '@assistant-ui/react'
import type { ArtifactSummary } from '@/lib/types'

type MessageMetadataWithArtifacts = {
  custom?: {
    artifacts?: ArtifactSummary[] | null
  }
}

type MessageWithMetadata = {
  metadata?: unknown
}

type ExternalMessageWithArtifacts = {
  artifacts?: ArtifactSummary[] | null
}

const EMPTY_MESSAGE_ARTIFACTS: ArtifactSummary[] = []

// A tool, its approval continuation and the final answer can all own the same file.
export function lastLinkedFiles<T extends { readonly role: string }>(
  files: readonly ArtifactSummary[],
  thread: readonly T[],
  index: number,
  read: (message: T) => readonly ArtifactSummary[],
): readonly ArtifactSummary[] {
  if (!files.length) return files
  let remaining = files
  for (let i = index + 1; remaining.length && i < thread.length; i++) {
    const message = thread[i]
    if (message.role === 'user') break
    if (message.role !== 'assistant') continue
    const next = read(message)
    if (next.length)
      remaining = remaining.filter(
        (file) =>
          !next.some(
            (later) =>
              file.conversation_id === later.conversation_id &&
              file.id === later.id &&
              file.version_id === later.version_id &&
              file.run_id === later.run_id,
          ),
      )
  }
  return remaining
}

export function selectMessageArtifactsFromMetadata(metadata: unknown): ArtifactSummary[] {
  const artifacts = (metadata as MessageMetadataWithArtifacts | undefined)?.custom?.artifacts
  return Array.isArray(artifacts) ? artifacts : EMPTY_MESSAGE_ARTIFACTS
}

export function selectMessageArtifactsFromMessage(message: unknown): ArtifactSummary[] {
  const metadataArtifacts = selectMessageArtifactsFromMetadata(
    (message as MessageWithMetadata | undefined)?.metadata,
  )
  if (metadataArtifacts.length > 0) return metadataArtifacts
  if (!message || typeof message !== 'object') return EMPTY_MESSAGE_ARTIFACTS

  const externalMessages = getExternalStoreMessages<ExternalMessageWithArtifacts>(
    message as Parameters<typeof getExternalStoreMessages>[0],
  )
  for (const externalMessage of externalMessages) {
    if (Array.isArray(externalMessage.artifacts) && externalMessage.artifacts.length > 0) {
      return externalMessage.artifacts
    }
  }
  return EMPTY_MESSAGE_ARTIFACTS
}
