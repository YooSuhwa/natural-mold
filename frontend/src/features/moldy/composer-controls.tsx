'use client'

import { useId, useState } from 'react'
import { useTranslations } from 'next-intl'
import { Button } from '@/components/ui/button'
import {
  Popover,
  PopoverTrigger,
  PopoverContent,
  PopoverDescription,
} from '@/components/ui/popover'
import { Select, SelectContent, SelectItem } from '@/components/ui/select'
import type { MainContext } from '@/lib/ag-ui/moldy-agent-input'
import { AccessChoice, AccessNotice } from './access-choice'
import type { MainAccess } from './main-access'
import { MainModelChoice, ModelTrigger } from './model-choice'

type ModelScope = {
  main?: MainContext
  home?: ComposerSettings['home']
  busy?: boolean
  separate: boolean
}

export function useModelProposal({ main, home, busy, separate }: ModelScope) {
  const scope =
    !separate && !busy && main && home?.execution_conversation_id && home.model_selection
      ? JSON.stringify([home.execution_conversation_id, main, home.model_selection])
      : undefined
  const [choice, setChoice] = useState<{ scope: string; id: string } | null>(null)
  const current = home?.models[0]?.id
  const candidate =
    choice && choice.scope === scope && choice.id !== current
      ? home?.model_options?.find((model) => model.id === choice.id)
      : undefined
  if (choice && !candidate) setChoice(null)
  return {
    scope,
    candidate,
    choose: (id: string | null) => setChoice(id && scope && id !== current ? { scope, id } : null),
  }
}

export type ComposerSettings = {
  access: MainAccess
  proposal: ReturnType<typeof useModelProposal>
  main?: MainContext
  organization: string
  user: string
  home: {
    models: { id: string; display_name: string }[]
    model_options?: { id: string; display_name: string }[]
    execution_conversation_id: string | null
    model_selection?: string
  }
  disabled: boolean
}

function Model({
  home,
  access,
  proposal,
  main,
  disabled,
  initial,
  separate,
  busyReasonId,
}: ComposerSettings & {
  busyReasonId?: string
  initial?: { model: string; choose: (value: string) => void }
  separate?: boolean
}) {
  const t = useTranslations('moldyHome')
  const copy = useTranslations('moldyHome.access')
  const hint = useId()
  const conversation = home.execution_conversation_id
  const current = home.models[0]
  if (!separate && main && conversation && home.model_options?.length && home.model_selection) {
    return (
      <MainModelChoice
        key={proposal.scope}
        candidate={proposal.candidate}
        choose={proposal.choose}
        busyReasonId={busyReasonId}
        current={current?.id}
        options={home.model_options}
        selection={home.model_selection}
        conversation={conversation}
        main={main}
        disabled={disabled || access.changing}
        refresh={access.refresh}
        onSaving={access.setModelSaving}
        onChange={access.changed}
      />
    )
  }
  if (!current) return null
  const auto = !!initial && !conversation
  const selected = initial && home.models.find((item) => item.id === initial.model)
  const name = (selected || current).display_name
  const description = copy(auto ? 'next' : 'current', { name })
  if (auto && home.models.length > 1) {
    return (
      <>
        <span id={hint} className="sr-only">
          {description}
        </span>
        <Select
          value={selected ? initial.model : 'auto'}
          disabled={disabled}
          onValueChange={(value) => {
            if (value) initial.choose(value)
          }}
          items={[
            { value: 'auto', label: copy('auto') },
            ...home.models.map((item) => ({ value: item.id, label: item.display_name })),
          ]}
        >
          <ModelTrigger
            label={t('model')}
            descriptionId={hint}
            value={selected ? name : copy('auto')}
            hint={description}
          />
          <SelectContent
            side="top"
            align="start"
            alignItemWithTrigger={false}
            className="w-fit max-w-full data-closed:hidden"
          >
            <SelectItem value="auto" className="min-h-11 whitespace-normal break-words">
              {copy('auto')} · {current.display_name}
            </SelectItem>
            {home.models.map((item) => (
              <SelectItem
                key={item.id}
                value={item.id}
                className="min-h-11 whitespace-normal break-all"
              >
                {item.display_name}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </>
    )
  }
  return (
    <Popover>
      <PopoverTrigger
        render={
          <Button
            type="button"
            variant="ghost"
            data-model-control
            aria-label={copy('fixed', { name })}
            className="min-h-11 min-w-0 max-w-40 px-2"
          />
        }
      >
        <span className="truncate">
          {auto ? copy('auto') + ' · ' : ''}
          {name}
        </span>
      </PopoverTrigger>
      <PopoverContent className="w-60 p-3">
        <PopoverDescription className="text-sm break-all">{description}</PopoverDescription>
      </PopoverContent>
    </Popover>
  )
}

export function ComposerControls(
  props: ComposerSettings & {
    initial?: { model: string; choose: (value: string) => void }
    separate?: boolean
  },
) {
  const { access, organization, user, home, disabled, separate } = props
  const t = useTranslations('moldyHome.access')
  const modelText = useTranslations('moldyHome')
  const hint = useId()
  const locked =
    !separate &&
    props.main &&
    home.execution_conversation_id &&
    home.model_options?.length &&
    home.model_selection &&
    access.view?.model_busy
  return (
    <>
      <div
        data-main-settings
        aria-busy={!separate && access.changing}
        className="flex min-w-0 max-w-full flex-wrap items-center gap-0.5 text-muted-foreground"
      >
        <Model {...props} busyReasonId={locked ? hint : undefined} />
        {!separate && (
          <AccessChoice
            access={access}
            organization={organization}
            user={user}
            disabled={disabled || !!props.proposal.candidate}
          />
        )}
      </div>
      {props.initial &&
        !home.execution_conversation_id &&
        props.initial.model === 'auto' &&
        home.models.length > 1 && (
          <span className="order-last w-full px-2 text-xs break-all text-muted-foreground">
            {t('next', { name: home.models[0].display_name })}
          </span>
        )}
      {locked ? (
        <p
          id={hint}
          role="status"
          data-main-model-notice
          className="w-full min-w-0 px-2 text-xs text-muted-foreground"
        >
          {modelText('busyModel')}
        </p>
      ) : null}
      {!separate && <AccessNotice access={access} />}
    </>
  )
}
