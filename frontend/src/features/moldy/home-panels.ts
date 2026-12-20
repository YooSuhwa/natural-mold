'use client'

import { Dialog } from '@base-ui/react/dialog'
import { createContext, createRef, useState, type RefObject } from 'react'

export const MainChangesLocked = createContext(false)

function menuPanel(focus: RefObject<HTMLButtonElement | null>) {
  return { handle: Dialog.createHandle(), focus }
}

export type MenuPanel = ReturnType<typeof menuPanel>

export function useHomePanels() {
  const [panels] = useState(() => {
    const menu = createRef<HTMLButtonElement>()
    return {
      menu,
      private: menuPanel(menu),
      documents: menuPanel(menu),
      work: menuPanel(menu),
      build: menuPanel(menu),
      briefing: menuPanel(menu),
      manage: menuPanel(menu),
      drafts: menuPanel(menu),
    }
  })
  return panels
}
