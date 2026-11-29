import type { SettingLayer, SettingState } from '@/lib/types/feature-settings'

/** Where a setting is shown. The agent editor sits below every layer that stores a feature. */
export type SettingScreen = 'company' | 'organization' | 'user' | 'agent'
/** The layers an administrator changes on a screen of their own. */
export type AdminLayer = 'company' | 'organization'

/** Why a control cannot be used on this screen, and where that can be changed. */
export type SettingBlock =
  /** The installation's operator paused `feature`; no setting changes that. */
  | { kind: 'operator'; feature: string }
  /** `feature` has to be on first, and its switch is on this very screen. */
  | { kind: 'here'; feature: string }
  /** The same, for a viewer who may not change this screen. */
  | { kind: 'here_admin'; feature: string; layer: AdminLayer }
  /** `feature` is off at a layer above this screen. */
  | { kind: 'above'; feature: string; layer: AdminLayer }
  /** `feature` has to be on first; the server did not say which layer has it off. */
  | { kind: 'requires'; feature: string }
  /** Nothing but the viewer's permission. */
  | { kind: 'read_only'; layer: AdminLayer }
  /** Unavailable for a reason the server did not name. */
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

/**
 * What keeps a setting from working on `screen`, or `null` when nothing above does.
 * A switch that is only off at the screen's own layer is not blocked: it is the way to
 * turn it on. The user's own "off" never blocks the user's screen or the agent editor.
 */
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
