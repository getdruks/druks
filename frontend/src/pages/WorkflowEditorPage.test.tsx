import type { ReactElement } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { Router } from 'wouter'
import { memoryLocation } from 'wouter/memory-location'

import { ApiError, api } from '../api/client'
import { WorkflowEditPage, WorkflowEditorPage } from './WorkflowEditorPage'

function renderEditor(editor: ReactElement, path = '/workflows/new') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const location = memoryLocation({ path, record: true })
  render(
    <QueryClientProvider client={queryClient}>
      <Router hook={location.hook}>{editor}</Router>
    </QueryClientProvider>,
  )
  return { location, queryClient }
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

const VALID = { problems: [], manifest: { name: 'osv-scan-deps', steps: [] } }

async function clickSave() {
  const save = screen.getByRole<HTMLButtonElement>('button', { name: 'Save' })
  // Save waits for the check of the text.
  await waitFor(() => expect(save.disabled).toBe(false))
  fireEvent.click(save)
}

describe('WorkflowEditorPage', () => {
  it('saves a new workflow, and keeps the text when the server refuses it', async () => {
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    const create = vi
      .spyOn(api, 'createWorkflowFile')
      .mockRejectedValueOnce(new ApiError('steps: Field required\nname: The name is taken.', 422, null))
      .mockResolvedValue({ file: 'osv-scan-deps.yaml' })

    const { location } = renderEditor(<WorkflowEditorPage />)
    const editor = screen.getByLabelText<HTMLTextAreaElement>('Workflow')
    expect(editor.value).toContain('kind: Workflow')
    fireEvent.change(editor, { target: { value: 'kind: Workflow' } })
    await clickSave()

    const refusals = within(await screen.findByRole('alert')).getAllByRole('listitem')
    expect(refusals.map((refusal) => refusal.textContent)).toEqual([
      'steps: Field required',
      'name: The name is taken.',
    ])
    expect(screen.getByLabelText<HTMLTextAreaElement>('Workflow').value).toBe('kind: Workflow')
    expect(location.history).toEqual(['/workflows/new'])

    fireEvent.change(editor, { target: { value: 'kind: Workflow\n' } })
    await clickSave()

    await waitFor(() => expect(location.history).toEqual(['/workflows/new', '/workflows/osv-scan-deps']))
    expect(create).toHaveBeenLastCalledWith('kind: Workflow\n')
  })

  it('shows each problem of the check at its line, and saves no file with one', async () => {
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue({
      problems: [{ line: 7, message: "stops: The format has no key 'stops' here." }],
      manifest: null,
    })

    renderEditor(<WorkflowEditorPage />)

    const problems = within(await screen.findByRole('alert')).getAllByRole('listitem')
    expect(problems[0]!.textContent).toBe("Line 7: stops: The format has no key 'stops' here.")
    expect(screen.getByText('1 problem, at line 7. Fix it to save the file.')).toBeTruthy()
    expect(screen.getByRole<HTMLButtonElement>('button', { name: 'Save' }).disabled).toBe(true)
  })

  it('opens the text of a workflow, says what a save does, and saves it under its file', async () => {
    vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ text: 'name: osv-scan-deps' })
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    const update = vi.spyOn(api, 'updateWorkflowFile').mockResolvedValue({ file: 'scan.yaml' })

    const { location } = renderEditor(<WorkflowEditorPage file="scan.yaml" />)
    const editor = await screen.findByLabelText<HTMLTextAreaElement>('Workflow')
    expect(editor.value).toBe('name: osv-scan-deps')
    expect(await screen.findByText(/cancels the live runs of this workflow/)).toBeTruthy()
    fireEvent.change(editor, { target: { value: 'name: osv-scan-deps\n' } })
    await clickSave()

    await waitFor(() => expect(update).toHaveBeenCalledWith('scan.yaml', 'name: osv-scan-deps\n'))
    await waitFor(() => expect(location.history.at(-1)).toBe('/workflows/osv-scan-deps'))
  })

  it('keeps the text that an admin wrote when a later read of the workflow fails', async () => {
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    const read = vi
      .spyOn(api, 'readWorkflowFile')
      .mockResolvedValueOnce({ text: 'name: osv-scan-deps' })
      .mockRejectedValue(new ApiError('Failed to fetch', 0, null))

    const { queryClient } = renderEditor(<WorkflowEditorPage file="scan.yaml" />)
    fireEvent.change(await screen.findByLabelText('Workflow'), {
      target: { value: 'name: osv-scan-repos' },
    })
    await act(() => queryClient.refetchQueries({ queryKey: ['page', '', 'workflow-text', 'scan.yaml'] }))

    expect(read).toHaveBeenCalledTimes(2)
    expect(screen.getByLabelText<HTMLTextAreaElement>('Workflow').value).toBe('name: osv-scan-repos')
    expect(screen.getByRole('button', { name: 'Save' })).toBeTruthy()
  })

  it('edits the workflow whose file the address names, with each character of its name', async () => {
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    const read = vi.spyOn(api, 'readWorkflowFile').mockResolvedValue({ text: 'name: daily-read-mail' })

    renderEditor(<WorkflowEditPage />, '/workflows/edit?file=daily%23read.yaml')

    await screen.findByLabelText('Workflow')
    expect(read).toHaveBeenCalledWith('daily#read.yaml')
  })

  it('starts from the example that the address names, with the first agent of the person', async () => {
    vi.spyOn(api, 'checkWorkflowFile').mockResolvedValue(VALID)
    vi.spyOn(api, 'agents').mockResolvedValue([{ slug: 'proofreader' }] as Awaited<ReturnType<typeof api.agents>>)

    renderEditor(<WorkflowEditorPage />, '/workflows/new?example=Check%20blog%20post')

    const editor = await screen.findByLabelText<HTMLTextAreaElement>('Workflow')
    expect(editor.value).toContain('name: check-blog-post')
    expect(editor.value).toContain('agent: proofreader\n')
  })
})
