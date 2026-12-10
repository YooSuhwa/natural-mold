'use client'

import { PreviewCard as Primitive } from '@base-ui/react/preview-card'
import { cn } from '@/lib/utils'

export const PreviewCard = Primitive.Root
export const PreviewCardTrigger = Primitive.Trigger

export function PreviewCardContent({ className, children, ...props }: Primitive.Popup.Props) {
  return (
    <Primitive.Portal>
      <Primitive.Positioner
        side="top"
        align="start"
        sideOffset={6}
        collisionPadding={12}
        className="isolate z-50"
      >
        <Primitive.Popup
          {...props}
          className={cn(
            'moldy-popover max-w-[calc(100vw-1.5rem)] bg-popover p-3 text-sm text-popover-foreground',
            className,
          )}
        >
          {children}
        </Primitive.Popup>
      </Primitive.Positioner>
    </Primitive.Portal>
  )
}
