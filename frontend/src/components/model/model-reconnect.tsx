'use client'

import { useState } from 'react'
import { useTranslations } from 'next-intl'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { DialogShell } from '@/components/shared/dialog-shell'
import { credentialDefinition, hasChatOutput } from '@/lib/utils/credential-resolution'
import { CredentialCreateModal } from '@/components/credential/credential-create-modal'
import { CredentialDetailDialog } from '@/components/credential/credential-detail-dialog'
import { CredentialPicker } from '@/components/credential/credential-picker'
import { SkillCredentialBindingsPanel } from '@/components/skill/skill-credential-bindings-panel'
import { useModels } from '@/lib/hooks/use-models'
import { useAgent, useUpdateAgent } from '@/lib/hooks/use-agents'
import { agentCan } from '@/lib/authz/permissions'
import { useSession } from '@/lib/auth/session'
import { useChatConnectionAgentId } from '@/components/chat/connection/use-chat-connection-agent-id'
import { ModelAddDialog } from './model-add-dialog'

interface Props {
  agentId?: string
  skillId?: string
  disabled?: boolean
}

export function ModelReconnect({ agentId, skillId, disabled }: Props) {
  const t = useTranslations('model.connection')
  const [open, setOpen] = useState(false)
  const current = useChatConnectionAgentId()
  return (
    <>
      <Button
        type="button"
        size="sm"
        variant="outline"
        disabled={disabled}
        onClick={() => setOpen(true)}
      >
        {t('reconnect')}
      </Button>
      {open && !disabled && (
        <ConnectionDialog
          agentId={agentId ?? current}
          skillId={skillId}
          close={() => setOpen(false)}
        />
      )}
    </>
  )
}

function ConnectionDialog({ agentId, skillId, close }: Props & { close: () => void }) {
  const t = useTranslations('model.connection')
  const { data: user } = useSession()
  const [adding, setAdding] = useState(false)
  return (
    <DialogShell
      open
      onOpenChange={(next) => {
        if (!next) close()
      }}
      size="lg"
      height="compact"
    >
      <DialogShell.Header
        title={t(skillId ? 'image' : 'chat')}
        description={t(skillId ? 'imageHelp' : 'chatHelp')}
      />
      <DialogShell.Body className="space-y-4">
        {skillId ? (
          <SkillCredentialBindingsPanel
            skillId={skillId}
            agentId={agentId}
            allowCreate
            usableOnly
            showIntro={false}
          />
        ) : (
          <ChatConnection agentId={agentId ?? ''} close={close} />
        )}
        {user?.is_super_user && (
          <Button type="button" variant="outline" onClick={() => setAdding(true)}>
            {t('addModel')}
          </Button>
        )}
        {adding && <ModelAddDialog open onOpenChange={setAdding} />}
      </DialogShell.Body>
      <DialogShell.Footer>
        <Button type="button" variant="outline" onClick={close}>
          {t('back')}
        </Button>
      </DialogShell.Footer>
    </DialogShell>
  )
}

function ChatConnection({ agentId, close }: { agentId: string; close: () => void }) {
  const t = useTranslations('model.connection')
  const { data: agent, isLoading } = useAgent(agentId)
  const { data: models, isLoading: loadingModels } = useModels()
  const update = useUpdateAgent(agentId)
  const [selected, setSelected] = useState<string>()
  const [key, setKey] = useState<string | null>()
  const [create, setCreate] = useState(false)
  const [detail, setDetail] = useState(false)
  const choices = models?.filter((m) => m.is_visible && hasChatOutput(m)) ?? []
  const model = choices.find((m) => m.id === (selected ?? agent?.model?.id))
  const credential = key === undefined ? agent?.llm_credential_id : key
  const definition = model && credentialDefinition(model.provider)
  const edit = agent?.can_manage_model_connection === true && agentCan(agent, 'can_edit')
  async function save() {
    if (!model || !edit || update.isPending) return
    try {
      await update.mutateAsync({ model_id: model.id, llm_credential_id: credential ?? null })
      toast.success(t('saved'))
      close()
    } catch {
      toast.error(t('failed'))
    }
  }
  if (isLoading || loadingModels) return <p role="status">{t('loading')}</p>
  return (
    <div className="space-y-3">
      {edit ? (
        <>
          <Select
            value={model?.id ?? ''}
            onValueChange={(v) => {
              if (!v) return
              setSelected(v)
              setKey(null)
            }}
            disabled={update.isPending}
          >
            <SelectTrigger className="w-full" aria-label={t('select')}>
              <SelectValue placeholder={t('select')}>
                {model ? `${model.display_name} · ${model.provider}` : t('select')}
              </SelectValue>
            </SelectTrigger>
            <SelectContent>
              {choices.map((m) => (
                <SelectItem value={m.id} key={m.id}>
                  {m.display_name} · {m.provider}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {definition && (
            <CredentialPicker
              definitionKeys={[definition]}
              ariaLabel={t('key')}
              placeholder={t('automatic')}
              value={credential}
              onChange={setKey}
              disabled={update.isPending}
            />
          )}
        </>
      ) : (
        <p className="text-sm text-muted-foreground">{t('permission')}</p>
      )}
      <div className="flex flex-wrap gap-2">
        <Button
          type="button"
          variant="outline"
          onClick={() => setCreate(true)}
          disabled={update.isPending}
        >
          {t('newKey')}
        </Button>
        {edit && credential && (
          <Button type="button" variant="outline" onClick={() => setDetail(true)}>
            {t('manage')}
          </Button>
        )}
        {edit && (
          <Button type="button" disabled={!model || update.isPending} onClick={() => void save()}>
            {t('save')}
          </Button>
        )}
      </div>
      {create && (
        <CredentialCreateModal
          open
          onOpenChange={setCreate}
          chatOnly
          presetDefinitionKey={
            definition &&
            [
              'google_genai',
              'openai',
              'openai_compatible',
              'openrouter',
              'anthropic',
              'azure_openai',
            ].includes(definition)
              ? definition
              : undefined
          }
          initialData={
            definition === 'openai_compatible' && model?.base_url
              ? { base_url: model.base_url }
              : undefined
          }
          onCreated={(id) => {
            if (edit && definition) setKey(id)
          }}
          authorizeOAuth
        />
      )}
      {detail && credential && (
        <CredentialDetailDialog credentialId={credential} open onOpenChange={setDetail} />
      )}
    </div>
  )
}
