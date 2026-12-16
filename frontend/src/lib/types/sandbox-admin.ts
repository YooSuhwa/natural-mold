export interface SandboxPolicy {
  enabled: boolean
  reuse: boolean
  warm: boolean
  max_count: number
  reserve: number
  warm_idle: number
  idle: number
  retention: number
}

export type SandboxAction = 'save' | 'reset' | 'clear'

export interface SandboxView {
  revision: number
  policy: SandboxPolicy
  defaults: SandboxPolicy
  history: { at: string; action: SandboxAction; fields: (keyof SandboxPolicy)[] }[]
  sampled_at: string | null
  environments:
    | {
        key: string
        state: 'running' | 'paused' | 'ready' | 'standby' | 'other'
        last_used: string | null
        cpu: number | null
        memory: number | null
      }[]
    | null
}
