import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { SkillCollection } from '../api/types'
import { SkillsPane } from './SettingsPanes'

function collection(overrides: Partial<SkillCollection> = {}): SkillCollection {
  return {
    id: 'col-1',
    source: 'https://github.com/owner/repo',
    isUpload: false,
    name: 'owner/repo',
    updatedAt: new Date(Date.now() - 5 * 60 * 1000).toISOString(),
    skills: [{ name: 'alpha', description: 'the alpha skill', enabled: true, updatedAt: new Date().toISOString() }],
    ...overrides,
  }
}

function stubFetch(collections: SkillCollection[]) {
  const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(async (url) => {
    if (url === '/api/apps/skills') {
      return new Response(JSON.stringify(collections), { status: 200 })
    }
    if (url.endsWith('/upload')) {
      return new Response(JSON.stringify(collection()), { status: 200 })
    }
    return new Response('{}', { status: 404 })
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

function renderPane() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={queryClient}>
      <SkillsPane />
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('SkillsPane', () => {
  it('shows how long ago a collection last synced', async () => {
    stubFetch([collection()])
    renderPane()
    expect(await screen.findByText(/synced 5m ago/)).toBeTruthy()
  })

  it('names the hosts that a collection can come from', () => {
    stubFetch([])
    renderPane()
    expect(screen.getAllByText(/GitHub, GitLab.com or Forgejo/)).toHaveLength(2)
    expect(screen.getByPlaceholderText('git.example.com/org/repo')).toBeTruthy()
  })

  it('uploads only the files of the skill folders, with their paths', async () => {
    const fetchMock = stubFetch([])
    renderPane()
    pick(screen.getByLabelText('Upload a folder'), [
      folderFile('my-skills/pdf/SKILL.md'),
      folderFile('my-skills/pdf/scripts/run.sh'),
      folderFile('my-skills/.git/config'),
      folderFile('my-skills/README.md'),
    ])
    await waitFor(() => expect(uploadCall(fetchMock)).toBeTruthy())
    const [url, init] = uploadCall(fetchMock)!
    expect(url).toBe('/api/apps/skills/upload')
    const sent = (init!.body as FormData).getAll('files') as File[]
    expect(sent.map((file) => file.name)).toEqual([
      'my-skills/pdf/SKILL.md',
      'my-skills/pdf/scripts/run.sh',
    ])
  })

  it('sends every file of a picked folder that is itself one skill', async () => {
    const fetchMock = stubFetch([])
    renderPane()
    pick(screen.getByLabelText('Upload a folder'), [folderFile('pdf/SKILL.md'), folderFile('pdf/notes.txt')])
    await waitFor(() => expect(uploadCall(fetchMock)).toBeTruthy())
    const sent = (uploadCall(fetchMock)![1]!.body as FormData).getAll('files') as File[]
    expect(sent.map((file) => file.name)).toEqual(['pdf/SKILL.md', 'pdf/notes.txt'])
  })

  it('says so and sends nothing when the folder has no SKILL.md', async () => {
    const fetchMock = stubFetch([])
    renderPane()
    pick(screen.getByLabelText('Upload a folder'), [folderFile('notes/README.md')])
    expect(await screen.findByText('This folder has no SKILL.md.')).toBeTruthy()
    expect(uploadCall(fetchMock)).toBeUndefined()
  })

  it('offers Upload again, not Sync now, on an uploaded collection', async () => {
    const fetchMock = stubFetch([
      collection({ id: 'up-1', isUpload: true, source: 'upload:my-skills', name: 'my-skills' }),
    ])
    renderPane()
    expect(await screen.findByText(/Uploaded folder/)).toBeTruthy()
    expect(screen.queryByText('Sync now')).toBeNull()
    pick(screen.getByLabelText('Upload again'), [folderFile('my-skills/pdf/SKILL.md')])
    await waitFor(() => expect(uploadCall(fetchMock)?.[0]).toBe('/api/apps/skills/up-1/upload'))
  })
})

function folderFile(path: string): File {
  const file = new File(['x'], path.split('/').pop()!)
  Object.defineProperty(file, 'webkitRelativePath', { value: path })
  return file
}

function pick(input: HTMLElement, files: File[]) {
  fireEvent.change(input, { target: { files } })
}

function uploadCall(fetchMock: ReturnType<typeof stubFetch>) {
  return fetchMock.mock.calls.find(([url]) => url.endsWith('/upload'))
}
