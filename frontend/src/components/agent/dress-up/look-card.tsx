'use client'
import lookCard from './look-card.module.css'

import type { ReactNode } from 'react'

interface LookCardProps {
  picture: ReactNode
  children: ReactNode
}

export function LookCard({ picture, children }: LookCardProps) {
  return (
    <div className={lookCard.frame}>
      <div className={lookCard.card}>
        {picture}
        <div className={lookCard.side}>{children}</div>
      </div>
    </div>
  )
}
