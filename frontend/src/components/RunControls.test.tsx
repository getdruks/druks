import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { api } from '../api/client'
import type { Block, InputRequest } from '../api/types'
import { PagesContext } from '../druksui/pages'
import { CancelRun, InAppReview, RetryRun } from './RunControls'

function stubFetch() {
  const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>(
    async () => new Response(null, { status: 204 }),
  )
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

// No provider. These are lent to installed apps through @druks/ui, which mount
// them outside the shell's tree — so anything they need has to be their own.
function renderReview(ask: InputRequest) {
  return render(<InAppReview runId="run-123" ask={ask} />)
}

const APPROVAL: InputRequest = {
  presentation: 'in_app',
  approves: 'approval',
  editable_texts: [{ name: 'body', label: 'Reply', type: 'text', max_length: 2000, value: 'Dear Sam' }],
  controls: [
    { id: 'continue', label: 'Approve', note_required: false },
    { id: 'request_changes', label: 'Request changes', note_required: true },
    { id: 'stop', label: 'Reject', note_required: false },
  ],
  reply_fields: ['action', 'answers', 'edits', 'note'],
}

const POST: InputRequest = {
  ...APPROVAL,
  context: [{ block: 'markdown', text: 'The whole question' }],
  editable_texts: [
    { name: 'caption', label: 'Text', type: 'markdown', max_length: 64000, value: '**First**' },
    { name: 'story', label: 'Text for Instagram', type: 'markdown', max_length: 64000, value: 'Second' },
    ...APPROVAL.editable_texts!,
  ],
  account_calls: {
    operation: 'preview_post',
    arguments: { row_id: 7 },
    context: [{
      block: 'facts', title: '',
      facts: [{ label: 'Goes out', value: { value: 'time', when: '2027-01-05T10:00:00+01:00', empty: '' } }],
    }],
    field_contexts: {
      file: [{ block: 'markdown', text: 'The file of the posts' }],
      thread: [{ block: 'markdown', text: 'A text for another network' }],
    },
  },
}

// Druks fills each post. The stub fills it as the steps of the test app would.
function stubPosts() {
  return vi.spyOn(api, 'callOperation').mockImplementation(async (_method, _path, body) => {
    const edits = body as { caption?: string; story?: string }
    const caption = edits.caption ?? '**First**'
    return [
      {
        call: 'facebook_pages.publish_post', account: 'Studio',
        values: { text: `${caption}\n\nhttps://example.com/?tag=studio`, file: null },
        fields: { text: ['caption'], file: ['file'] },
      },
      {
        call: 'instagram.publish_post', account: 'studio.shop',
        values: { text: edits.story ?? 'Second', file: null },
        fields: { text: ['story', 'caption'], file: ['file'] },
      },
    ]
  })
}

function renderPost(send?: (answer: object) => Promise<unknown>) {
  const operations = [{ id: 'preview_post', method: 'POST', path: '/api/marketing/posts/{row_id}/preview' }]
  return render(
    <PagesContext.Provider value={{ app: 'marketing', pages: [], operations }}>
      <InAppReview runId="post" gate="ask" ask={POST} send={send} />
    </PagesContext.Provider>,
  )
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('InAppReview', () => {
  it('renders the artifact title and body without changing app prose', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => Response.json({
      kind: 'markdown', title: 'Reply with the date',
      content: '## Proposed action\n\nReply with the date\n\n## Draft reply\n\nTuesday works.',
    })))
    renderReview({ presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }], artifact_id: 'artifact' })
    expect(await screen.findAllByText('Reply with the date')).toHaveLength(2)
    expect(screen.getByText('Tuesday works.')).toBeTruthy()
  })

  it('submits empty request changes when the ask needs no note for it', async () => {
    const fetchMock = stubFetch()
    const ask: InputRequest = {
      presentation: 'in_app',
      controls: [{ id: 'approve', label: 'Approve', note_required: false }, { id: 'request_changes', label: 'Request changes', note_required: false }],
      questions: [],
      context: '  name the rollback boundary  ',
    }
    renderReview(ask)

    const requestChanges = screen.getByText('Request changes') as HTMLButtonElement
    expect(requestChanges.disabled).toBe(false)
    fireEvent.click(requestChanges)

    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(1))
    const [url, init] = fetchMock.mock.calls[0]!
    expect(url).toBe('/api/runs/run-123/resume')
    expect(JSON.parse(String(init?.body))).toEqual({
      control: 'request_changes',
      answers: {},
      note: '',
    })
  })

  it.each(['answer', 'note'] as const)('takes an %s for a control that needs a note', (guidance) => {
    stubFetch()
    const ask: InputRequest = {
      presentation: 'in_app',
      controls: [{ id: 'request_changes', label: 'Request changes', note_required: true }],
      questions: [
        {
          id: 'q1',
          prompt: 'Use a feature flag?',
          options: [{ id: 'yes', label: 'Use a flag', recommended: true }],
        },
      ],
      reply_fields: ['action', 'answers', 'note'],
    }
    renderReview(ask)

    const requestChanges = screen.getByText('Request changes') as HTMLButtonElement
    expect(requestChanges.disabled).toBe(true)

    if (guidance === 'answer') {
      fireEvent.click(screen.getByRole('radio', { name: /Use a flag/ }))
    } else {
      fireEvent.change(screen.getByPlaceholderText(/optional note/), {
        target: { value: 'keep the migration reversible' },
      })
    }

    expect(requestChanges.disabled).toBe(false)
  })

  it('keeps a text context as markdown', () => {
    stubFetch()
    renderReview({
      presentation: 'in_app',
      controls: [{ id: 'approve', label: 'Approve', note_required: false }],
      context: 'Name the **rollback** boundary.',
    })

    expect(screen.getByText('rollback').tagName).toBe('STRONG')
  })

  it('draws a block context, and its links reach the pages the caller supplies', () => {
    stubFetch()
    const context: Block[] = [
      {
        block: 'facts',
        title: 'The note',
        facts: [
          { label: 'Body', value: { value: 'text', text: 'Fan noise on rack 3.', description: '', link: null, image: null } },
          {
            label: 'Work',
            value: {
              value: 'subject_status',
              subject: { subjectType: 'note', subjectId: '7' },
              working: 'summarizing',
              default: '',
              status: {
                state: 'parked',
                run: 'run-123',
                kind: 'field_notes.summarize',
                label: 'Summarize',
                canRetry: false,
                agent: null,
                gate: 'review',
                failure: null,
                reason: null,
                triggeredAt: null,
                accountUsername: null,
                phase: null,
                phaseEndsAt: null,
              },
            },
          },
        ],
      },
      {
        block: 'table',
        title: 'Notes',
        columns: [{ label: 'Note', align: 'start' }],
        rows: [
          {
            cells: [
              {
                value: 'text',
                text: 'Note 7',
                description: '',
                link: { block: 'link', label: '', page: 'note', arguments: { note_id: '7' }, url: '', subject: null },
                image: null,
              },
            ],
            group: '',
            detail: '',
            key: '',
          },
        ],
        empty: null,
        select: '',
        actions: [],
      },
      { block: 'calendar', month: '2026-12-01', items: [] },
    ]
    render(
      <PagesContext.Provider
        value={{
          isOnPage: true,
          app: 'field_notes',
          pages: [
            { name: 'note', label: 'note', path: '/field_notes/notes/{note_id}', parent: '', order: 0, subjectType: 'note' },
          ],
          operations: [],
        }}
      >
        <InAppReview
          runId="run-123"
          ask={{ presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }], context }}
        />
      </PagesContext.Provider>,
    )

    expect(screen.getByText('Fan noise on rack 3.')).toBeTruthy()
    expect(screen.getByText('Needs you')).toBeTruthy()
    expect(screen.getByRole('table', { name: 'Notes' })).toBeTruthy()
    expect(screen.getByRole('link', { name: 'Note 7' }).getAttribute('href')).toBe('/field_notes/notes/7')
    expect(screen.getByRole('table', { name: 'December 2026' })).toBeTruthy()
    expect(screen.queryByRole('link', { name: 'Next month' })).toBeNull()
    expect(screen.queryByText('Critique')).toBeNull()
  })

  it('draws a question with no options as a text box, and sends only the answers with text', async () => {
    const fetchMock = stubFetch()
    renderReview({
      presentation: 'in_app',
      label: 'Clarify',
      controls: [{ id: 'continue', label: 'Continue', note_required: false }, { id: 'stop', label: 'Stop', note_required: false }],
      questions: [
        { id: '0', prompt: 'Which plan?', options: [] },
        { id: '1', prompt: 'Which tier?', options: [{ id: 'team', label: 'Team', recommended: false }] },
        { id: '2', prompt: 'Why?', options: [] },
      ],
      reply_fields: ['action', 'answers'],
    })

    expect(screen.getAllByRole('radio')).toHaveLength(1)
    fireEvent.change(screen.getByRole('textbox', { name: 'Which plan?' }), { target: { value: ' Free ' } })
    fireEvent.change(screen.getByRole('textbox', { name: 'Why?' }), { target: { value: '  ' } })
    fireEvent.click(screen.getByText('Continue'))

    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    const [, init] = fetchMock.mock.calls[0]!
    expect(JSON.parse(String(init?.body))).toEqual({ control: 'continue', answers: { '0': 'Free' }, note: '' })
    expect(screen.getByText('Stop')).toBeTruthy()
  })

  it('shows the questions of an ask step one at a time, with Back, Next, Continue, and Stop on each', async () => {
    const fetchMock = stubFetch()
    render(
      <InAppReview
        runId="run-123"
        gate="ask"
        ask={{
          presentation: 'in_app',
          label: 'Clarify',
          controls: [{ id: 'continue', label: 'Continue', note_required: false }, { id: 'stop', label: 'Stop', note_required: false }],
          questions: [
            { id: '0', prompt: 'Which plan?', options: [] },
            { id: '1', prompt: 'Why?', options: [] },
          ],
          reply_fields: ['action', 'answers'],
        }}
      />,
    )

    expect(screen.getByRole('textbox', { name: 'Which plan?' })).toBeTruthy()
    expect(screen.queryByRole('textbox', { name: 'Why?' })).toBeNull()
    expect(screen.queryByText('Back')).toBeNull()
    expect(screen.queryByText('Continue')).toBeNull()
    expect(screen.getByText('Stop')).toBeTruthy()
    fireEvent.change(screen.getByRole('textbox', { name: 'Which plan?' }), { target: { value: 'Free' } })
    fireEvent.click(screen.getByText('Next'))

    expect(screen.queryByRole('textbox', { name: 'Which plan?' })).toBeNull()
    expect(screen.queryByText('Next')).toBeNull()
    expect(screen.getByText('Stop')).toBeTruthy()
    fireEvent.change(screen.getByRole('textbox', { name: 'Why?' }), { target: { value: 'Cheaper' } })
    fireEvent.click(screen.getByText('Back'))

    expect((screen.getByRole('textbox', { name: 'Which plan?' }) as HTMLTextAreaElement).value).toBe('Free')
    fireEvent.click(screen.getByText('Next'))
    fireEvent.click(screen.getByText('Continue'))

    await waitFor(() => expect(fetchMock).toHaveBeenCalled())
    const [, init] = fetchMock.mock.calls[0]!
    expect(JSON.parse(String(init?.body))).toEqual({
      control: 'continue',
      answers: { '0': 'Free', '1': 'Cheaper' },
      note: '',
    })
  })

  it('shows Continue and Stop as plain buttons on a question with no approval', () => {
    render(
      <InAppReview
        runId="run-123"
        gate="ask"
        ask={{
          presentation: 'in_app',
          controls: [{ id: 'continue', label: 'Continue', note_required: false }, { id: 'stop', label: 'Stop', note_required: false }],
          reply_fields: ['action', 'answers'],
        }}
      />,
    )

    expect(screen.getByText('Continue').className).not.toContain('druks-button--primary')
    expect(screen.getByText('Stop').className).not.toContain('druks-button--quiet')
  })

  it('shows the answer of an approval as the primary button and the control that stops as quiet text', async () => {
    const send = vi.fn(async () => {})
    render(
      <InAppReview
        runId="run-123"
        gate="ask"
        send={send}
        ask={{
          presentation: 'in_app',
          approves: 'approval',
          controls: [{ id: 'continue', label: 'Approve', note_required: false }, { id: 'stop', label: 'Reject', note_required: false }],
          reply_fields: ['action', 'answers'],
        }}
      />,
    )

    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['Approve', 'Reject'])
    expect(screen.getByText('Approve').className).toContain('druks-button--primary')
    expect(screen.getByText('Reject').className).toContain('druks-button--quiet')
    fireEvent.click(screen.getByText('Reject'))

    await waitFor(() => expect(send).toHaveBeenCalledWith({ control: 'stop', answers: {}, note: '' }))
  })

  it('shows the label and text before Edit opens the box with that text', () => {
    render(<InAppReview runId="memo" gate="ask" ask={APPROVAL} />)
    expect(screen.getByText('Reply')).toBeTruthy()
    expect(screen.getByText('Dear Sam')).toBeTruthy()
    expect(screen.queryByRole('textbox')).toBeNull()
    const edit = screen.getByRole('button', { name: 'Edit' })
    expect(edit.className).toContain('druks-action-link')
    fireEvent.click(edit)

    expect((screen.getByRole('textbox', { name: 'Reply' }) as HTMLTextAreaElement).value).toBe('Dear Sam')
  })

  it('draws the post of each account in a tab, as Druks fills it for the row', async () => {
    const callOperation = stubPosts()
    renderPost()

    const preview = await screen.findByRole('article', { name: 'Preview of the Facebook post' })
    expect(callOperation).toHaveBeenCalledWith('POST', '/api/marketing/posts/7/preview', {})
    expect(preview.textContent).toContain('**First**')
    expect(within(preview).getByRole('link').getAttribute('href')).toBe('https://example.com/?tag=studio')
    expect(screen.getByText('Tue 5 Jan, 09:00')).toBeTruthy()
    expect(screen.queryByText('The whole question')).toBeNull()
    // The posts show the file. No post reads the text for another network.
    expect(screen.queryByText('The file of the posts')).toBeNull()
    expect(screen.getByText('A text for another network')).toBeTruthy()
    expect(screen.getByText('Dear Sam')).toBeTruthy()
    expect(screen.queryByText('Text for Instagram')).toBeNull()

    fireEvent.click(screen.getByRole('tab', { name: 'Instagram · studio.shop' }))
    expect(screen.getByRole('article', { name: 'Preview of the Instagram post' }).textContent).toContain('Second')
    expect(screen.getAllByText('Edit the text')).toHaveLength(2)
  })

  it('reads the posts again with the text that the person types, and sends that text', async () => {
    const callOperation = stubPosts()
    const send = vi.fn(async () => {})
    renderPost(send)

    fireEvent.click(await screen.findByText('Edit the text'))
    fireEvent.change(screen.getByRole('textbox', { name: 'Text' }), { target: { value: 'New words' } })
    await waitFor(() => expect(screen.getByRole('article').textContent).toContain('New words'))
    expect(callOperation).toHaveBeenLastCalledWith('POST', '/api/marketing/posts/7/preview', { caption: 'New words' })
    fireEvent.click(screen.getByText('Approve'))
    await waitFor(() => expect(send).toHaveBeenCalledWith({
      control: 'continue', answers: {}, edits: { caption: 'New words' }, note: '',
    }))
  })

  it('shows the posts as the row holds them under a request for changes', async () => {
    stubPosts()
    renderPost()
    fireEvent.click(await screen.findByText('Edit the text'))
    fireEvent.change(screen.getByRole('textbox', { name: 'Text' }), { target: { value: 'New words' } })
    await waitFor(() => expect(screen.getByRole('article').textContent).toContain('New words'))

    fireEvent.click(screen.getByText('Request changes'))
    expect(screen.getByRole('textbox', { name: 'What must change?' })).toBeTruthy()
    await waitFor(() => expect(screen.getByRole('article').textContent).toContain('**First**'))
    expect(screen.queryByText('Edit the text')).toBeNull()
  })

  it('opens the post of each of two accounts that have one name', async () => {
    vi.spyOn(api, 'callOperation').mockResolvedValue(['In the north', 'In the south'].map((text) => (
      { call: 'facebook_pages.publish_post', account: 'Studio', values: { text, file: null }, fields: {} }
    )))
    renderPost()

    expect((await screen.findByRole('article')).textContent).toContain('In the north')
    fireEvent.click(screen.getAllByRole('tab', { name: 'Facebook · Studio' })[1]!)
    expect(screen.getByRole('article').textContent).toContain('In the south')
  })

  it('approves only after the question shows the posts', async () => {
    let answer!: (posts: object[]) => void
    vi.spyOn(api, 'callOperation').mockReturnValue(new Promise((resolve) => { answer = resolve }))
    renderPost()
    const approve = screen.getByText<HTMLButtonElement>('Approve')
    expect(approve.disabled).toBe(true)

    answer([])
    expect(await screen.findByText('The whole question')).toBeTruthy()
    expect(approve.disabled).toBe(false)
  })

  it('shows the whole question when the shell draws none of the calls', async () => {
    vi.spyOn(api, 'callOperation').mockResolvedValue([
      { call: 'facebook_pages.send_private_reply', account: 'Studio', values: { text: 'Hello' }, fields: {} },
    ])
    renderPost()

    expect(await screen.findByText('The whole question')).toBeTruthy()
    expect(screen.queryByRole('tab')).toBeNull()
    expect(screen.queryByText('Tue 5 Jan, 09:00')).toBeNull()
  })

  it('discards the edit on Cancel and approves the original text', async () => {
    const send = vi.fn(async () => {})
    render(<InAppReview runId="memo" gate="ask" ask={APPROVAL} send={send} />)
    fireEvent.click(screen.getByText('Edit'))
    fireEvent.change(screen.getByRole('textbox'), { target: { value: 'Discard' } })
    fireEvent.click(screen.getByText('Cancel'))

    expect(screen.queryByRole('textbox')).toBeNull()
    expect(screen.getByText('Dear Sam')).toBeTruthy()
    fireEvent.click(screen.getByText('Approve'))
    await waitFor(() => expect(send).toHaveBeenCalledWith({ control: 'continue', answers: {}, note: '' }))
  })

  it('sends only changed texts on Approve and keeps the question answer separate', async () => {
    const fetchMock = stubFetch()
    const ask: InputRequest = {
      ...APPROVAL,
      editable_texts: [
        { name: 'subject', label: 'Subject', type: 'text', max_length: 2000, value: 'Plans' },
        { name: 'body', label: 'Reply', type: 'markdown', max_length: 64000, value: 'Dear **Sam**' },
      ],
      questions: [{ id: '0', prompt: 'When?', options: [] }],
    }
    render(<InAppReview runId="memo" gate="ask" ask={ask} />)
    expect(screen.getByText('Sam').tagName).toBe('STRONG')
    for (const edit of screen.getAllByText('Edit')) fireEvent.click(edit)
    fireEvent.change(screen.getByRole('textbox', { name: 'Reply' }), { target: { value: 'Hello Sam\n' } })
    fireEvent.change(screen.getByRole('textbox', { name: 'When?' }), { target: { value: 'Friday' } })
    fireEvent.click(screen.getByText('Approve'))

    await waitFor(() => expect(fetchMock).toHaveBeenCalledOnce())
    const [, init] = fetchMock.mock.calls[0]!
    expect(JSON.parse(String(init?.body))).toEqual({
      control: 'continue', answers: { '0': 'Friday' }, edits: { body: 'Hello Sam\n' }, note: '',
    })
  })

  it('blocks only Approve while a text box is blank', () => {
    render(<InAppReview runId="memo" gate="ask" ask={APPROVAL} />)
    fireEvent.click(screen.getByText('Edit'))
    const reply = screen.getByRole('textbox')
    fireEvent.change(reply, { target: { value: '  ' } })

    const approve = screen.getByText('Approve') as HTMLButtonElement
    expect(approve.disabled).toBe(true)
    expect((screen.getByText('Reject') as HTMLButtonElement).disabled).toBe(false)
    expect((screen.getByText('Request changes') as HTMLButtonElement).disabled).toBe(false)
    fireEvent.change(reply, { target: { value: 'Hello' } })
    expect(approve.disabled).toBe(false)
  })

  it('opens a box for the note of Request changes, gives the question back on Cancel and sends the trimmed note', async () => {
    const send = vi.fn(async () => {})
    render(
      <InAppReview
        runId="run-123"
        gate="ask"
        send={send}
        ask={{
          presentation: 'in_app',
          label: 'Check the date',
          context: [{ block: 'text', text: 'Dear Sam' }],
          controls: [
            { id: 'continue', label: 'Continue', note_required: false },
            { id: 'request_changes', label: 'Request changes', note_required: true },
            { id: 'stop', label: 'Stop', note_required: false },
          ],
          questions: [{ id: '0', prompt: 'Which day?', options: [] }],
          reply_fields: ['action', 'answers', 'note'],
        }}
      />,
    )

    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual([
      'Continue', 'Request changes', 'Stop',
    ])
    expect(screen.getByText('Stop').className).toContain('druks-button--quiet')
    expect(screen.queryByLabelText('Your note')).toBeNull()
    fireEvent.change(screen.getByRole('textbox', { name: 'Which day?' }), { target: { value: 'Monday' } })
    fireEvent.click(screen.getByText('Request changes'))

    expect(screen.queryByText('Check the date')).toBeNull()
    expect(screen.queryByText('Which day?')).toBeNull()
    expect(screen.getByText('Dear Sam')).toBeTruthy()
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['Send request', 'Cancel'])
    const sendRequest = screen.getByText('Send request') as HTMLButtonElement
    expect(sendRequest.disabled).toBe(true)
    fireEvent.change(screen.getByRole('textbox', { name: 'What must change?' }), { target: { value: '  ' } })
    expect(sendRequest.disabled).toBe(true)
    fireEvent.click(screen.getByText('Cancel'))

    expect(screen.getByText('Check the date')).toBeTruthy()
    expect((screen.getByRole('textbox', { name: 'Which day?' }) as HTMLTextAreaElement).value).toBe('Monday')
    fireEvent.click(screen.getByText('Request changes'))
    fireEvent.change(screen.getByRole('textbox', { name: 'What must change?' }), { target: { value: ' Another week. ' } })
    fireEvent.click(screen.getByText('Send request'))

    await waitFor(() => expect(send).toHaveBeenCalledOnce())
    expect(send).toHaveBeenCalledWith({ control: 'request_changes', answers: { '0': 'Monday' }, note: 'Another week.' })
  })

  it('shows the app-declared label with the label of each control', () => {
    stubFetch()
    renderReview({
      presentation: 'in_app',
      label: 'Keep this quote?',
      controls: [{ id: 'continue', label: 'Keep', note_required: false }, { id: 'stop', label: 'Skip', note_required: false }],
    })

    expect(screen.getByText('Keep this quote?')).toBeTruthy()
    expect(screen.getAllByRole('button').map((button) => button.textContent)).toEqual(['Keep', 'Skip'])
    expect(screen.queryByLabelText('Your note')).toBeNull()
  })

  it('explains what a note does', () => {
    stubFetch()
    renderReview({
      presentation: 'in_app',
      controls: [{ id: 'approve', label: 'Approve', note_required: false }],
      questions: [],
      reply_fields: ['action', 'answers', 'note'],
    })

    expect(screen.getByText('A note is sent to the agent as feedback.')).toBeTruthy()
  })
})

describe('the lent run controls', () => {
  it('render with no provider around them', () => {
    stubFetch()
    render(
      <>
        <CancelRun runId="run-123" />
        <RetryRun runId="run-123" />
        <InAppReview runId="run-123" ask={{ presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }] }} />
      </>,
    )
    expect(screen.getByText('cancel run')).toBeTruthy()
    expect(screen.getByText('retry run')).toBeTruthy()
    expect(screen.getByText('Approve')).toBeTruthy()
  })

  it('reads the ask artifact itself, without react-query', async () => {
    const fetchMock = vi.fn<(url: string) => Promise<Response>>(
      async () =>
        new Response(JSON.stringify({ kind: 'plan', title: 'The plan', content: 'step one' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        }),
    )
    vi.stubGlobal('fetch', fetchMock)

    render(
      <InAppReview
        runId="run-123"
        ask={{ presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }], artifact_id: 'art-1' }}
      />,
    )

    expect(await screen.findByText('The plan')).toBeTruthy()
    expect(screen.getByText('step one')).toBeTruthy()
    expect(fetchMock.mock.calls[0]?.[0]).toBe('/api/artifacts/art-1')
  })

  it('keeps the gate answerable when the artifact read fails and offers a retry', async () => {
    const fetchMock = vi.fn(
      async () => new Response('nope', { status: 404, statusText: 'Not Found' }),
    )
    vi.stubGlobal('fetch', fetchMock)
    render(
      <InAppReview
        runId="run-123"
        ask={{ presentation: 'in_app', controls: [{ id: 'approve', label: 'Approve', note_required: false }], artifact_id: 'gone' }}
      />,
    )
    expect((await screen.findByRole('alert')).textContent).toContain(
      'Could not load the review artifact.',
    )
    expect((screen.getByRole('button', { name: 'Approve' }) as HTMLButtonElement).disabled).toBe(
      false,
    )
    fetchMock.mockImplementation(
      async () =>
        new Response(
          JSON.stringify({
            kind: 'plan',
            title: 'Recovered plan',
            content: 'Read before approval',
          }),
          { status: 200 },
        ),
    )
    fireEvent.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByText('Recovered plan')).toBeTruthy()
    expect((screen.getByRole('button', { name: 'Approve' }) as HTMLButtonElement).disabled).toBe(
      false,
    )
  })
})
