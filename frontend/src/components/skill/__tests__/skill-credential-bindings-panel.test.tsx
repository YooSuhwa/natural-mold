import { NextIntlClientProvider } from 'next-intl'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import enMessages from '../../../../messages/en.json'
import { render, screen, userEvent, waitFor, within } from '../../../../tests/test-utils'
import type { CredentialRequirement, SkillCredentialBinding } from '@/lib/types/marketplace'

import { SkillCredentialBindingsPanel } from '../skill-credential-bindings-panel'

const mockUseSkillCredentialRequirements = vi.fn()
const mockUseSkillCredentialBindings = vi.fn()
const mockSetBinding = vi.fn()
const mockDeleteBinding = vi.fn()
const mockUseCredentials = vi.fn()

vi.mock('@/components/credential/credential-picker', () => ({
  CredentialPicker: ({
    placeholder,
    onChange,
  }: {
    readonly placeholder: string
    readonly onChange: (next: string | null) => void
  }) => (
    <button type="button" onClick={() => onChange('credential-new')}>
      {placeholder}
    </button>
  ),
}))

vi.mock('@/components/credential/credential-create-modal', () => ({
  CredentialCreateModal: ({
    presetDefinitionKey,
    initialName,
    notice,
    onCreated,
  }: {
    readonly presetDefinitionKey?: string
    readonly initialName?: string
    readonly notice?: string
    readonly onCreated?: (credentialId: string) => void
  }) => (
    <div role="dialog" aria-label="new credential">
      <p>{`${presetDefinitionKey} / ${initialName} / ${notice}`}</p>
      <button type="button" onClick={() => onCreated?.('credential-created')}>
        save new credential
      </button>
    </div>
  ),
}))

vi.mock('@/lib/hooks/use-credentials', () => ({
  useCredentials: (...args: readonly unknown[]) => mockUseCredentials(...args),
}))

vi.mock('@/lib/hooks/use-skill-credential-bindings', async () => ({
  skillKeyUsable: (
    await vi.importActual<typeof import('@/lib/hooks/use-skill-credential-bindings')>(
      '@/lib/hooks/use-skill-credential-bindings',
    )
  ).skillKeyUsable,
  useSkillCredentialRequirements: (...args: readonly unknown[]) =>
    mockUseSkillCredentialRequirements(...args),
  useSkillCredentialBindings: (...args: readonly unknown[]) =>
    mockUseSkillCredentialBindings(...args),
  useSetSkillCredentialBinding: () => ({
    mutateAsync: mockSetBinding,
    isPending: false,
  }),
  useDeleteSkillCredentialBinding: () => ({
    mutateAsync: mockDeleteBinding,
    isPending: false,
  }),
}))

function buildRequirement(overrides: Partial<CredentialRequirement>): CredentialRequirement {
  return {
    key: 'weather_key',
    definition_key: 'weather_api',
    required: true,
    label: 'Weather API',
    description: '날씨 조회에 사용합니다.',
    fields: ['api_key'],
    injection: 'env',
    scope: 'user',
    ...overrides,
  }
}

function buildBinding(overrides: Partial<SkillCredentialBinding>): SkillCredentialBinding {
  return {
    id: 'binding-1',
    requirement_key: 'weather_key',
    credential_id: 'credential-1',
    scope: 'skill',
    created_at: '2026-06-01T00:00:00Z',
    updated_at: '2026-06-01T00:00:00Z',
    ...overrides,
  }
}

describe('SkillCredentialBindingsPanel', () => {
  beforeEach(() => {
    mockUseSkillCredentialRequirements.mockReset()
    mockUseSkillCredentialBindings.mockReset()
    mockSetBinding.mockReset()
    mockDeleteBinding.mockReset()
    mockUseCredentials.mockReset()
    mockUseCredentials.mockReturnValue({ data: undefined })
  })

  it('shows missing required credentials with per-requirement binding state', () => {
    mockUseSkillCredentialRequirements.mockReturnValue({
      data: [
        buildRequirement({ key: 'weather_key', required: true, definition_key: 'weather_api' }),
        buildRequirement({
          key: 'region_key',
          required: false,
          label: 'Region',
          definition_key: 'region_api',
        }),
      ],
      isLoading: false,
    })
    mockUseSkillCredentialBindings.mockReturnValue({
      data: [buildBinding({ requirement_key: 'region_key', credential_id: 'credential-region' })],
      isLoading: false,
    })

    render(<SkillCredentialBindingsPanel skillId="skill-1" />)

    expect(screen.getByText('필수 자격증명 1개 미연결')).toBeInTheDocument()

    const weatherRow = screen.getByText('Weather API').closest('div')
    if (weatherRow === null) {
      throw new Error('Weather requirement row was not rendered')
    }
    expect(within(weatherRow).getByText('필수')).toBeInTheDocument()
    expect(within(weatherRow).getByText('미연결')).toBeInTheDocument()
    expect(screen.getByText('weather_api')).toBeInTheDocument()

    const regionRow = screen.getByText('Region').closest('div')
    if (regionRow === null) {
      throw new Error('Region requirement row was not rendered')
    }
    expect(within(regionRow).getByText('선택')).toBeInTheDocument()
    expect(within(regionRow).getByText('연결됨')).toBeInTheDocument()
    expect(screen.getByText('region_api')).toBeInTheDocument()
  })

  it('shows an all-bound summary when every required credential is connected', () => {
    mockUseSkillCredentialRequirements.mockReturnValue({
      data: [buildRequirement({ key: 'weather_key', required: true })],
      isLoading: false,
    })
    mockUseSkillCredentialBindings.mockReturnValue({
      data: [buildBinding({ requirement_key: 'weather_key' })],
      isLoading: false,
    })

    render(<SkillCredentialBindingsPanel skillId="skill-1" />)

    expect(screen.getByText('필수 자격증명이 모두 연결되었습니다')).toBeInTheDocument()
    expect(screen.getByText('연결됨')).toBeInTheDocument()
  })

  it('tells the caller when a save starts, and then whether it was saved', async () => {
    const user = userEvent.setup()
    mockUseSkillCredentialRequirements.mockReturnValue({
      data: [buildRequirement({ key: 'weather_key', required: true })],
      isLoading: false,
    })
    mockUseSkillCredentialBindings.mockReturnValue({ data: [], isLoading: false })
    const saves: Promise<boolean>[] = []
    let finish: (value: unknown) => void = () => {}
    mockSetBinding.mockRejectedValueOnce(new Error('no'))

    render(
      <SkillCredentialBindingsPanel
        skillId="skill-1"
        onBindingSave={(saved) => {
          saves.push(saved)
        }}
      />,
    )
    await user.click(screen.getByRole('button', { name: '자격증명 선택' }))
    await waitFor(() => expect(saves).toHaveLength(1))
    await expect(saves[0]).resolves.toBe(false)

    mockSetBinding.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = resolve
      }),
    )
    await user.click(screen.getByRole('button', { name: '자격증명 선택' }))

    expect(saves).toHaveLength(2)
    const second = vi.fn()
    void saves[1].then(second)
    await Promise.resolve()
    expect(second).not.toHaveBeenCalled()
    finish({})
    await expect(saves[1]).resolves.toBe(true)
    expect(mockSetBinding).toHaveBeenLastCalledWith({
      requirementKey: 'weather_key',
      credentialId: 'credential-new',
    })
  })

  it('registers a new key for a requirement and binds it when the caller allows it (3-6)', async () => {
    const user = userEvent.setup()
    mockUseSkillCredentialRequirements.mockReturnValue({
      data: [buildRequirement({ key: 'weather_key', required: true })],
      isLoading: false,
    })
    mockUseSkillCredentialBindings.mockReturnValue({ data: [], isLoading: false })
    mockSetBinding.mockResolvedValue({})
    const saves: Promise<boolean>[] = []

    render(
      <SkillCredentialBindingsPanel
        skillId="skill-1"
        allowCreate
        createNotice="키는 채팅에 붙여 넣지 마세요."
        onBindingSave={(saved) => {
          saves.push(saved)
        }}
      />,
    )
    await user.click(screen.getByRole('button', { name: 'Weather API 새로 등록' }))

    const created = screen.getByRole('dialog', { name: 'new credential' })
    expect(
      within(created).getByText('weather_api / Weather API / 키는 채팅에 붙여 넣지 마세요.'),
    ).toBeInTheDocument()
    await user.click(within(created).getByRole('button', { name: 'save new credential' }))

    await waitFor(() => expect(saves).toHaveLength(1))
    await expect(saves[0]).resolves.toBe(true)
    expect(mockSetBinding).toHaveBeenCalledWith({
      requirementKey: 'weather_key',
      credentialId: 'credential-created',
    })
    expect(screen.queryByRole('dialog', { name: 'new credential' })).toBeNull()
  })

  it('offers no new registration where the caller does not ask for it', () => {
    mockUseSkillCredentialRequirements.mockReturnValue({
      data: [buildRequirement({ key: 'weather_key', required: true })],
      isLoading: false,
    })
    mockUseSkillCredentialBindings.mockReturnValue({ data: [], isLoading: false })

    render(<SkillCredentialBindingsPanel skillId="skill-1" />)

    expect(screen.queryByRole('button', { name: /새로 등록/ })).toBeNull()
  })

  it.each([
    ['is not active', { status: 'auth_needed' }, '인증 필요'],
    ['is of another kind', { definition_key: 'other_api' }, '미연결'],
    ['is a system key', { is_system: true }, '미연결'],
  ])(
    'counts a binding whose key %s as missing where only usable keys count (3-6)',
    (_case, overrides, rowLabel) => {
      mockUseSkillCredentialRequirements.mockReturnValue({
        data: [buildRequirement({ key: 'weather_key', required: true })],
        isLoading: false,
      })
      mockUseSkillCredentialBindings.mockReturnValue({
        data: [buildBinding({ requirement_key: 'weather_key', credential_id: 'credential-1' })],
        isLoading: false,
      })
      mockUseCredentials.mockReturnValue({
        data: [
          {
            id: 'credential-1',
            name: 'Weather',
            definition_key: 'weather_api',
            status: 'active',
            is_system: false,
            ...overrides,
          },
        ],
      })

      render(<SkillCredentialBindingsPanel skillId="skill-1" usableOnly />)

      expect(mockUseCredentials).toHaveBeenLastCalledWith(true)
      expect(screen.getByText('필수 자격증명 1개 미연결')).toBeInTheDocument()
      expect(screen.getByText(rowLabel)).toBeInTheDocument()
      expect(screen.queryByText('연결됨')).toBeNull()
    },
  )

  it.each([
    ['expired', '만료됨'],
    ['auth_needed', '인증 필요'],
    ['disabled', '비활성'],
  ])(
    'names the state of a bound %s key instead of calling it not connected where only usable keys count',
    (status, label) => {
      mockUseSkillCredentialRequirements.mockReturnValue({
        data: [buildRequirement({ key: 'weather_key', required: true })],
        isLoading: false,
      })
      mockUseSkillCredentialBindings.mockReturnValue({
        data: [buildBinding({ requirement_key: 'weather_key', credential_id: 'credential-1' })],
        isLoading: false,
      })
      mockUseCredentials.mockReturnValue({
        data: [
          {
            id: 'credential-1',
            name: 'Weather',
            definition_key: 'weather_api',
            status,
            is_system: false,
          },
        ],
      })

      render(<SkillCredentialBindingsPanel skillId="skill-1" usableOnly />)

      const row = screen.getByText('Weather API').closest('div')
      if (row === null) throw new Error('Weather requirement row was not rendered')
      expect(within(row).getByText(label)).toHaveAttribute('data-status', status)
      expect(within(row).queryByText('미연결')).toBeNull()
      expect(screen.getByText('필수 자격증명 1개 미연결')).toBeInTheDocument()
    },
  )

  it('leaves out its own title and description where the caller explains the keys itself', () => {
    mockUseSkillCredentialRequirements.mockReturnValue({
      data: [buildRequirement({ key: 'weather_key', required: true })],
      isLoading: false,
    })
    mockUseSkillCredentialBindings.mockReturnValue({ data: [], isLoading: false })

    const { unmount } = render(<SkillCredentialBindingsPanel skillId="skill-1" />)
    expect(screen.getByText('자격증명 연결')).toBeInTheDocument()
    expect(
      screen.getByText(
        '이 스킬이 실행될 때 사용할 자격증명을 선택하세요. 변경사항은 다음 실행부터 적용됩니다.',
      ),
    ).toBeInTheDocument()
    unmount()

    render(<SkillCredentialBindingsPanel skillId="skill-1" showIntro={false} />)
    expect(screen.queryByText('자격증명 연결')).toBeNull()
    expect(screen.queryByText(/변경사항은 다음 실행부터 적용됩니다/)).toBeNull()
    expect(screen.getByText('Weather API')).toBeInTheDocument()
  })

  it('names what a new registration adds in English', () => {
    mockUseSkillCredentialRequirements.mockReturnValue({
      data: [buildRequirement({ key: 'weather_key', required: true })],
      isLoading: false,
    })
    mockUseSkillCredentialBindings.mockReturnValue({ data: [], isLoading: false })

    render(
      <NextIntlClientProvider locale="en" messages={enMessages}>
        <SkillCredentialBindingsPanel skillId="skill-1" allowCreate />
      </NextIntlClientProvider>,
    )

    expect(
      screen.getByRole('button', { name: 'Register a new key for Weather API' }),
    ).toHaveTextContent('Register a new key')
  })

  it('does not call a bound key connected while the keys are not known where only usable keys count', () => {
    mockUseSkillCredentialRequirements.mockReturnValue({
      data: [
        buildRequirement({ key: 'weather_key', required: true }),
        buildRequirement({ key: 'map_key', required: true, label: 'Map API' }),
      ],
      isLoading: false,
    })
    mockUseSkillCredentialBindings.mockReturnValue({
      data: [buildBinding({ requirement_key: 'weather_key', credential_id: 'credential-1' })],
      isLoading: false,
    })
    mockUseCredentials.mockReturnValue({ data: undefined })

    const { unmount } = render(<SkillCredentialBindingsPanel skillId="skill-1" usableOnly />)

    expect(screen.queryByText('연결됨')).toBeNull()
    expect(screen.getByText('미연결')).toBeInTheDocument()
    expect(screen.getByText('필수 자격증명 1개 미연결')).toBeInTheDocument()
    unmount()

    mockUseSkillCredentialRequirements.mockReturnValue({
      data: [buildRequirement({ key: 'weather_key', required: true })],
      isLoading: false,
    })
    render(<SkillCredentialBindingsPanel skillId="skill-1" usableOnly />)

    expect(screen.queryByText('연결됨')).toBeNull()
    expect(screen.queryByText('필수 자격증명이 모두 연결되었습니다')).toBeNull()
  })

  it('keeps showing a usable bound key as connected, and reads no keys elsewhere', () => {
    mockUseSkillCredentialRequirements.mockReturnValue({
      data: [buildRequirement({ key: 'weather_key', required: true })],
      isLoading: false,
    })
    mockUseSkillCredentialBindings.mockReturnValue({
      data: [buildBinding({ requirement_key: 'weather_key', credential_id: 'credential-1' })],
      isLoading: false,
    })
    mockUseCredentials.mockReturnValue({
      data: [
        {
          id: 'credential-1',
          name: 'Weather',
          definition_key: 'weather_api',
          status: 'active',
          is_system: false,
        },
      ],
    })

    const { unmount } = render(<SkillCredentialBindingsPanel skillId="skill-1" usableOnly />)
    expect(screen.getByText('필수 자격증명이 모두 연결되었습니다')).toBeInTheDocument()
    unmount()

    mockUseCredentials.mockReturnValue({ data: [] })
    render(<SkillCredentialBindingsPanel skillId="skill-1" />)

    expect(mockUseCredentials).toHaveBeenLastCalledWith(false)
    expect(screen.getByText('필수 자격증명이 모두 연결되었습니다')).toBeInTheDocument()
  })
})
