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
const screenshot = (id: string): FileSummary => ({ id, name: 'browser.jpg', contentType: 'image/jpeg', size: 1, url: `/api/files/${id}` })
const recording: BrowserRecordingDetail = {
  id: 'one', title: 'Find the invoice', agent: 'Scout', site: 'atlas.example',
  startedAt, expiresAt: '2026-12-23T11:03:00Z', duration: 3, isOpen: false, hasSharedLogins: false, hasScreen: false,
  profileId: 'profile', conversationId: 'chat', agentCallId: null, runId: null,
  canDelete: true, screenshot: screenshot('first'),
  entries: [
    { startedAt, elapsed: 0, step: 'Opened Atlas', screenshot: screenshot('first'), screenRecording: null, click: null, address: 'atlas.example/' },
    { startedAt: '2026-12-16T11:03:00Z', elapsed: 3, step: 'Clicked Invoices', screenshot: screenshot('last'), screenRecording: null, click: null, address: 'atlas.example/invoices' },
  ],
}

const screenRecording: FileSummary = { id: 'click', name: 'browser.mp4', contentType: 'video/mp4', size: 1, url: '/api/files/click' }
const [opened, clicked] = recording.entries
const recorded = { ...recording, duration: 5, entries: [opened!, { ...clicked!, screenRecording }] }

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

it('jumps to the screenshot and address of a step and uses played time', async () => {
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

it('shows the screen recording of a step at the time of its click', async () => {
  const click = { elapsed: 1, x: 20, y: 30, pageWidth: 1904, pageHeight: 990 }
  renderPage({ ...recording, duration: 5, entries: [opened!, { ...clicked!, screenRecording, click }] })
  const slider = await screen.findByRole('slider')
  expect(document.querySelector('.br-video')).toHaveProperty('hidden', true)
  fireEvent.change(slider, { target: { value: '4.2' } })
  const video = screen.getByLabelText<HTMLVideoElement>('Clicked Invoices')
  expect(video.getAttribute('src')).toBe('/api/files/click')
  expect(video.currentTime).toBeCloseTo(1.2)
  expect(document.querySelector('.br-click')?.getAttribute('cx')).toBe('20')
  fireEvent.change(slider, { target: { value: '5' } })
  expect(document.querySelector('.br-click')).toBeNull()
})

it('shows the page that a chosen step opened until a scrub goes into its video', async () => {
  renderPage(recorded)
  fireEvent.click(await screen.findByRole('button', { name: /Clicked Invoices/ }))
  expect(screen.getByAltText('Clicked Invoices').getAttribute('src')).toBe('/api/files/last')
  expect(document.querySelector('.br-video')).toHaveProperty('hidden', true)
  fireEvent.change(screen.getByRole('slider'), { target: { value: '4.2' } })
  expect(document.querySelector('.br-video')).toHaveProperty('hidden', false)
  expect(screen.getByLabelText<HTMLVideoElement>('Clicked Invoices').currentTime).toBeCloseTo(1.2)
  expect(screen.queryByAltText('Clicked Invoices')).toBeNull()
})

it('shows the page that a step opened when an arrow key moves onto the step', async () => {
  const invoice = { ...clicked!, startedAt: '2026-12-16T11:05:00Z', elapsed: 5, step: 'Opened the invoice', screenshot: screenshot('invoice'), address: 'atlas.example/invoices/1' }
  renderPage({ ...recorded, duration: 6, entries: [...recorded.entries, invoice] })
  await screen.findByRole('slider')
  fireEvent.keyDown(window, { key: 'ArrowRight' })
  expect(screen.getByAltText('Clicked Invoices').getAttribute('src')).toBe('/api/files/last')
  expect(document.querySelector('.br-video')).toHaveProperty('hidden', true)
  fireEvent.keyDown(window, { key: 'ArrowRight' })
  fireEvent.keyDown(window, { key: 'ArrowLeft' })
  expect(screen.getByAltText('Clicked Invoices').getAttribute('src')).toBe('/api/files/last')
  expect(document.querySelector('.br-video')).toHaveProperty('hidden', true)
})

it('shows the last page at the end of the recording', async () => {
  renderPage(recorded)
  fireEvent.change(await screen.findByRole('slider'), { target: { value: '5' } })
  expect(screen.getByAltText('Clicked Invoices').getAttribute('src')).toBe('/api/files/last')
  expect(document.querySelector('.br-video')).toHaveProperty('hidden', true)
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

it('shows the newest screenshot for a live browser without a screen', async () => {
  renderPage({ ...recording, isOpen: true, canDelete: false })
  expect(await screen.findByAltText('Clicked Invoices')).toBeTruthy()
  expect(screens).toHaveLength(0)
})
