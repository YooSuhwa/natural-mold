import { atom } from 'jotai'

export interface SkillDraftBriefFile {
  readonly path: string
  readonly size: number
}

export interface SkillDraftBrief {
  readonly session_id: string
  readonly mode: string
  readonly slug: string | null
  readonly file_count: number
  readonly files: readonly SkillDraftBriefFile[]
  readonly changed_count: number
  readonly credential_requirement_count: number
}

export interface SkillValidationSnapshot {
  readonly tool_name: string
  readonly session_id?: string
  readonly validation_result: Readonly<Record<string, unknown>>
}

export const chatSkillDraftBriefAtom = atom<Record<string, SkillDraftBrief>>({})

export const setConversationSkillDraftBriefAtom = atom(
  null,
  (get, set, update: { readonly conversationId: string; readonly brief: SkillDraftBrief }) => {
    const current = get(chatSkillDraftBriefAtom)
    set(chatSkillDraftBriefAtom, { ...current, [update.conversationId]: update.brief })
  },
)

export const chatSkillValidationAtom = atom<Record<string, SkillValidationSnapshot>>({})

export const setConversationSkillValidationAtom = atom(
  null,
  (
    get,
    set,
    update: {
      readonly conversationId: string
      readonly snapshot: SkillValidationSnapshot
    },
  ) => {
    const current = get(chatSkillValidationAtom)
    set(chatSkillValidationAtom, { ...current, [update.conversationId]: update.snapshot })
  },
)
