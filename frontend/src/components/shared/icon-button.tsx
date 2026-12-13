'use client'

import type { ComponentProps, ReactElement } from 'react'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'

export interface IconButtonProps extends Omit<
  ComponentProps<typeof Button>,
  'size' | 'children' | 'aria-label' | 'title'
> {
  label: string
  size?: 'icon-sm' | 'icon' | 'icon-lg'
  children: ReactElement
}

export function IconButton({
  label,
  children,
  size = 'icon',
  variant = 'ghost',
  type = 'button',
  ...props
}: IconButtonProps) {
  if (!label.trim()) throw new Error('IconButton needs an accessible label')
  return (
    <Tooltip>
      <TooltipTrigger
        render={<Button {...props} variant={variant} type={type} size={size} aria-label={label} />}
      >
        {children}
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  )
}
