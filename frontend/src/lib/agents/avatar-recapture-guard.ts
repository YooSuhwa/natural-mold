export const AUTO_RECAPTURE_TIMEOUT_LIMIT = 2

const PREFIX = 'moldy.avatarRecaptureTimeouts.'

function read(agentId: string): number {
  try {
    const value = Number(window.localStorage.getItem(PREFIX + agentId))
    return Number.isInteger(value) && value > 0 ? value : 0
  } catch {
    return 0
  }
}

export function autoRecaptureSuspended(agentId: string): boolean {
  return read(agentId) >= AUTO_RECAPTURE_TIMEOUT_LIMIT
}

export function recordRecaptureTimeout(agentId: string): void {
  try {
    window.localStorage.setItem(PREFIX + agentId, String(read(agentId) + 1))
  } catch {}
}

export function clearRecaptureTimeouts(agentId: string): void {
  try {
    window.localStorage.removeItem(PREFIX + agentId)
  } catch {}
}
