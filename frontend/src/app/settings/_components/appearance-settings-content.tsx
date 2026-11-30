'use client'

import { useId, useSyncExternalStore } from 'react'
import { useRouter } from 'next/navigation'
import { useLocale, useTranslations } from 'next-intl'
import { useTheme } from 'next-themes'
import {
  CheckIcon,
  BellIcon,
  GlobeIcon,
  HistoryIcon,
  KeyboardIcon,
  MessagesSquareIcon,
  MonitorIcon,
  MoonIcon,
  PaletteIcon,
  SunIcon,
} from 'lucide-react'
import { toast } from 'sonner'

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { isSupportedLocale, SUPPORTED_LOCALES } from '@/i18n/locales'
import { persistLocaleCookie } from '@/i18n/client-locale'
import { Switch } from '@/components/ui/switch'
import {
  SettingBlockNote,
  useMySettingBlock,
} from '@/features/feature-settings/components/setting-block-note'
import {
  CHAT_CONVERSATION_MESSAGES_RECEIVE,
  CHAT_PAST_CONVERSATIONS,
  CHAT_RUNNING_ENTER,
  CHAT_STEER,
  CHAT_WORK_NOTIFICATIONS,
  WORK_NOTICE_DELIVERY,
  useMySetting,
  useMySettingValue,
  useUpdateMySettings,
} from '@/lib/hooks/use-feature-settings'
import { cn } from '@/lib/utils'

const hydrationSubscribers = new Set<() => void>()
let appearanceHydrated = false
let hydrationNotificationQueued = false

function subscribeHydration(listener: () => void) {
  hydrationSubscribers.add(listener)
  if (!appearanceHydrated && !hydrationNotificationQueued) {
    hydrationNotificationQueued = true
    queueMicrotask(() => {
      appearanceHydrated = true
      hydrationSubscribers.forEach((subscriber) => subscriber())
    })
  }

  return () => {
    hydrationSubscribers.delete(listener)
  }
}

function getHydratedSnapshot() {
  return appearanceHydrated
}

function getServerHydratedSnapshot() {
  return false
}

export function AppearanceSettingsContent() {
  const t = useTranslations('appSettings.appearance')

  return (
    <div className="space-y-4">
      <section className="space-y-1">
        <h2 className="text-lg font-semibold text-foreground">{t('title')}</h2>
        <p className="text-sm leading-6 text-muted-foreground">{t('description')}</p>
      </section>

      <div className="grid gap-4 md:grid-cols-2">
        <ThemeCard />
        <LanguageCard />
        <ChatInputCard />
        <WorkNoticesCard />
        <PastConversationsCard />
        <ConversationMessagesCard />
      </div>
    </div>
  )
}

function ThemeCard() {
  const { theme, setTheme } = useTheme()
  const t = useTranslations('appSettings.appearance.theme')
  const hydrated = useSyncExternalStore(
    subscribeHydration,
    getHydratedSnapshot,
    getServerHydratedSnapshot,
  )

  const themes = [
    { value: 'light', label: t('light'), icon: SunIcon },
    { value: 'dark', label: t('dark'), icon: MoonIcon },
    { value: 'system', label: t('system'), icon: MonitorIcon },
  ] as const

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <PaletteIcon className="size-4" aria-hidden />
          {t('title')}
        </CardTitle>
        <CardDescription>{t('description')}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-2">
        {themes.map(({ value, label, icon: Icon }) => {
          const active = hydrated && theme === value
          return (
            <button
              key={value}
              type="button"
              aria-pressed={active}
              onClick={() => setTheme(value)}
              className={cn(
                'flex h-10 w-full items-center justify-between rounded-lg border px-3 text-sm font-medium transition-[background-color,border-color,color]',
                active
                  ? 'border-primary bg-primary/10 text-primary-foreground'
                  : 'border-border bg-background text-foreground hover:bg-muted',
              )}
            >
              <span className="flex items-center gap-2">
                <Icon className="size-4" aria-hidden />
                {label}
              </span>
              {active ? <CheckIcon className="size-4" aria-hidden /> : null}
            </button>
          )
        })}
      </CardContent>
    </Card>
  )
}

function LanguageCard() {
  const router = useRouter()
  const locale = useLocale()
  const t = useTranslations('appSettings.appearance.language')
  const currentLocale = isSupportedLocale(locale) ? locale : SUPPORTED_LOCALES[0]

  function changeLocale(nextLocale: string) {
    if (!isSupportedLocale(nextLocale) || nextLocale === currentLocale) return
    persistLocaleCookie(nextLocale)
    router.refresh()
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <GlobeIcon className="size-4" aria-hidden />
          {t('title')}
        </CardTitle>
        <CardDescription>{t('description')}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-2">
        {SUPPORTED_LOCALES.map((option) => {
          const active = option === currentLocale
          return (
            <button
              key={option}
              type="button"
              aria-pressed={active}
              onClick={() => changeLocale(option)}
              className={cn(
                'flex h-10 w-full items-center justify-between rounded-lg border px-3 text-sm font-medium transition-[background-color,border-color,color]',
                active
                  ? 'border-primary bg-primary/10 text-primary-foreground'
                  : 'border-border bg-background text-foreground hover:bg-muted',
              )}
            >
              <span>{t(option)}</span>
              {active ? <CheckIcon className="size-4" aria-hidden /> : null}
            </button>
          )
        })}
      </CardContent>
    </Card>
  )
}

const RUNNING_ENTER = ['queue', 'steer'] as const

/** What Enter does while the agent is working; Cmd/Ctrl+Enter always does the other one. */
function ChatInputCard() {
  const t = useTranslations('appSettings.appearance.chatInput')
  const current = useMySettingValue(CHAT_RUNNING_ENTER)
  const update = useUpdateMySettings()
  // Applying to the running work needs the feature; my saved choice stays shown either way.
  const steerBlock = useMySettingBlock(CHAT_STEER, 'user')
  const steerNoteId = useId()

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <KeyboardIcon className="size-4" aria-hidden />
          {t('title')}
        </CardTitle>
        <CardDescription>{t('description')}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-2">
        {RUNNING_ENTER.map((option) => {
          const active = current === option
          const blocked = option === 'steer' && steerBlock !== null
          return (
            <button
              key={option}
              type="button"
              aria-pressed={active}
              aria-describedby={blocked ? steerNoteId : undefined}
              disabled={current === undefined || update.isPending || blocked}
              data-testid={`running-enter-${option}`}
              onClick={() => {
                if (active) return
                update.mutate(
                  { [CHAT_RUNNING_ENTER]: option },
                  { onError: () => toast.error(t('failed')) },
                )
              }}
              className={cn(
                'flex h-10 w-full items-center justify-between rounded-lg border px-3 text-sm font-medium transition-[background-color,border-color,color] disabled:cursor-not-allowed disabled:opacity-60',
                active
                  ? 'border-primary bg-primary/10 text-primary-foreground'
                  : 'border-border bg-background text-foreground hover:bg-muted',
              )}
            >
              <span>{t(option)}</span>
              {active ? <CheckIcon className="size-4" aria-hidden /> : null}
            </button>
          )
        })}
        {steerBlock ? (
          <SettingBlockNote
            id={steerNoteId}
            block={steerBlock}
            className="text-xs"
            testId="running-enter-steer-reason"
          />
        ) : null}
      </CardContent>
    </Card>
  )
}

const WORK_NOTICES = ['all', 'needs_me', 'off'] as const

/** Which work notices reach my inbox; the approval inbox keeps every request either way. */
function WorkNoticesCard() {
  const t = useTranslations('appSettings.appearance.workNotices')
  const current = useMySettingValue(WORK_NOTICE_DELIVERY)
  const update = useUpdateMySettings()
  // The company or the organization has notices off: my choice is kept but nothing is sent.
  const block = useMySettingBlock(CHAT_WORK_NOTIFICATIONS, 'user')
  const noteId = useId()

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <BellIcon className="size-4" aria-hidden />
          {t('title')}
        </CardTitle>
        <CardDescription>{t('description')}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-2">
        {WORK_NOTICES.map((option) => {
          const active = current === option
          return (
            <button
              key={option}
              type="button"
              aria-pressed={active}
              aria-describedby={block ? noteId : undefined}
              disabled={current === undefined || update.isPending}
              data-testid={`work-notices-${option}`}
              onClick={() => {
                if (active) return
                update.mutate(
                  { [WORK_NOTICE_DELIVERY]: option },
                  { onError: () => toast.error(t('failed')) },
                )
              }}
              className={cn(
                'flex h-10 w-full items-center justify-between rounded-lg border px-3 text-sm font-medium transition-[background-color,border-color,color] disabled:cursor-not-allowed disabled:opacity-60',
                active
                  ? 'border-primary bg-primary/10 text-primary-foreground'
                  : 'border-border bg-background text-foreground hover:bg-muted',
              )}
            >
              <span>{t(option)}</span>
              {active ? <CheckIcon className="size-4" aria-hidden /> : null}
            </button>
          )
        })}
        {block ? (
          <SettingBlockNote
            id={noteId}
            block={block}
            className="text-xs"
            testId="work-notices-reason"
          />
        ) : null}
      </CardContent>
    </Card>
  )
}

/** My own switch for the agent reading my earlier conversations, where it is allowed at all. */
function PastConversationsCard() {
  const t = useTranslations('appSettings.appearance.pastConversations')
  const setting = useMySetting(CHAT_PAST_CONVERSATIONS)
  const update = useUpdateMySettings()
  // Off because of the company, the organization or the operator: nothing for me to choose.
  const block = useMySettingBlock(CHAT_PAST_CONVERSATIONS, 'user')
  const noteId = useId()

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <HistoryIcon className="size-4" aria-hidden />
          {t('title')}
        </CardTitle>
        <CardDescription>{t('description')}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-2">
        <label className="flex items-center justify-between gap-3 text-sm font-medium">
          {t('label')}
          <Switch
            aria-label={t('label')}
            aria-describedby={block ? noteId : undefined}
            // Locked by a layer above: show what I chose, which applies once it is allowed.
            checked={
              block && setting?.stored !== undefined
                ? setting.stored !== false
                : setting?.value === true
            }
            disabled={!setting || block !== null || update.isPending}
            data-testid="past-conversations-switch"
            onCheckedChange={(checked) =>
              update.mutate(
                // On again means "follow what the organization allows", not a value of my own.
                { [CHAT_PAST_CONVERSATIONS]: checked ? null : false },
                { onError: () => toast.error(t('failed')) },
              )
            }
          />
        </label>
        {block ? <SettingBlockNote id={noteId} block={block} className="text-xs" /> : null}
      </CardContent>
    </Card>
  )
}

/** My own switch for my conversations taking requests an agent sends from another one. */
function ConversationMessagesCard() {
  const t = useTranslations('appSettings.appearance.conversationMessages')
  const setting = useMySetting(CHAT_CONVERSATION_MESSAGES_RECEIVE)
  const update = useUpdateMySettings()
  // The feature it depends on is off above me: nothing for me to choose.
  const block = useMySettingBlock(CHAT_CONVERSATION_MESSAGES_RECEIVE, 'user')
  const noteId = useId()

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <MessagesSquareIcon className="size-4" aria-hidden />
          {t('title')}
        </CardTitle>
        <CardDescription>{t('description')}</CardDescription>
      </CardHeader>
      <CardContent className="space-y-2">
        <label className="flex items-center justify-between gap-3 text-sm font-medium">
          {t('label')}
          <Switch
            aria-label={t('label')}
            aria-describedby={block ? noteId : undefined}
            checked={
              block && setting?.stored !== undefined
                ? setting.stored === true
                : setting?.value === true
            }
            disabled={!setting || block !== null || update.isPending}
            data-testid="conversation-messages-receive-switch"
            onCheckedChange={(checked) =>
              update.mutate(
                { [CHAT_CONVERSATION_MESSAGES_RECEIVE]: checked },
                { onError: () => toast.error(t('failed')) },
              )
            }
          />
        </label>
        {block ? <SettingBlockNote id={noteId} block={block} className="text-xs" /> : null}
      </CardContent>
    </Card>
  )
}
