import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, beforeEach, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import { ProviderConnect } from './SettingsPanes'

const account = {
  id: 'operator',
  username: 'operator@example.com',
  isDefault: true,
  role: 'admin' as const,
}

beforeEach(() => {
  vi.useFakeTimers()
  vi.spyOn(api, 'startProviderConnect').mockResolvedValue({
    method: 'device',
    connectionId: 'attempt-1',
    authorizeUrl: 'https://auth.openai.com/codex/device',
    userCode: 'ABCD-EFGH',
    pollInterval: 5,
  })
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.useRealTimers()
})

async function connect() {
  const queryClient = new QueryClient()
  const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
  render(
    <QueryClientProvider client={queryClient}>
      <ProviderConnect
        provider={{ id: 'openai', label: 'OpenAI', billingOptions: ['subscription'], signIn: 'login' }}
        subscription={null}
        apiKey={null}
        isAdmin
      />
    </QueryClientProvider>,
  )
  fireEvent.click(screen.getByRole('button', { name: 'Sign in with OpenAI' }))
  await act(async () => {})
  return invalidate
}

async function advance(milliseconds = 5000) {
  await act(async () => { await vi.advanceTimersByTimeAsync(milliseconds) })
}

it('shows the device code and refreshes the providers after approval', async () => {
  const check = vi.spyOn(api, 'checkProviderConnect')
    .mockResolvedValueOnce(null)
    .mockResolvedValueOnce(account)
  const invalidate = await connect()

  expect(screen.getByText('ABCD-EFGH')).toBeTruthy()
  expect(screen.getByRole('link', { name: 'Open OpenAI' }).getAttribute('href'))
    .toBe('https://auth.openai.com/codex/device')
  expect(screen.queryByPlaceholderText('Paste the code or redirect URL')).toBeNull()
  expect(screen.getByRole('status').textContent).toContain('Waiting for approval')
  expect(check).not.toHaveBeenCalled()
  await advance()
  expect(invalidate).not.toHaveBeenCalled()
  await advance()

  expect(check).toHaveBeenNthCalledWith(1, 'openai', 'attempt-1')
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['providerSubscriptions'] })
  await advance(30000)
  expect(check).toHaveBeenCalledTimes(2)
})

it('shows a failed check and starts a new attempt on retry', async () => {
  const check = vi.spyOn(api, 'checkProviderConnect')
    .mockRejectedValueOnce(new Error('OpenAI rejected the device code (HTTP 400). Try again.'))
    .mockResolvedValue(account)
  const invalidate = await connect()
  await advance()

  expect(screen.getByText('OpenAI rejected the device code (HTTP 400). Try again.')).toBeTruthy()
  expect(screen.queryByRole('status')).toBeNull()
  await advance(30000)
  expect(check).toHaveBeenCalledTimes(1)
  fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
  await act(async () => {})
  expect(api.startProviderConnect).toHaveBeenCalledTimes(2)
  await advance()
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ['providerSubscriptions'] })
})
