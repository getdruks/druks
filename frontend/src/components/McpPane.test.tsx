import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import type { AppSettings, McpConnection } from '../api/types'
import { McpPane } from './McpPane'

const helpdesk: AppSettings = {
  name: 'helpdesk', description: 'Helpdesk.', icon: 'messages-square',
  builtin: false, bot: 'helpdesk.bot', botAccess: 'public', instructions: [], workflows: [], settings: [],
}
const connectionsPath = '/api/apps/chat/services/mcp/connections'

function mount() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <McpPane app={helpdesk} />
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

it('keeps the switch state after a reload and turns MCP off', async () => {
  let connections: McpConnection[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    if (init?.method === 'POST') {
      expect(url).toBe(connectionsPath)
      expect(JSON.parse(String(init.body))).toEqual({ app: 'helpdesk' })
      connections = [{ id: 'connection-1', app: 'helpdesk' }]
      return new Response(JSON.stringify(connections[0]), { status: 201 })
    }
    if (init?.method === 'DELETE') {
      expect(url).toBe(`${connectionsPath}/connection-1`)
      connections = []
      return new Response(null, { status: 204 })
    }
    expect(url).toBe(`${connectionsPath}?app=helpdesk`)
    return new Response(JSON.stringify(connections))
  }))
  mount()

  const control = screen.getByRole('button', { name: 'Open to people' })
  await waitFor(() => expect(control.hasAttribute('disabled')).toBe(false))
  expect(control.getAttribute('aria-pressed')).toBe('false')
  fireEvent.click(control)
  await waitFor(() => expect(control.getAttribute('aria-pressed')).toBe('true'))
  cleanup()
  mount()

  const reloaded = screen.getByRole('button', { name: 'Open to people' })
  await waitFor(() => expect(reloaded.getAttribute('aria-pressed')).toBe('true'))
  fireEvent.click(reloaded)
  await waitFor(() => expect(reloaded.getAttribute('aria-pressed')).toBe('false'))
})

it('keeps the switch off and shows the instruction and provider after a refusal', async () => {
  const detail = "Instruction 'helpdesk.answer' needs an OpenAI API key. Add the OpenAI key in Settings → Providers."
  vi.stubGlobal('fetch', vi.fn(async (_url: string, init?: RequestInit) => {
    if (init?.method === 'POST') return new Response(JSON.stringify({ detail }), { status: 422 })
    return new Response('[]')
  }))
  mount()

  const control = screen.getByRole('button', { name: 'Open to people' })
  await waitFor(() => expect(control.hasAttribute('disabled')).toBe(false))
  fireEvent.click(control)

  expect((await screen.findByRole('alert')).textContent).toBe(detail)
  expect(control.getAttribute('aria-pressed')).toBe('false')
  await waitFor(() => expect(control.hasAttribute('disabled')).toBe(false))
})
