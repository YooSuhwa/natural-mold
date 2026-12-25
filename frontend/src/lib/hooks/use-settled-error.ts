'use client'

import { useState } from 'react'

export function useSettledError({
  error,
  isPending,
}: {
  readonly error: unknown
  readonly isPending: boolean
}) {
  const [settled, setSettled] = useState(error)
  if (!isPending && settled !== error) setSettled(error)
  return isPending ? settled : error
}
