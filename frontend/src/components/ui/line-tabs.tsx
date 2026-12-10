'use client'

import { Tabs as TabsPrimitive } from '@base-ui/react/tabs'

import { cn } from '@/lib/utils'
import { TabsList, TabsTrigger } from '@/components/ui/tabs'

function LineTabsList({ className, ...props }: TabsPrimitive.List.Props) {
  return <TabsList variant="line" className={cn('h-auto', className)} {...props} />
}

function LineTabsTrigger({ className, ...props }: TabsPrimitive.Tab.Props) {
  return (
    <TabsTrigger
      className={cn(
        'px-4 py-2.5 after:bg-primary-strong data-active:text-primary-strong-text',
        className,
      )}
      {...props}
    />
  )
}

export { LineTabsList, LineTabsTrigger }
