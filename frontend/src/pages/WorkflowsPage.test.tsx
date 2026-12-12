import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { cleanup, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import { WorkflowsPage } from './WorkflowsPage'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('WorkflowsPage', () => {
  it('shows the controls that the server gives the page', async () => {
    vi.spyOn(api, 'readWorkflowFiles').mockResolvedValue({
      page: {
        title: 'Workflows',
        description: '',
        controls: [
          { block: 'link', label: 'New workflow', page: '', arguments: {}, url: '/workflows/new', subject: null },
        ],
        blocks: [],
        follows: null,
      },
      operations: [],
    })
    const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })

    render(
      <QueryClientProvider client={queryClient}>
        <WorkflowsPage />
      </QueryClientProvider>,
    )

    const link = await screen.findByRole('link', { name: 'New workflow' })
    expect(link.getAttribute('href')).toBe('/workflows/new')
  })
})
