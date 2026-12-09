import type { ShareSurface } from './share-backend'

export function levelLabelKey(surface: ShareSurface, level: string): string {
  if (level === 'consumer' && (surface === 'agent' || surface === 'workflow')) {
    return 'level.consumerAgent'
  }
  return `level.${level}`
}
