import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import { AgentsPage } from './AgentsPage'

const member = { id: 'member', username: 'member@example.com', isDefault: false, role: 'member' as const }
afterEach(() => { cleanup(); vi.restoreAllMocks() })

it('links to New and Edit without an inline form', async () => {
  vi.spyOn(api, 'accounts').mockResolvedValue([member])
  vi.spyOn(api, 'agents').mockResolvedValue([
    { id: 'agent-1', name: 'Reviewer', description: 'Reviews code', instructions: '', skills: [], harness: 'claude', model: 'anthropic/opus', ownerId: member.id, channelId: null, picture: null, isPrivate: false },
    { id: 'agent-2', name: 'Writer', description: 'Writes', instructions: '', skills: [], harness: 'claude', model: 'anthropic/opus', ownerId: 'other', channelId: null, picture: null, isPrivate: false },
  ])
  render(<QueryClientProvider client={new QueryClient()}><AgentsPage account={member} /></QueryClientProvider>)
  expect(screen.getByRole('link', { name: 'Add agent' }).getAttribute('href')).toBe('/agents/new')
  const row = (await screen.findByText('Reviewer')).closest('tr')!
  expect(within(row).getByRole('link', { name: 'Edit' }).getAttribute('href')).toBe('/agents/agent-1/edit')
  expect(within(screen.getByText('Writer').closest('tr')!).queryByRole('link', { name: 'Edit' })).toBeNull()
  expect(screen.queryByRole('textbox')).toBeNull()
})
