'use client'
import dressUp from './dress-up.module.css'

import { useCallback, useEffect, useMemo, useState, useSyncExternalStore } from 'react'
import type { Appearance } from '@moldy/moldy-character/appearance'
import type { DressUpPart } from '@/lib/agents/dress-up/outfit'
import {
  partPicture,
  pictureUrl,
  portraitPicture,
  requestPicture,
  watchPicture,
  type PictureJob,
} from '@/lib/agents/dress-up/pictures'

function usePicture(job: PictureJob, wanted: boolean) {
  const { key } = job
  const watch = useCallback((listener: () => void) => watchPicture(key, listener), [key])
  const url = useSyncExternalStore(
    watch,
    () => pictureUrl(key),
    () => undefined,
  )
  useEffect(() => {
    if (wanted) requestPicture(job)
  }, [job, wanted])
  return url
}

export function usePortrait(look: Appearance, wanted = true) {
  const url = usePicture(
    useMemo(() => portraitPicture(look), [look]),
    wanted,
  )
  const [shown, setShown] = useState(url)
  if (url !== undefined && url !== shown) setShown(url)
  return shown
}

interface PartPictureProps {
  part: DressUpPart | 'tint'
  id: string
  tint: string
  itemOnly?: boolean
  wanted?: boolean
}

export function PartPicture({ part, id, tint, itemOnly, wanted = true }: PartPictureProps) {
  const url = usePicture(
    useMemo(() => partPicture(part, id, tint, itemOnly), [part, id, tint, itemOnly]),
    wanted,
  )
  if (url === null) return null
  return (
    <span className={dressUp.picture} data-ready={url ? '' : undefined}>
      {url ? (
        // eslint-disable-next-line @next/next/no-img-element
        <img src={url} alt="" draggable={false} />
      ) : null}
    </span>
  )
}
