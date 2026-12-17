import { agentsApi } from '@/lib/api/agents'
import { ApiError } from '@/lib/api/errors'
import type { Agent, AgentUpdateRequest } from '@/lib/types'
import type { DelegatedAccount } from '@/lib/types/grant'
import { delegationsToConfirm } from './delegations'

export interface DelegationConfirmRequest {
  delegations: DelegatedAccount[]
  resolve: (confirmed: boolean) => void
}

type Listener = (request: DelegationConfirmRequest) => void
let listener: Listener | null = null

export function subscribeDelegationConfirm(next: Listener): () => void {
  listener = next
  return () => {
    if (listener === next) listener = null
  }
}

export function requestDelegationConfirm(delegations: DelegatedAccount[]): Promise<boolean> {
  const current = listener
  if (!current) return Promise.resolve(false)
  return new Promise((resolve) => current({ delegations, resolve }))
}

export class DelegationDeclinedError extends Error {
  constructor() {
    super('delegation confirmation declined')
    this.name = 'DelegationDeclinedError'
  }
}

export async function updateAgentConfirmingDelegation(
  id: string,
  data: AgentUpdateRequest,
  version?: string,
): Promise<Agent> {
  try {
    return await (version ? agentsApi.update(id, data, version) : agentsApi.update(id, data))
  } catch (error) {
    const delegations = delegationsToConfirm(error)
    if (!(error instanceof ApiError) || delegations === null) throw error
    if (!(await requestDelegationConfirm(delegations))) throw new DelegationDeclinedError()
    const confirmed: AgentUpdateRequest & { confirm_delegation: boolean } = {
      ...data,
      confirm_delegation: true,
    }
    return version ? agentsApi.update(id, confirmed, version) : agentsApi.update(id, confirmed)
  }
}
