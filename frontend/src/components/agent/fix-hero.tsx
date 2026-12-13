'use client'

import Image from 'next/image'
import { WrenchIcon } from 'lucide-react'

interface FixHeroProps {
  title: string
  subtitle: string
  suggestions: string[]
  onSuggestionClick?: (suggestion: string) => void
  imageSrc?: string
}

export function FixHero({
  title,
  subtitle,
  suggestions,
  onSuggestionClick,
  imageSrc,
}: FixHeroProps) {
  return (
    <div className="flex shrink-0 flex-col items-center gap-3 px-2 py-3 text-center">
      {imageSrc ? (
        <Image
          src={imageSrc}
          alt=""
          width={208}
          height={208}
          className="size-28 sm:size-44"
          priority
        />
      ) : (
        <div className="moldy-status-accent moldy-status-surface flex size-32 items-center justify-center rounded-full border-2 border-dashed">
          <WrenchIcon className="moldy-status-icon size-14" strokeWidth={2} />
        </div>
      )}
      <div className="space-y-1.5">
        <h3 className="text-xl font-bold break-keep text-foreground sm:text-2xl">{title}</h3>
        <p className="text-sm text-muted-foreground">{subtitle}</p>
      </div>
      <div className="mt-2 flex flex-col items-center gap-2">
        {suggestions.map((suggestion) => (
          <button
            key={suggestion}
            type="button"
            disabled={!onSuggestionClick}
            className="min-h-6 text-sm break-keep text-muted-foreground transition-colors enabled:cursor-pointer enabled:hover:text-foreground disabled:cursor-default"
            onClick={() => onSuggestionClick?.(suggestion)}
          >
            &quot;{suggestion}&quot;
          </button>
        ))}
      </div>
    </div>
  )
}
