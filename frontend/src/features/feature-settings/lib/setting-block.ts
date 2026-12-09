import type { SettingLayer, SettingState } from '@/lib/types/feature-settings'

export type SettingScreen = 'company' | 'organization' | 'user' | 'agent'
export type AdminLayer = 'company' | 'organization'

export type SettingBlock =
  | { kind: 'operator'; feature: string }
  | { kind: 'here'; feature: string }
  | { kind: 'here_admin'; feature: string; layer: AdminLayer }
  | { kind: 'above'; feature: string; layer: AdminLayer }
  | { kind: 'requires'; feature: string }
  | { kind: 'read_only'; layer: AdminLayer }
  | { kind: 'other' }

export const OTHER_BLOCK: SettingBlock = { kind: 'other' }

const REQUIRES = 'requires:'
const ORDER: Record<SettingLayer | SettingScreen, number> = {
  operator: 0,
  company: 1,
  organization: 2,
  user: 3,
  agent: 4,
}

export function settingBlock(
  state: Pick<SettingState, 'key' | 'blocked_by' | 'reason'>,
  screen: SettingScreen,
  canEdit = true,
): SettingBlock | null {
  const { reason, blocked_by: by } = state
  if (!reason) return null
  const needed = reason.startsWith(REQUIRES) ? reason.slice(REQUIRES.length) : null
  const feature = needed ?? state.key
  if (reason === 'operator_stop' || by === 'operator') return { kind: 'operator', feature }
  if (by === 'company' || by === 'organization') {
    if (ORDER[by] < ORDER[screen]) return { kind: 'above', feature, layer: by }
    if (by === screen && needed) {
      return canEdit ? { kind: 'here', feature } : { kind: 'here_admin', feature, layer: by }
    }
    return null
  }
  return needed && by === null ? { kind: 'requires', feature } : null
}
