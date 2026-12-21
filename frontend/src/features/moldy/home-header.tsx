'use client'

import Link from 'next/link'
import { useTranslations } from 'next-intl'
import type { ReactNode } from 'react'
import {
  ArrowLeftIcon,
  BellIcon,
  BotIcon,
  BriefcaseBusinessIcon,
  EllipsisIcon,
  FileStackIcon,
  LinkIcon,
  NotebookPenIcon,
  PlusIcon,
  PlusSquareIcon,
  VenetianMaskIcon,
} from 'lucide-react'
import { useIsMobile } from '@/hooks/use-mobile'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import type { useHomePanels } from './home-panels'
import styles from './home.module.css'

type Props = {
  panels: ReturnType<typeof useHomePanels>
  organization: string
  separate: boolean
  switchChat: () => void
  switchDisabled: boolean
  privateDisabled: boolean
  documents: boolean
  build: boolean
  manage: boolean
  drafts: boolean
  locked: boolean
  work: ReactNode
  search: ReactNode
}

export function HomeHeader({
  panels,
  organization,
  separate,
  switchChat,
  switchDisabled,
  privateDisabled,
  documents,
  build,
  manage,
  drafts,
  locked,
  work,
  search,
}: Props) {
  const t = useTranslations('moldyHome')
  const mobile = useIsMobile()
  const { menu } = panels
  return (
    <header data-main-header className="flex min-w-0 flex-wrap items-center justify-between gap-1">
      <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2">
        <div className="min-w-0">
          <h1 className="text-heading wrap-anywhere">{separate ? t('nav.separate') : t('main')}</h1>
          {organization && <p className="truncate text-xs text-muted-foreground">{organization}</p>}
        </div>
        {work}
      </div>
      <div className="flex items-center gap-1">
        {search}
        {(!mobile || separate) && (
          <Button variant="outline" onClick={switchChat} disabled={switchDisabled}>
            {separate ? <ArrowLeftIcon aria-hidden /> : <PlusIcon aria-hidden />}
            {separate ? (
              <span className="sr-only md:not-sr-only">{t('nav.back')}</span>
            ) : (
              t('nav.separate')
            )}
          </Button>
        )}
        <DropdownMenu>
          <DropdownMenuTrigger
            ref={menu}
            aria-label={t('nav.more')}
            render={(props, { open }) => <Button {...props} variant="ghost" aria-expanded={open} />}
          >
            <EllipsisIcon aria-hidden />
            <span className="hidden md:inline">{t('nav.more')}</span>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className={styles.menu} data-main-menu>
            {mobile && !separate && (
              <DropdownMenuItem onClick={switchChat} disabled={switchDisabled}>
                <PlusIcon aria-hidden />
                {t('nav.separate')}
              </DropdownMenuItem>
            )}
            <DropdownMenuItem render={<Link href="/agents" prefetch={false} />}>
              <BotIcon aria-hidden />
              {t('agents')}
            </DropdownMenuItem>
            <DropdownMenuItem
              disabled={privateDisabled}
              onClick={() => panels.private.handle.open(null)}
            >
              <VenetianMaskIcon aria-hidden />
              {t('temporary.title')}
            </DropdownMenuItem>
            {manage && (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem onClick={() => panels.work.handle.open(null)}>
                  <BriefcaseBusinessIcon aria-hidden />
                  {t('work')}
                </DropdownMenuItem>
                {drafts && (
                  <DropdownMenuItem onClick={() => panels.drafts.handle.open(null)}>
                    <NotebookPenIcon aria-hidden />
                    {t('nav.drafts')}
                  </DropdownMenuItem>
                )}
                {documents && (
                  <DropdownMenuItem onClick={() => panels.documents.handle.open(null)}>
                    <FileStackIcon aria-hidden />
                    {t('documents.title')}
                  </DropdownMenuItem>
                )}
                <DropdownMenuItem onClick={() => panels.briefing.handle.open(null)}>
                  <BellIcon aria-hidden />
                  {t('briefings.title')}
                </DropdownMenuItem>
                {build && (
                  <DropdownMenuItem onClick={() => panels.build.handle.open(null)}>
                    <PlusSquareIcon aria-hidden />
                    {t('nav.build')}
                  </DropdownMenuItem>
                )}
                <DropdownMenuItem disabled={locked} onClick={() => panels.manage.handle.open(null)}>
                  <LinkIcon aria-hidden />
                  {t('nav.manage')}
                </DropdownMenuItem>
                {locked && (
                  <p className="px-2 py-1 text-xs text-muted-foreground">{t('nav.locked')}</p>
                )}
              </>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </header>
  )
}
