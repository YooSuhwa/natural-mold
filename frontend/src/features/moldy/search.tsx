'use client'

import { useContext, useEffect, useRef, useState } from 'react'
import { useSearchReturn, useResultFocus } from './search-position'
import { MainChangesLocked, type MenuPanel } from './home-panels'
import Link from 'next/link'
import { ResourceLink, type CreatedAgent, type LinkTarget } from './resource-link'
import { onLinkRequired, type LinkRequired } from '@/lib/ag-ui/moldy-link-required'
import { HistoryPanel } from './history'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { Delegation, type ResearchContext } from './delegation'
import { useTranslations } from 'next-intl'
import { useInfiniteQuery } from '@tanstack/react-query'
import { SearchIcon } from 'lucide-react'
import { ApiErrorState } from '@/components/shared/api-error-state'
import { Button, buttonVariants } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetDescription,
  SheetTrigger,
} from '@/components/ui/sheet'
import { Skeleton } from '@/components/ui/skeleton'
import { MemberBudget } from '@/components/usage/member-budget'
import { apiFetch } from '@/lib/api/client'
import { CHAT_PAST_CONVERSATIONS, useMySettings } from '@/lib/hooks/use-feature-settings'
import { useMyUsageBudget } from '@/lib/hooks/use-my-usage'
import { moldyQueryKeys } from '@/lib/query-keys/moldy'

type Props = {
  owner: string
  orgId: string
  conversation: string | null
  research?: ResearchContext
  main?: MainContext
}
type Candidate = {
  kind: 'agent' | 'skill' | 'room' | 'tool' | 'mcp_tool' | 'conversation'
  id: string
  label: string
  subtitle: string | null
  evidence_ref?: string | null
  allowed_intents: string[]
  revision: string
  url: string
}
type Page = { items: Candidate[]; next_cursor: string | null }

export function ConnectionSheet({ panel, ...props }: Props & { panel: MenuPanel }) {
  const t = useTranslations('moldyHome.nav')
  const [open, setOpen] = useState(false)
  const locked = useContext(MainChangesLocked)
  return (
    <Sheet handle={panel.handle} open={open} onOpenChange={setOpen}>
      <SheetContent
        data-moldy-pilot="home"
        finalFocus={panel.focus}
        className="w-full overflow-y-auto sm:max-w-md"
      >
        <SheetHeader>
          <SheetTitle>{t('manage')}</SheetTitle>
          <SheetDescription>{t('manageHelp')}</SheetDescription>
        </SheetHeader>
        {open &&
          (locked ? (
            <p role="status" className="px-4">
              {t('locked')}
            </p>
          ) : (
            <Directory {...props} />
          ))}
      </SheetContent>
    </Sheet>
  )
}

export function SearchSheet(props: Props) {
  const locked = useContext(MainChangesLocked)
  const t = useTranslations('moldyHome')
  const back = useSearchReturn(
    props.orgId,
    props.owner,
    JSON.stringify([props.conversation, props.main]),
  )
  const [history, setHistory] = useState(false)
  const [open, setOpen] = useState(!!back.position)
  const [required, setRequired] = useState<LinkRequired>()
  const { conversation, main } = props
  useEffect(
    () =>
      onLinkRequired((value) => {
        if (value.recipient && (!main || !conversation)) return
        if (conversation && conversation !== value.conversation) return
        if (
          main &&
          (main.main_conversation_id !== value.main.main_conversation_id ||
            main.main_generation !== value.main.main_generation ||
            main.context_revision !== value.main.context_revision ||
            main.checkpoint_id !== value.main.checkpoint_id)
        )
          return
        setRequired(value)
        setOpen(true)
      }),
    [conversation, main],
  )
  return (
    <Sheet
      open={open}
      onOpenChange={(value) => {
        if (!value) {
          back.reset()
          setRequired(undefined)
        }
        setOpen(value)
      }}
    >
      <SheetTrigger render={<Button variant="ghost" aria-label={t('search')} />}>
        <SearchIcon aria-hidden />
        <span className="hidden md:inline">{t('search')}</span>
      </SheetTrigger>
      <SheetContent data-moldy-pilot="home" className="w-full overflow-y-auto sm:max-w-md">
        <SheetHeader>
          <SheetTitle>
            {t(
              required?.recipient
                ? 'resourceLink.manage'
                : required
                  ? 'resourceLink.requiredTitle'
                  : 'search',
            )}
          </SheetTitle>
          <SheetDescription>
            {required?.recipient
              ? t('resourceLink.pairHelp')
              : required
                ? t('resourceLink.requiredHelp')
                : history
                  ? t('history.help')
                  : t('searchHelp')}
          </SheetDescription>
        </SheetHeader>
        {required && locked && (
          <p role="status" className="px-4">
            {t('nav.locked')}
          </p>
        )}
        {required && !locked && (
          <div className="px-4">
            <ResourceLink
              main={required.main}
              conversation={required.conversation}
              target={required.target}
              recipient={required.recipient}
              kind={required.recipient ? 'skill' : 'mcp_tool'}
              revision={required.revision}
              key={JSON.stringify([
                required.main,
                required.target,
                required.revision,
                required.recipient,
              ])}
            />
          </div>
        )}
        {!required && props.conversation && props.main && (
          <div className="flex flex-wrap gap-2 px-4 pb-2">
            <Button
              aria-pressed={!history}
              variant={history ? 'outline' : 'default'}
              onClick={() => setHistory(false)}
            >
              {t('history.resources')}
            </Button>
            <Button
              aria-pressed={history}
              variant={!history ? 'outline' : 'default'}
              onClick={() => {
                back.reset()
                setHistory(true)
              }}
            >
              {t('history.open')}
            </Button>
          </div>
        )}
        {open &&
          !required &&
          (history && props.conversation && props.main ? (
            <HistoryPanel
              owner={props.owner}
              orgId={props.orgId}
              main={props.main}
              conversation={props.conversation}
            />
          ) : (
            <Directory
              back={back}
              orgId={props.orgId}
              owner={props.owner}
              conversation={props.conversation}
            />
          ))}
      </SheetContent>
    </Sheet>
  )
}

export function Directory({
  owner,
  orgId,
  conversation,
  research,
  main,
  created,
  recipient,
  back,
}: Props & {
  created?: CreatedAgent
  recipient?: LinkTarget
  back?: ReturnType<typeof useSearchReturn>
}) {
  const t = useTranslations('moldyHome')
  const [selected, select] = useState<Candidate>()
  const skillOnly = !!(created || recipient)
  const root = useRef<HTMLDivElement>(null)
  const [text, setText] = useState(back?.position?.query ?? '')
  const [query, setQuery] = useState(back?.position?.query ?? '')
  const [composing, setComposing] = useState(false)
  useEffect(() => {
    if (composing) return
    const timer = setTimeout(() => setQuery(text), 150)
    return () => clearTimeout(timer)
  }, [text, composing])
  const pending = composing || query !== text
  const search = useInfiniteQuery({
    queryKey: recipient
      ? moldyQueryKeys.recipientSkills(
          orgId,
          owner,
          conversation,
          recipient.id,
          recipient.revision,
          query,
        )
      : created
        ? moldyQueryKeys.createdSkills(orgId, owner, conversation, created.workId, query)
        : moldyQueryKeys.search(orgId, owner, conversation, query),
    enabled: !pending && !selected,
    queryFn: ({ signal, pageParam }) =>
      apiFetch<Page>('/api/moldy/candidates/search', {
        method: 'POST',
        body: JSON.stringify({
          trigger: '+',
          kinds: skillOnly ? ['skill'] : undefined,
          query,
          intent_hint: 'view',
          conversation_id: conversation,
          cursor: pageParam,
        }),
        signal,
      }),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_cursor,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
    retry: false,
    gcTime: 0,
  })
  useResultFocus(pending ? undefined : back?.position, root, query, search)
  const items = search.data?.pages
    .flatMap((page) => page.items)
    .filter(
      (item) =>
        item.allowed_intents.includes('view') &&
        (!skillOnly || (item.kind === 'skill' && item.allowed_intents.includes('review_link'))),
    )
  const labels = new Map<string, number>()
  for (const item of items ?? []) {
    const key = item.kind + ':' + item.label
    labels.set(key, (labels.get(key) ?? 0) + 1)
  }
  if (selected && main && conversation)
    return (
      <>
        <div className="grid gap-2 px-4">
          <Button variant="ghost" onClick={() => select(undefined)}>
            {t('resourceLink.back')}
          </Button>
          <p className="break-all">
            {t('resourceLink.forAgent', { name: selected.label, id: selected.id.slice(0, 8) })}
          </p>
        </div>
        <Directory
          key={selected.id + selected.revision}
          owner={owner}
          orgId={orgId}
          conversation={conversation}
          main={main}
          recipient={{ id: selected.id, revision: selected.revision }}
        />
      </>
    )
  return (
    <div ref={root} className="flex min-w-0 flex-col gap-4 px-4 pb-4">
      <Input
        type="search"
        aria-label={t(skillOnly ? 'resourceLink.findSkill' : 'searchLabel')}
        placeholder={t(skillOnly ? 'resourceLink.findSkill' : 'searchLabel')}
        maxLength={120}
        value={text}
        onCompositionStart={() => setComposing(true)}
        onCompositionEnd={() => setComposing(false)}
        onChange={(event) => {
          back?.reset()
          setText(event.target.value)
        }}
      />
      {pending || search.isPending || search.isRefetching ? (
        <Skeleton className="h-14 w-full" />
      ) : search.isError ? (
        <ApiErrorState error={search.error} onRetry={() => void search.refetch()} />
      ) : !items?.length ? (
        <div role="status" className="space-y-2 text-muted-foreground">
          <p>{t('searchEmpty')}</p>
        </div>
      ) : (
        <ul className="divide-y">
          {items.map((item) => (
            <li key={item.kind + item.id}>
              <Link
                prefetch={false}
                href={item.url}
                data-result={item.kind + ':' + item.id}
                onClick={(event) => back?.save(event, query, search.data?.pages.length ?? 1)}
                className="block py-3 hover:underline"
              >
                <span className="block text-xs text-muted-foreground">
                  {t(`kinds.${item.kind}`)}
                  {(labels.get(item.kind + ':' + item.label) ?? 0) > 1 && (
                    <span className="ml-1 font-mono">{item.id.slice(0, 6)}</span>
                  )}
                </span>
                <span className="block truncate font-medium">{item.label}</span>
                {item.subtitle && (
                  <span className="line-clamp-2 break-words text-sm text-muted-foreground">
                    {item.subtitle}
                  </span>
                )}
              </Link>
              {item.kind === 'agent' && item.evidence_ref && (
                <Link
                  prefetch={false}
                  className={buttonVariants({ variant: 'link' })}
                  data-slot="button"
                  data-result={'title:' + item.id + ':' + item.evidence_ref}
                  onClick={(event) => back?.save(event, query, search.data?.pages.length ?? 1)}
                  href={`/agents/${item.id}/conversations/${item.evidence_ref}`}
                >
                  {t('matchingTitle')}
                </Link>
              )}
              {main &&
                conversation &&
                (item.kind === 'skill' || item.kind === 'mcp_tool') &&
                item.allowed_intents.includes('review_link') && (
                  <ResourceLink
                    created={created}
                    recipient={recipient}
                    key={JSON.stringify([main, conversation, item.kind, item.id, item.revision])}
                    main={main}
                    conversation={conversation}
                    kind={item.kind}
                    target={item.id}
                    revision={item.revision}
                    refresh={() => {
                      void search.refetch()
                    }}
                  />
                )}
              {item.kind === 'agent' &&
                main &&
                conversation &&
                item.allowed_intents.includes('review_link') && (
                  <Button variant="outline" onClick={() => select(item)}>
                    {t('resourceLink.manage')}
                  </Button>
                )}
              {item.kind === 'agent' && research && (
                <Delegation
                  key={JSON.stringify([
                    item.id,
                    research.source,
                    research.execution,
                    research.main,
                  ])}
                  {...research}
                  target={item.id}
                />
              )}
            </li>
          ))}
        </ul>
      )}
      {!skillOnly && !pending && query.trim() && search.isSuccess && <PastConversationNote />}
      {!pending && !search.isError && search.hasNextPage && (
        <Button
          variant="outline"
          disabled={search.isFetching}
          onClick={() => void search.fetchNextPage()}
        >
          {t('searchMore')}
        </Button>
      )}
      {!skillOnly && <DirectoryLinks />}
    </div>
  )
}

function PastConversationNote() {
  const t = useTranslations('moldyHome')
  const settings = useMySettings()
  const past = settings.data?.settings?.find((row) => row.key === CHAT_PAST_CONVERSATIONS)
  if (!settings.isSuccess || past?.value !== false) return null
  return (
    <p>
      {t('pastSearchOff')}{' '}
      <Link href="/agents" prefetch={false} className="underline">
        {t('agents')}
      </Link>
    </p>
  )
}

function DirectoryLinks() {
  const budget = useMyUsageBudget()
  const t = useTranslations('moldyHome')
  return (
    <>
      <div className="flex flex-wrap gap-2">
        <Link
          data-slot="button"
          href="/approvals"
          className={buttonVariants({ variant: 'outline' })}
        >
          {t('approvals')}
        </Link>
        <Link
          data-slot="button"
          href="/settings/usage"
          className={buttonVariants({ variant: 'outline' })}
        >
          {t('usage')}
        </Link>
      </div>
      <MemberBudget query={budget} showMonth />
    </>
  )
}
