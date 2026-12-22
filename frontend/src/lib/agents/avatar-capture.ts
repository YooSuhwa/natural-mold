import type { Appearance } from '@moldy/moldy-character/appearance'

export function supportsWebGL(): boolean {
  try {
    const context = document.createElement('canvas').getContext('webgl2')
    if (!context) return false
    context.getExtension('WEBGL_lose_context')?.loseContext()
    return true
  } catch {
    return false
  }
}

export async function loadCaptureVersion(): Promise<number> {
  const { CAPTURE_VERSION } = await import('@moldy/moldy-character')
  return CAPTURE_VERSION
}

export const AVATAR_CAPTURE_LIMIT_MS = 10_000

export class AvatarCaptureTimeout extends Error {
  constructor() {
    super('Avatar capture took longer than the time limit')
    this.name = 'AvatarCaptureTimeout'
  }
}

async function shoot(agentId: string, appearance: Appearance) {
  const { capture, CAPTURE_VERSION } = await import('@moldy/moldy-character')
  const [image] = await capture([{ id: agentId, appearance }])
  return { image, captureVersion: CAPTURE_VERSION }
}

export function captureAvatar(
  agentId: string,
  appearance: Appearance,
): Promise<{ image: Blob; captureVersion: number }> {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new AvatarCaptureTimeout()), AVATAR_CAPTURE_LIMIT_MS)
    shoot(agentId, appearance)
      .then(resolve, reject)
      .finally(() => clearTimeout(timer))
  })
}

export function captureTimedOut(error: unknown): boolean {
  if (error instanceof AvatarCaptureTimeout) return true
  return (
    error instanceof Error &&
    error.name === 'CaptureError' &&
    (error as Error & { reason?: unknown }).reason === 'timeout'
  )
}

export function within<Value>(work: Promise<Value>, limitMs: number): Promise<Value | null> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(null), limitMs)
    work.then(resolve, () => resolve(null)).finally(() => clearTimeout(timer))
  })
}
