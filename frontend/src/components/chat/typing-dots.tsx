'use client'

export interface TypingDotsProps {
  label?: string
}

export function TypingDots({ label }: TypingDotsProps) {
  return (
    <div className="moldy-typing-dots flex items-center gap-2 moldy-ui-compact">
      <span className="moldy-typing-dots-track">
        {[0, 1, 2].map((i) => (
          <span key={i} className="moldy-typing-dot" />
        ))}
      </span>
      {label && <span>{label}</span>}
    </div>
  )
}
