import type { ConversationRunInput } from '@/lib/api/conversation-run-inputs'
import type { QueueOperationState, QueueRunStartAcceptance } from './server-message-queue-contract'

type TimedClaim = {
  readonly input: ConversationRunInput
  readonly claimedAt: number
}

function timedClaim(input: ConversationRunInput): TimedClaim | null {
  if (input.claimed_at === null) return null
  const claimedAt = Date.parse(input.claimed_at)
  return Number.isFinite(claimedAt) ? { input, claimedAt } : null
}

function claimTime(input: ConversationRunInput): number {
  return timedClaim(input)?.claimedAt ?? Number.NEGATIVE_INFINITY
}

function settledOperation(
  inputs: readonly ConversationRunInput[],
  operation: QueueOperationState,
): QueueOperationState {
  if (operation.kind !== 'queued') return operation
  const input = inputs.find((row) => row.id === operation.inputId)
  return input?.status === 'canceled' || input?.status === 'failed'
    ? { kind: 'settled', requestId: operation.requestId, inputId: operation.inputId }
    : operation
}

export function createClaimedRunTracker(onClaimedRun: (runId: string) => void) {
  const followedRunIds = new Set<string>()
  let newestObservedClaimedAt: number | null = null
  const failedInputIds = new Set<string>()
  let observedOnce = false

  const recordAccepted = (
    accepted: QueueRunStartAcceptance,
    requestId: string,
  ): QueueOperationState => {
    if (!accepted.runId) {
      return { kind: 'queued', requestId, inputId: accepted.inputId }
    }
    if (!followedRunIds.has(accepted.runId)) {
      followedRunIds.add(accepted.runId)
      onClaimedRun(accepted.runId)
    }
    return {
      kind: 'applied',
      requestId,
      inputId: accepted.inputId,
      runId: accepted.runId,
    }
  }

  const observeInputs = (
    inputs: readonly ConversationRunInput[],
    operation: QueueOperationState,
  ): QueueOperationState => {
    const claimedInputs = inputs.filter((input) => input.status === 'claimed' && input.run_id)
    const observedClaimTimes = claimedInputs
      .filter((input) => input.run_id && followedRunIds.has(input.run_id))
      .map(timedClaim)
      .filter((claim): claim is TimedClaim => claim !== null)
    if (observedClaimTimes.length > 0) {
      newestObservedClaimedAt = Math.max(
        newestObservedClaimedAt ?? Number.NEGATIVE_INFINITY,
        ...observedClaimTimes.map((claim) => claim.claimedAt),
      )
    }
    const unseenClaims = claimedInputs.filter(
      (input) => input.run_id && !followedRunIds.has(input.run_id),
    )
    const ownInput = (input: ConversationRunInput) => {
      if ('inputId' in operation && input.id === operation.inputId) return true
      return (
        (operation.kind === 'sending' ||
          operation.kind === 'reconciling' ||
          operation.kind === 'queued') &&
        input.client_request_id === operation.requestId
      )
    }
    const missedFailures = inputs.filter(
      (input) =>
        input.status === 'failed' &&
        input.run_id &&
        !followedRunIds.has(input.run_id) &&
        (ownInput(input) || (observedOnce && !failedInputIds.has(input.id))),
    )
    for (const input of inputs) if (input.status === 'failed') failedInputIds.add(input.id)
    observedOnce = true
    for (const input of missedFailures) if (input.run_id) followedRunIds.add(input.run_id)
    const operationClaim = unseenClaims.find(ownInput) ?? missedFailures.find(ownInput)
    let claimToFollow = operationClaim
    if (!claimToFollow && unseenClaims.length > 0) {
      const timedClaims = unseenClaims.map(timedClaim)
      if (timedClaims.every((claim): claim is TimedClaim => claim !== null)) {
        const newestClaimedAt = Math.max(...timedClaims.map((claim) => claim.claimedAt))
        const newest = timedClaims.filter((claim) => claim.claimedAt === newestClaimedAt)
        if (
          newest.length === 1 &&
          (newestObservedClaimedAt === null || newestClaimedAt > newestObservedClaimedAt)
        ) {
          claimToFollow = newest[0]?.input
        } else if (newestClaimedAt <= (newestObservedClaimedAt ?? Number.NEGATIVE_INFINITY)) {
          for (const claim of timedClaims) {
            if (claim.input.run_id) followedRunIds.add(claim.input.run_id)
          }
        }
      }
    }
    claimToFollow ??= missedFailures.reduce<ConversationRunInput | undefined>(
      (newest, input) => (newest && claimTime(newest) >= claimTime(input) ? newest : input),
      undefined,
    )
    if (!claimToFollow?.run_id) return settledOperation(inputs, operation)

    const selectedTimedClaim = timedClaim(claimToFollow)
    followedRunIds.add(claimToFollow.run_id)
    if (selectedTimedClaim) {
      newestObservedClaimedAt = Math.max(
        newestObservedClaimedAt ?? Number.NEGATIVE_INFINITY,
        selectedTimedClaim.claimedAt,
      )
      for (const input of unseenClaims) {
        const candidate = timedClaim(input)
        if (candidate && candidate.claimedAt < selectedTimedClaim.claimedAt && input.run_id) {
          followedRunIds.add(input.run_id)
        }
      }
    }
    onClaimedRun(claimToFollow.run_id)
    if (
      claimToFollow.status === 'claimed' &&
      'inputId' in operation &&
      operation.inputId === claimToFollow.id
    ) {
      return {
        kind: 'applied',
        requestId: operation.requestId,
        inputId: claimToFollow.id,
        runId: claimToFollow.run_id,
      }
    }
    return settledOperation(inputs, operation)
  }

  return { observeInputs, recordAccepted }
}
