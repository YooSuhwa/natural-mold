import { buffer } from 'node:stream/consumers'
import JSZip from 'jszip'
import { API_BASE, apiDeleteOk, expect, loginApi, test } from './fixtures'
import { registerOrgMember } from './helpers/member-session'
import { DOCX_SKILL_SLUG, installDocxSkill } from './langgraph-v3-helpers'

test.describe('Skill package export', () => {
  test('downloads the portable skill archive from the package detail footer', async ({
    page,
    request,
  }, testInfo) => {
    const member = await registerOrgMember(page, request, await loginApi(request))
    const headers = { 'X-CSRF-Token': member.csrf_token }
    const { installationId, skillId } = await installDocxSkill(page.request, headers)
    try {
      await page.goto(`/skills/${skillId}/settings`)
      await expect(page.getByTestId('studio-context-bar')).toContainText(DOCX_SKILL_SLUG)
      const exportAction = page.getByRole('button', { name: '.skill 내보내기' })
      await expect(exportAction).toHaveAttribute(
        'href',
        `${API_BASE}/api/skills/${skillId}/export?cv=2`,
      )
      const [download] = await Promise.all([page.waitForEvent('download'), exportAction.click()])
      expect(download.suggestedFilename()).toBe(`${DOCX_SKILL_SLUG}.skill`)
      const zip = await JSZip.loadAsync(await buffer(await download.createReadStream()), { checkCRC32: true })
      const source = await zip.file(`${DOCX_SKILL_SLUG}/SKILL.md`)?.async('string')
      expect(source).toContain(`name: ${DOCX_SKILL_SLUG}`)
      expect(zip.file(/\/scripts\/.+/).length).toBeGreaterThan(0)
      expect(zip.file(/\/evals\//)).toHaveLength(0)
      await page.screenshot({ path: testInfo.outputPath('package-export-footer.png') })
    } finally {
      await apiDeleteOk(
        page.request,
        `${API_BASE}/api/marketplace/installations/${installationId}?delete_resource=true`,
        headers,
      )
    }
  })
})
