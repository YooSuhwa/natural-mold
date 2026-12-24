import { randomUUID } from 'node:crypto'

const setup = {
  SKILL_INSPECTOR_IMAGE: [
    'bash docker/skill-inspector/prepare-ci.sh (Linux x86-64)',
    'bash docker/skill-inspector/install.sh <wheel-directory> (ARM64)',
  ].join(' or '),
  SKILL_SANDBOX_IMAGE:
    'docker build --iidfile docker/skill-sandbox/e2e-image.id -f docker/skill-sandbox/Dockerfile .',
}

export async function installDocumentSkill({ api, expect, state }) {
  const missing = Object.keys(setup).filter((name) => !state[name])
  if (missing.length) {
    throw new Error(
      [
        'This run was started without a local image that the document skill needs. From the repo root:',
        ...missing.map((name) => `  ${setup[name]}`),
        'Then stop this run and start a new one with up.sh. See "Images" in docs/e2e-coverage.md.',
      ].join('\n'),
    )
  }

  const items = await api.get(
    '/api/marketplace/items?resource_type=skill&source_kind=system_seed&limit=200',
  )
  const item = items.find(({ slug }) => slug === 'docx-document')
  if (!item) throw new Error('docx-document system skill is not seeded')
  const { latest_version: version } = await api.get(`/api/marketplace/items/${item.id}`)
  const request = { item_id: item.id, version_id: version.id, install_mode: 'reuse_or_update' }
  const once = () => ({ 'Idempotency-Key': randomUUID() })

  let intake
  await expect
    .poll(
      async () => {
        try {
          intake = await api.post('/api/skill-intakes/marketplace', request, once())
          return 'accepted'
        } catch (error) {
          return String(error)
        }
      },
      { timeout: 60_000 },
    )
    .toBe('accepted')
  await expect
    .poll(
      async () => {
        intake = await api.get(`/api/skill-intakes/${intake.id}`)
        return intake.state
      },
      { timeout: 60_000 },
    )
    .not.toBe('inspecting')
  expect(intake).toMatchObject({
    state: 'ready',
    inspection: { complete: true, missing_checks: [] },
  })

  const { allowed_actions: actions, decision_digest, report_digest } = intake
  const installed = await api.post(
    `/api/skill-intakes/${intake.id}/commit`,
    { decision_digest, report_digest, confirmed: actions.includes('confirm_and_commit') },
    once(),
  )
  return installed.skill_id
}
