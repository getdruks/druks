import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { WatcherRow } from '../api/types'
import { WatchersPage } from './WatchersPage'

const pages: WatcherRow = {
  name: 'edited-pages', file: null, isEditable: false,
  label: 'A page changes in Notion', service: 'Notion', schedule: '*/5 * * * *',
  targets: [{ kind: 'App', name: 'marketing', label: 'Notion pages' }],
  state: 'loaded', problems: [], isPaused: false, pausedBy: null, pausedAt: null,
  nextPollAt: '2026-12-15T08:01:00Z',
  latestPoll: {
    isFailed: true,
    failure: "The watcher 'edited-pages' did not run: no sign-in.",
    failureCode: 'service_not_connected',
    updatedAt: '2026-12-15T07:56:00Z',
  },
}
const mail: WatcherRow = {
  ...pages, name: 'new-mail', file: 'mail.yaml', isEditable: true,
  service: 'Gmail', label: 'A new email arrives in Gmail',
  targets: [{ kind: 'Workflow', name: 'summarize-mail', label: null }],
  latestPoll: { isFailed: false, failure: null, failureCode: null, updatedAt: '2026-12-15T07:59:00Z' },
}
const now = '2026-12-15T08:00:00Z'

function renderWatchers(rows: WatcherRow[]) {
  const read = vi.spyOn(api, 'listWatchers').mockResolvedValue(rows)
  render(<QueryClientProvider client={new QueryClient()}><WatchersPage username="sam@example.com" /></QueryClientProvider>)
  return read
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(new Date(now))
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('WatchersPage', () => {
  it('lists the poll results and searches by what a watcher starts', async () => {
    renderWatchers([mail, pages])
    const table = within(await screen.findByRole('table', { name: 'Watchers' }))
    const success = within(table.getByRole('row', { name: /New mail/ }))
    expect(success.getByText('A new email arrives in Gmail')).toBeTruthy()
    expect(success.getByText('Gmail')).toBeTruthy()
    expect(success.getByText('Every 5 minutes')).toBeTruthy()
    expect(success.getByText('Summarize mail')).toBeTruthy()
    expect(success.getByText('Polled')).toBeTruthy()
    expect(success.getByText('1m ago')).toBeTruthy()
    fireEvent.change(screen.getByRole('searchbox', { name: 'Search watchers' }), { target: { value: 'marketing' } })
    expect(table.queryByText('New mail')).toBeNull()
    expect(table.getByText('Failed')).toBeTruthy()
    expect(table.getByText('Notion is not connected · 4m ago')).toBeTruthy()
  })

  it('opens the whole row with the next poll, the failure and the service file', async () => {
    renderWatchers([pages])
    fireEvent.click(await screen.findByText('Every 5 minutes'))
    const dialog = within(screen.getByRole('dialog', { name: 'Edited pages' }))
    expect(dialog.getByText(/^Polls/).textContent).toBe('Polls Notion every 5 minutes, and starts Marketing · Notion pages.')
    expect(dialog.getByText('Next poll').nextElementSibling?.textContent).toBe('in 1m')
    expect(dialog.getByText('4m ago').previousElementSibling?.textContent).toBe('Latest poll')
    expect(dialog.getByText('Failed.').parentElement?.textContent).toBe('Failed. Notion is not connected.')
    expect(dialog.getByRole('link', { name: 'Open the file' }).getAttribute('href')).toBe('/workflows/edit?watcher=edited-pages')
    fireEvent.click(dialog.getByRole('button', { name: 'Done' }))
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('pauses and resumes in the open window and updates the row after each change', async () => {
    const save = vi.spyOn(api, 'updateAppSettings').mockResolvedValue({ apps: [], allowedEfforts: [], channels: [] })
    const read = renderWatchers([mail])
    fireEvent.click(await screen.findByRole('button', { name: 'New mail' }))
    const dialog = within(screen.getByRole('dialog'))
    const table = within(screen.getByRole('table'))
    read.mockResolvedValue([{ ...mail, isPaused: true, pausedBy: 'sam@example.com', pausedAt: now, nextPollAt: null }])
    fireEvent.click(dialog.getByRole('button', { name: 'Pause' }))
    expect(await table.findByText('by you, just now')).toBeTruthy()
    expect(table.getByText('Paused')).toBeTruthy()
    expect(save).toHaveBeenCalledWith({ workflowSettings: { 'new-mail': { schedule_enabled: false } } })
    await waitFor(() => expect(dialog.getByRole('button', { name: 'Resume' }).hasAttribute('disabled')).toBe(false))
    read.mockResolvedValue([mail])
    fireEvent.click(dialog.getByRole('button', { name: 'Resume' }))
    expect(await table.findByText('Polled')).toBeTruthy()
    expect(save).toHaveBeenLastCalledWith({ workflowSettings: { 'new-mail': { schedule_enabled: true } } })
  })

  it('names the other admin who paused the watcher', async () => {
    renderWatchers([{ ...mail, isPaused: true, pausedBy: 'lee@example.com', pausedAt: '2026-12-14T08:00:00Z', nextPollAt: null }])
    expect(await screen.findByText('by lee@example.com, Monday')).toBeTruthy()
  })

  it('opens the local file of an idle watcher and offers no pause', async () => {
    renderWatchers([{ ...mail, targets: [], state: 'new', latestPoll: null, nextPollAt: null }])
    fireEvent.click(await screen.findByText('Does not run'))
    expect(within(screen.getByRole('table')).getByText('Nothing takes its event')).toBeTruthy()
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByText('Does not run')).toBeTruthy()
    expect(dialog.getByText('Nothing takes its event')).toBeTruthy()
    expect(dialog.queryByRole('button', { name: 'Pause' })).toBeNull()
    expect(dialog.getByRole('link', { name: 'Open the file' }).getAttribute('href')).toBe('/workflows/edit?file=mail.yaml')
  })

  it('says that a new watcher starts to run after the next start', async () => {
    renderWatchers([{ ...mail, state: 'new', latestPoll: null, nextPollAt: null }])
    fireEvent.click(await screen.findByText('Runs after the next start of Druks'))
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByText('Druks runs this watcher after its next start.')).toBeTruthy()
    expect(dialog.queryByRole('button', { name: 'Pause' })).toBeNull()
  })

  it('gives the problems of a file that is not valid, and no promise that it runs', async () => {
    renderWatchers([{ ...mail, state: 'new', problems: ['runs.onTime: The format has no such key.'], latestPoll: null, nextPollAt: null }])
    fireEvent.click(await screen.findByText(/^Not valid\./))
    const alert = within(screen.getByRole('dialog')).getByRole('alert')
    expect(alert.textContent).toContain('runs.onTime: The format has no such key.')
    expect(screen.queryByText(/next start of Druks|after its next start/)).toBeNull()
  })

  it('offers the pause and no file for a watcher that has no file now', async () => {
    renderWatchers([{ ...mail, state: 'removed', file: null }])
    fireEvent.click(await screen.findByRole('button', { name: 'New mail' }))
    const dialog = within(screen.getByRole('dialog'))
    expect(dialog.getByText('This watcher was removed or was replaced. Druks stops it at its next start.')).toBeTruthy()
    expect(dialog.getByRole('button', { name: 'Pause' })).toBeTruthy()
    expect(dialog.queryByRole('link', { name: 'Open the file' })).toBeNull()
  })
})
