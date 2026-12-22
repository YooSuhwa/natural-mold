'use client'

import dynamic from 'next/dynamic'

export const DressUpDialog = dynamic(
  () => import('./dress-up-dialog').then((module) => module.DressUpDialog),
  { ssr: false },
)
