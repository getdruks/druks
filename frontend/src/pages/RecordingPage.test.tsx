import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import type { BrowserRecordingDetail, FileSummary } from '../api/types'
import { RecordingPage } from './RecordingPage'

const screens = vi.hoisted(() => [] as { viewOnly: boolean; scaleViewport: boolean; disconnect: () => void }[])
vi.mock('@novnc/novnc', () => ({
  default: class extends EventTarget {
    viewOnly = false
    scaleViewport = false
    disconnect = vi.fn()
    constructor() {
      super()
      screens.push(this)
    }
  },
}))

const startedAt = '2026-12-16T11:00:00Z'
const picture = (id: string): FileSummary => ({ id, name: 'browser.jpg', contentType: 'image/jpeg', size: 1, url: `/api/files/${id}` })
const recording: BrowserRecordingDetail = {
  id: 'one', title: 'Find the invoice', agent: 'Scout', site: 'atlas.example',
  startedAt, expiresAt: '2026-12-23T11:03:00Z', duration: 3, isOpen: false, hasScreen: false,
  profileId: 'profile', conversationId: 'chat', agentCallId: null, runId: null,
  canDelete: true, picture: picture('first'),
  entries: [
    { at: startedAt, elapsed: 0, step: 'Opened Atlas', picture: picture('first'), address: 'atlas.example/' },
    { at: '2026-12-16T11:03:00Z', elapsed: 3, step: 'Clicked Invoices', picture: picture('last'), address: 'atlas.example/invoices' },
  ],
}

function renderPage(row: BrowserRecordingDetail) {
  const client = new QueryClient()
  vi.stubGlobal('matchMedia', () => ({ matches: true }))
  vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify(row))))
  render(<QueryClientProvider client={client}><RecordingPage id={row.id} /></QueryClientProvider>)
  return client
}

afterEach(() => {
  cleanup()
  screens.length = 0
  vi.unstubAllGlobals()
})

it('jumps to the picture and address of a step and uses played time', async () => {
  renderPage(recording)
  const invoices = await screen.findByRole('button', { name: /Clicked Invoices/ })
  expect(screen.getByRole('button', { name: 'Play' })).toBeTruthy()
  fireEvent.click(invoices)
  expect(invoices.getAttribute('aria-current')).toBe('true')
  expect(screen.getByRole('slider')).toHaveProperty('value', '3')
  expect(screen.getByText('atlas.example/invoices')).toBeTruthy()
  expect(screen.getByAltText('Clicked Invoices').getAttribute('src')).toBe('/api/files/last')
  fireEvent.keyDown(window, { key: 'ArrowLeft' })
  expect(screen.getByRole('slider')).toHaveProperty('value', '0')
  expect(screen.getByAltText('Opened Atlas').getAttribute('src')).toBe('/api/files/first')
})

it('disconnects the view-only screen and shows the player when the browser closes', async () => {
  const live = { ...recording, isOpen: true, hasScreen: true }
  const client = renderPage(live)
  await screen.findByRole('img', { name: 'Live browser screen' })
  expect(screens[0]).toMatchObject({ viewOnly: true, scaleViewport: true })
  expect(screen.queryByRole('button', { name: 'Delete' })).toBeNull()

  Object.assign(live, recording)
  await act(async () => { await client.invalidateQueries({ queryKey: ['browserRecording'] }) })
  expect(await screen.findByRole('button', { name: 'Play' })).toBeTruthy()
  expect(screens[0]!.disconnect).toHaveBeenCalledOnce()
})

it('shows the newest picture for a live browser without a screen', async () => {
  renderPage({ ...recording, isOpen: true, canDelete: false })
  expect(await screen.findByAltText('Clicked Invoices')).toBeTruthy()
  expect(screens).toHaveLength(0)
})
