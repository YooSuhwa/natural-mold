import type { ComponentProps } from 'react'

export function NextLinkMock({ onClick, ...props }: ComponentProps<'a'>) {
  return (
    <a
      {...props}
      onClick={(event) => {
        onClick?.(event)
        event.preventDefault()
      }}
    />
  )
}
