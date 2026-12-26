import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { browserScreenshot, browserTool } from '../lib/browser'
import { StreamTranscript } from './StreamTranscript'

const eventLine = (text: string) =>
  JSON.stringify({ type: 'assistant', message: { content: [{ type: 'text', text }] } })

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('StreamTranscript incremental parsing', () => {
  it('parses only newly appended JSONL lines', () => {
    const first = eventLine('first row')
    const second = eventLine('second row')
    const parseSpy = vi.spyOn(JSON, 'parse')
    const { rerender } = render(<StreamTranscript text={`${first}\n`} />)

    expect(screen.getByText('first row')).toBeTruthy()

    rerender(<StreamTranscript text={`${first}\n${second}\n`} />)

    expect(screen.getByText('second row')).toBeTruthy()
    expect(screen.getAllByText(/^(first|second) row$/).map((node) => node.textContent)).toEqual([
      'first row',
      'second row',
    ])
    expect(parseSpy.mock.calls.filter(([input]) => input === first)).toHaveLength(1)
    expect(parseSpy.mock.calls.filter(([input]) => input === second)).toHaveLength(1)
  })

  it('does not parse identical props again', () => {
    const line = eventLine('only row')
    const text = `${line}\n`
    const parseSpy = vi.spyOn(JSON, 'parse')
    const { rerender } = render(<StreamTranscript text={text} />)

    rerender(<StreamTranscript text={text} />)

    expect(screen.getAllByText('only row')).toHaveLength(1)
    expect(parseSpy.mock.calls.filter(([input]) => input === line)).toHaveLength(1)
  })

  it('buffers split lines and flushes an unterminated final line once', () => {
    const split = eventLine('split row')
    const final = eventLine('final row')
    const splitAt = Math.floor(split.length / 2)
    const { rerender } = render(<StreamTranscript text={split.slice(0, splitAt)} />)

    expect(screen.queryByText('split row')).toBeNull()

    rerender(<StreamTranscript text={`${split}\n`} />)
    expect(screen.getAllByText('split row')).toHaveLength(1)

    rerender(<StreamTranscript text={`${split}\n${final}`} />)
    expect(screen.queryByText('final row')).toBeNull()

    rerender(<StreamTranscript text={`${split}\n${final}`} complete />)
    expect(screen.getAllByText('split row')).toHaveLength(1)
    expect(screen.getAllByText('final row')).toHaveLength(1)

    rerender(<StreamTranscript text={`${split}\n${final}`} complete />)
    expect(screen.getAllByText('split row')).toHaveLength(1)
    expect(screen.getAllByText('final row')).toHaveLength(1)
  })
})

it('opens the full text of a long tool result and draws a short one as a plain row', () => {
  const output = ['Traceback (most recent call last):', ...Array.from({ length: 8 }, (_, i) => `  File "step_${i}.py", line ${i}`), 'ValueError: no plan'].join('\n')
  const text = [
    JSON.stringify({ type: 'assistant', message: { content: [
      { type: 'tool_use', id: 'run', name: 'Bash', input: { command: 'python plan.py' } },
      { type: 'tool_use', id: 'list', name: 'Bash', input: { command: 'ls' } },
    ] } }),
    JSON.stringify({ type: 'user', message: { content: [
      { type: 'tool_result', tool_use_id: 'run', is_error: true, content: [{ type: 'text', text: output }] },
      { type: 'tool_result', tool_use_id: 'list', content: [{ type: 'text', text: 'plan.py' }] },
    ] } }),
    '',
  ].join('\n')
  const { container } = render(<StreamTranscript text={text} />)

  const disclosures = container.querySelectorAll('details')
  expect(disclosures).toHaveLength(1)
  expect(disclosures[0]!.querySelector('summary')?.textContent).toContain('Traceback (most recent call last):')
  expect(disclosures[0]!.querySelector('pre')?.textContent).toBe(output)
  expect(disclosures[0]!.closest('.stream-row-result')?.classList.contains('stream-row-result-error')).toBe(true)
  expect(screen.getByText('plan.py').closest('details')).toBeNull()
})

const screenshot = '/api/files/019b2011-c378-7211-afcc-9401b3ca3220'

it('links the screenshot from a later result to the browser tool and replaces a deleted screenshot', () => {
  const request = JSON.stringify({ type: 'assistant', message: { content: [
    { type: 'tool_use', id: 'tool', name: 'mcp__browser__browser_action', input: { kind: 'click' } },
  ] } })
  const reply = JSON.stringify({ type: 'user', message: { content: [
    { type: 'tool_result', tool_use_id: 'tool', content: [{ type: 'text', text: JSON.stringify({ screenshot }) }] },
  ] } })
  const { rerender } = render(<StreamTranscript text={request + '\n'} />)
  rerender(<StreamTranscript text={[request, reply, ''].join('\n')} />)
  const image = screen.getByRole('img')
  expect(image.closest('a')?.getAttribute('href')).toBe(screenshot)
  fireEvent.error(image)
  expect(screen.getByText('Druks deleted this screenshot.')).toBeTruthy()
})

it('only reads local file addresses from Druks browser tools', () => {
  for (const address of ['https://atlas.example' + screenshot, screenshot + '?x', screenshot + '/..', '/api/files/other']) {
    expect(browserScreenshot('browser_action', { screenshot: address })).toBeUndefined()
  }
  expect(browserScreenshot('mcp__other__browser_evaluate', { screenshot })).toBeUndefined()
  expect(browserScreenshot('browser_snapshot', { screenshot })).toBeUndefined()
})

it('reads each chat adapter and its browser tool output', () => {
  const call = { toolCallId: 'tool', title: 'Read page' }
  const text = JSON.stringify({ screenshot })
  const claude = browserTool({ ...call, _meta: { claudeCode: { toolName: 'mcp__druks__browser_navigate' } } })
  const codex = browserTool({ ...call, _meta: { is_mcp_tool_call: true }, rawInput: { server: 'druks', tool: 'browser_action' } })
  const openCode = browserTool({ ...call, title: 'druks_browser_evaluate' })
  expect(browserScreenshot(claude, [{ type: 'text', text }])?.src).toBe(screenshot)
  expect(browserScreenshot(codex, { structuredContent: { screenshot } })?.src).toBe(screenshot)
  expect(browserScreenshot(openCode, { output: text })?.src).toBe(screenshot)
})
