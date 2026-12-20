'use client'

import { useRef, useState, type ChangeEvent, type ClipboardEvent, type KeyboardEvent } from 'react'
import { parseChatCommand } from '@/lib/chat/commands/chat-command-dispatch'

export function useCommandDraft(text: string, hasReferences: boolean) {
  const [literal, setLiteral] = useState(false)
  const [dismissed, setDismissed] = useState(false)
  const [unknown, setUnknown] = useState<string>()
  const [muted, setMuted] = useState(false)
  const navigating = useRef(false)
  const paste = useRef(false)
  if (!text && (literal || muted || unknown !== undefined || dismissed)) {
    setLiteral(false)
    setMuted(false)
    setUnknown(undefined)
    setDismissed(false)
  }
  const parsed =
    hasReferences || literal || dismissed ? { kind: 'prompt' as const } : parseChatCommand(text)
  const recognized = parsed.kind === 'command'
  const leading = parsed.kind !== 'prompt'
  const palette = leading && /^\s*\/[^\s/]*$/u.test(text)
  const hidden = muted || dismissed || inCode(text)

  function onPaste(event: ClipboardEvent<HTMLTextAreaElement>) {
    paste.current =
      !event.clipboardData?.files?.length && Boolean(event.clipboardData?.getData?.('text/plain'))
    if (paste.current) {
      setLiteral(true)
      setMuted(true)
      setUnknown(undefined)
    }
  }
  function onChange(event: ChangeEvent<HTMLTextAreaElement>) {
    const next = event.currentTarget.value
    const input = event.nativeEvent as InputEvent
    const copied =
      paste.current || input.inputType === 'insertFromPaste' || input.inputType === 'insertFromDrop'
    paste.current = false
    navigating.current = false
    setDismissed(false)
    setUnknown(undefined)
    if (copied) {
      setLiteral(true)
      setMuted(true)
    } else {
      if (!next || (next === '/' && input.data === '/')) setLiteral(false)
      if (!next || (input.data && /[\s/@+]/u.test(input.data))) setMuted(false)
    }
  }
  function beforeTrigger(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === 'Escape') {
      navigating.current = false
      if (text) setDismissed(true)
      return false
    }
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      navigating.current = true
      return false
    }
    return event.key === 'Enter' && (hidden || (leading && !navigating.current))
  }
  return {
    recognized,
    leading,
    hidden,
    palette,
    onPaste,
    onChange,
    beforeTrigger,
    offerPlain: unknown === text && parsed.kind === 'unknown',
    askPlain: () => setUnknown(text),
    clearChoice: () => setUnknown(undefined),
  }
}

export function inCode(text: string): boolean {
  return (
    (text.match(/`+/gu)?.length ?? 0) % 2 === 1 ||
    (text.match(/(?:^|\n)\s*~~~/gu)?.length ?? 0) % 2 === 1
  )
}
