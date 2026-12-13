import { describe, expect, it } from 'vitest'
import { versionProtectedUrl } from '@moldy/room-client/protected-urls'

const base = 'https://api.example.test'
const version = (url: string) => versionProtectedUrl(url, base)

describe('protected file requests', () => {
  it.each([
    '/api/conversations/c/files/sub/한글 문서.png?variant=preview#image',
    '/api/agents/a/image?cv=1&cv=0',
    '/api/shares/s/artifacts/a/download',
    '/api/artifacts/a/content?version_id=abc&full_text=true',
    '/api/rooms/r/files/candidates/v/preview',
    '/api/uploads/u',
    '/api/uploads/u/metadata',
    '/api/artifacts/a/versions/v/resources',
    '/api/artifacts/a/edit-fields?version_id=v',
    '/api/conversations/c/working-document',
    '/api/auth/me/avatar-image',
    '/api/artifacts/a/proposals/p/preview',
  ])('versions only once and preserves the document reference %s', (path) => {
    const original = new URL(path, base)
    original.searchParams.set('cv', '2')
    expect(version(version(base + path))).toBe(original.href)
    expect(version(path)).toBe(original.href.slice(base.length))
  })
  it.each([
    '/api/health',
    '/api/documents/capabilities',
    '/api/agents/a/image/extra',
    'https://external.test/api/uploads/u',
    'blob:https://api.example.test/api/uploads/u',
    'data:text/plain,/api/uploads/u',
    '/office/assets/logo.webp',
    '//other.test/api/uploads/u',
    'https://invalid:port/api/uploads/u',
  ])('leaves %s alone', (url) => expect(version(url)).toBe(url))
  it('replaces the variant without changing a fragment or duplicating cv', () => {
    expect(
      versionProtectedUrl(
        '/api/conversations/c/files/x.png?variant=original&cv=1#x',
        base,
        'preview',
      ),
    ).toBe('/api/conversations/c/files/x.png?variant=preview&cv=2#x')
  })
})
