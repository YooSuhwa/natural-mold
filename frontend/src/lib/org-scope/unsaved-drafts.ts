'use client'

import { useEffect, useId } from 'react'

const dirtyDrafts = new Set<string>()

export function hasUnsavedOrgDrafts(): boolean {
  return dirtyDrafts.size > 0
}

export function useRegisterUnsavedOrgDraft(isDirty: boolean): void {
  const id = useId()
  useEffect(() => {
    if (!isDirty) return
    dirtyDrafts.add(id)
    return () => {
      dirtyDrafts.delete(id)
    }
  }, [id, isDirty])
}
