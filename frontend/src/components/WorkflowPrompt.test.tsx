import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'

import { WorkflowPrompt } from './WorkflowPrompt'

afterEach(cleanup)

it('keeps the plain text of a paste, including the spaces in a value', async () => {
  const change = vi.fn()
  const text = '  * {{workflow.title}}  \n\n   {{ workflow.rows | length }}\n{% if workflow.title %}\n'
  render(<WorkflowPrompt value="" names={['title']} error={null} onChange={change} />)
  const box = await screen.findByRole('textbox', { name: 'Instructions' })
  fireEvent.paste(box, { clipboardData: { getData: (type: string) => type === 'text/plain' ? text : '' } })
  expect(change).toHaveBeenLastCalledWith(text)
  expect(within(box).getByRole('img', { name: 'Title' })).toBeTruthy()
  expect(box.textContent).toContain('{{ workflow.rows | length }}')
})
