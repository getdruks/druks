import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { UsageHistoryResponse, UsageResponse, UsageTodayResponse } from '../api/types'
import { UsagePanel } from './UsagePanel'
import { api } from '../api/client'

const usage: UsageResponse = {
  providers: [
    {
      id: 'anthropic',
      label: 'Anthropic',
      available: true,
      connected: true,
      providerEmail: 'subscription@example.com',
      planTier: 'max',
      fiveHour: { percentLeft: 81, resetsAt: null, model: null },
      weeks: [
        { percentLeft: 62, resetsAt: null, model: null },
        { percentLeft: 0, resetsAt: null, model: 'Fable' },
      ],
      mainLimitReached: null,
      reserve: null,
      unlimited: false,
      scrapedAt: '2026-08-01T10:00:00Z',
      ageSeconds: 30,
      stale: false,
      error: null,
      rawOutput: null,
    },
  ],
}

const history: UsageHistoryResponse = {
  providers: [
    {
      id: 'anthropic',
      reserve: [],
      fiveHour: [],
      weeks: [
        {
          model: 'Fable',
          points: [
            { t: '2026-07-31T10:00:00Z', pct: 20 },
            { t: '2026-08-01T10:00:00Z', pct: 0 },
          ],
        },
      ],
    },
  ],
}

const today: UsageTodayResponse = {
  day: '2026-08-01',
  timezone: 'UTC',
  providers: [],
}

function stubFetch(
  summary: UsageResponse = usage,
  usageHistory: UsageHistoryResponse = history,
  usageToday: UsageTodayResponse = today,
) {
  vi.stubGlobal(
    'fetch',
    vi.fn<(url: string) => Promise<Response>>(async (url) => {
      if (url === '/api/usage') return Response.json(summary)
      if (url === '/api/usage/history') return Response.json(usageHistory)
      if (url === '/api/usage/today') return Response.json(usageToday)
      if (url === '/api/usage/refresh') return Response.json(null)
      return new Response('{}', { status: 404 })
    }),
  )
}

function renderPanel(queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })) {
  return render(
    <QueryClientProvider client={queryClient}>
      <UsagePanel />
    </QueryClientProvider>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('UsagePanel', () => {
  it('shows each provider\'s workflow runs and chat apart, with their total', async () => {
    const hours = (hour: number, amount: number) =>
      Array.from({ length: 24 }, (_, i) => (i === hour ? amount : 0))
    stubFetch(usage, history, {
      ...today,
      providers: [
        {
          id: 'anthropic',
          spendUsd: 2.42,
          keySpendUsd: 0,
          tokens: 3_700_000,
          runs: 6,
          hours: hours(7, 2.42),
          chatSpendUsd: 1,
          chatTokens: 500_000,
          chatTurns: 1,
          chatHours: hours(10, 1),
        },
      ],
    })
    const { container } = renderPanel()

    const row = (await screen.findByRole('rowheader', { name: /^Anthropic/ })).closest('tr')!
    expect(Array.from(row.querySelectorAll('td'), (cell) => cell.textContent)).toEqual([
      '$2.426 runs',
      '$1.001 turn',
      '4.20M',
      '$3.42',
    ])
    const totals = screen.getByRole('rowheader', { name: /^Total/ }).closest('tr')!
    expect(Array.from(totals.querySelectorAll('td'), (cell) => cell.textContent)).toEqual([
      '$2.426 runs',
      '$1.001 turn',
      '4.20M',
      '$3.42',
    ])
    const hoursTable = container.querySelector('.dui-chart-data')!
    expect(hoursTable.textContent).toContain('Anthropic · Chat')
    expect(Array.from(hoursTable.querySelectorAll('tbody tr:nth-child(11) td'), cell => cell.textContent))
      .toEqual(['1.00', '0.00', '1'])
  })

  it('invites provider setup when no provider is connected', async () => {
    stubFetch({ providers: [{ ...usage.providers[0]!, connected: false, available: false }] })
    renderPanel()

    expect(await screen.findByRole('heading', { name: 'Connect an AI provider to see usage' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Connect provider' }).getAttribute('href')).toBe('/settings/providers')
    expect(screen.queryByRole('heading', { name: 'Anthropic' })).toBeNull()
  })

  it('labels a connected panel with the subscription email', async () => {
    stubFetch()
    renderPanel()

    expect(await screen.findByText('subscription@example.com')).toBeTruthy()
    expect(screen.getByRole('heading', { level: 1, name: 'Usage' })).toBeTruthy()
    expect(screen.getByRole('heading', { level: 2, name: 'Anthropic' })).toBeTruthy()
  })

  it('pages model-scoped weekly capacity without exhausting the provider', async () => {
    stubFetch()
    const { container } = renderPanel()

    await screen.findByText('Fable weekly limit reached')
    expect(screen.getByText('Weekly · Fable')).toBeTruthy()
    expect(screen.getByText('0%')).toBeTruthy()
    expect(container.querySelectorAll('.us-week-dot')).toHaveLength(2)
    expect(screen.getByText(/Runs on Fable wait and go on after the reset.*Other Anthropic models still have quota/)).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Next window' }))

    expect(screen.getByText('Weekly · All models')).toBeTruthy()
    expect(screen.getByText('62%')).toBeTruthy()
    expect(screen.queryByText('Weekly · Fable')).toBeNull()
  })

  it('shows the reserve quota after the weekly windows', async () => {
    stubFetch({
      providers: [{
        ...usage.providers[0]!,
        weeks: [{ percentLeft: 0, resetsAt: null, model: null }],
        reserve: { percentLeft: 90, resetsAt: null, model: null },
      }],
    })
    renderPanel()

    expect(await screen.findByText(/The reserve quota has 90% left/)).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Next window' }))
    expect(screen.getByText('Reserve quota')).toBeTruthy()
    expect(screen.getByText('90%')).toBeTruthy()
  })

  it('tells when a window runs out only when that is before its reset', async () => {
    const hoursFromNow = (hours: number) => new Date(Date.now() + hours * 3_600_000).toISOString()
    const points = [{ t: hoursFromNow(-2), pct: 100 }, { t: hoursFromNow(0), pct: 40 }]
    stubFetch(
      {
        providers: [{
          ...usage.providers[0]!,
          fiveHour: { percentLeft: 40, resetsAt: hoursFromNow(3), model: null },
          weeks: [{ percentLeft: 40, resetsAt: hoursFromNow(1), model: null }],
        }],
      },
      { providers: [{ id: 'anthropic', reserve: [], fiveHour: points, weeks: [{ model: null, points }] }] },
    )
    renderPanel()

    const pace = await screen.findByText('Runs out in about 1 hour')
    expect(pace.closest('.us-win')!.textContent).toContain('5-hour window')
  })

  it('pages between weekly windows with the same scope', async () => {
    const duplicateScopes: UsageResponse = {
      providers: [
        {
          ...usage.providers[0]!,
          weeks: [
            { percentLeft: 80, resetsAt: null, model: null },
            { percentLeft: 10, resetsAt: null, model: null },
          ],
        },
      ],
    }
    const duplicateHistory: UsageHistoryResponse = {
      providers: [
        {
          id: 'anthropic',
          reserve: [],
          fiveHour: [],
          weeks: [
            { model: null, points: [] },
            { model: null, points: [] },
          ],
        },
      ],
    }
    stubFetch(duplicateScopes, duplicateHistory)
    renderPanel()

    expect(await screen.findByText('10%')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Next window' }))
    expect(screen.getByText('80%')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'Show window 2 of 2: Weekly · All models' }))
    expect(screen.getByText('10%')).toBeTruthy()
  })
})


it('keeps the heading and a retry action after a failed first read', async () => {
  stubFetch()
  vi.spyOn(api, 'usage').mockRejectedValue(new Error('Offline'))
  renderPanel()
  expect(await screen.findByRole('heading', { name: 'Usage', level: 1 })).toBeTruthy()
  expect(await screen.findByText(/No usage data is available/, {}, { timeout: 3000 })).toBeTruthy()
  expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy()
})

it('retains the previous usage after a failed refresh', async () => {
  stubFetch()
  const client = new QueryClient()
  renderPanel(client)
  await screen.findByText('subscription@example.com')
  vi.spyOn(api, 'usage').mockRejectedValue(new Error('Offline'))
  await act(() => client.invalidateQueries({ queryKey: ['usage'] }))
  expect(await screen.findByText(/last successful read remains visible/, {}, { timeout: 3000 })).toBeTruthy()
  expect(screen.getByRole('heading', { name: 'Anthropic' })).toBeTruthy()
  expect(screen.getByText('subscription@example.com')).toBeTruthy()
})
