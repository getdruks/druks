import { describe, expect, it } from 'vitest'

import { changeStart, insertItem, moveStep, readWorkflow, removeStep, renameStep, renameValue, writeValue } from './workflowFile'
import { declareInputs, possibleReaders, workflowSteps } from './workflowSteps'

const first = `  # Keep the draft
  - {name: draft, instruction: draft} # agent
`
const second = `  # Count it
  - name: count
    run: |-
      echo .workflow.note
      echo .workflow.notebook
    needs: [note]
`
const instruction = `  - name: draft
    prompt: | # two lines
      Write a note.
      Keep it short.
    outputs:
      - {name: note, type: markdown}
`
const file = `apiVersion: druks/v1
kind: Workflow
name: write-one-note
description: 'My note'   # keep spaces
instructions:
${instruction}  - name: review
    prompt: >-
      Check {{ workflow.note }}
      for mistakes.
steps:
${first}${second}  - {name: review, instruction: review}
  - {name: check, ask: [note]}
  - name: copy
    outputs:
      - name: duplicate
        value: |-
          {{ workflow.note }}
outputs: [{name: note}]
`
const windows = file.replaceAll('\n', '\r\n')
const flow = `kind: Workflow
steps: [
  # First
  {name: first, run: date}, # date
  # Second
  {name: second, run: pwd} # directory
]
`

describe('workflow file edits', () => {
  it.each([
    ['unchanged quote', writeValue(file, ['description'], 'My note'), file],
    ['unchanged fold', writeValue(file, ['instructions', 1, 'prompt'], 'Check {{ workflow.note }} for mistakes.'), file],
    ['quoted text', writeValue(file, ['description'], 'Our note'), file.replace("'My note'", 'Our note')],
    ['literal', writeValue(file, ['instructions', 0, 'prompt'], 'One\n\n  Two\n'),
      file.replace('Write a note.\n      Keep it short.', 'One\n\n        Two')],
    ['line endings', writeValue(windows, ['steps', 1, 'run'], 'one\ntwo'),
      windows.replace('echo .workflow.note\r\n      echo .workflow.notebook', 'one\r\n      two')],
    ['missing flow key', writeValue(file, ['steps', 0, 'needs'], ['title']),
      file.replace('instruction: draft}', 'instruction: draft, needs: [title]}')],
    ['missing block key', writeValue(file, ['steps', 1, 'shell'], 'bash'), file.replace(second, second + '    shell: bash\n')],
    ['move comments', moveStep(file, 0, 1), file.replace(first + second, second + first)],
    ['move flow comments', moveStep(flow, 0, 1), `kind: Workflow
steps: [
  # Second
  {name: second, run: pwd}, # directory
  # First
  {name: first, run: date} # date
]
`],
    ['remove flow comments', removeStep(flow, 0), flow.replace('  # First\n  {name: first, run: date}, # date\n', '')],
    ['remove comments and instruction', removeStep(file, 0), file.replace(first, '').replace(instruction, '')],
    ['step and instruction', renameStep(file, 0, 'compose'),
      file.replaceAll('name: draft', 'name: compose').replace('instruction: draft', 'instruction: compose')],
    ['result and later reads', renameValue(file, ['instructions', 0, 'outputs', 0], 'letter', { giver: 0, isShared: false }),
      file.replaceAll('name: note', 'name: letter').replaceAll('[note]', '[letter]')
        .replace('echo .workflow.note\n', 'echo .workflow.letter\n')
        .replaceAll('{{ workflow.note }}', '{{ workflow.letter }}')],
    ['first item', insertItem('steps: [] # here\n', ['steps'], { name: 'read', run: 'date' }),
      'steps: # here\n  - name: read\n    run: date\n'],
    ['last item', writeValue(`inputs:\n  - {name: note}\n${flow}`, ['inputs', 0], null), flow],
    ['last step', removeStep('kind: Workflow\nsteps:\n  - {name: read, run: date}\n', 0), 'kind: Workflow\nsteps:\n  []\n'],
    ['move a flow step off a shared line',
      moveStep('kind: Workflow\nsteps: [\n  {name: read, run: date}, # day\n  {name: other, run: pwd}, {name: send, run: echo}\n]\n', 0, 1),
      'kind: Workflow\nsteps: [\n  {name: other, run: pwd}, # day\n  {name: read, run: date}, {name: send, run: echo}\n]\n'],
    ['lines before a deeper comment', writeValue('a:\n  prompt: Read\n    # ours\n', ['a', 'prompt'], 'Read\nit'),
      'a:\n  prompt: "Read\\nit"\n    # ours\n'],
    ['another name in a script that also has the words',
      renameValue('kind: Workflow\ninputs: [{name: note}]\nsteps: [{name: a, run: echo workflow.note .workflow.note}]\n', ['inputs', 0], 'memo', { isShared: false }),
      'kind: Workflow\ninputs: [{name: memo}]\nsteps: [{name: a, run: echo workflow.note .workflow.memo}]\n'],
    ['another name in the arguments of a call',
      renameValue('kind: Workflow\ninputs: [{name: note}]\nsteps:\n  - name: send\n    call: shop.send\n    with:\n      to: ["{{ workflow.note }}", 3]\n      text: {body: "Dear {{ workflow.note }}"}\n', ['inputs', 0], 'memo', { isShared: false }),
      'kind: Workflow\ninputs: [{name: memo}]\nsteps:\n  - name: send\n    call: shop.send\n    with:\n      to: ["{{ workflow.memo }}", 3]\n      text: {body: "Dear {{ workflow.memo }}"}\n'],
    ['another name in the list of forEach',
      renameValue('kind: Workflow\ninputs: [{name: people}]\nsteps:\n  - name: review\n    uses: review-a-change\n    forEach:\n      reviewer: "{{ workflow.people }}"\n', ['inputs', 0], 'reviewers', { isShared: false }),
      'kind: Workflow\ninputs: [{name: reviewers}]\nsteps:\n  - name: review\n    uses: review-a-change\n    forEach:\n      reviewer: "{{ workflow.reviewers }}"\n'],
    ['an event in place of none', changeStart('kind: Workflow\nruns: {onEvent: {}}\nsteps: []\n', 'onEvent', 'shop.sold'),
      'kind: Workflow\nruns: {onEvent: {shop.sold: {}}}\nsteps: []\n'],
    ['flow lines', writeValue('steps: [{name: read, run: date}]', ['steps', 0, 'run'], 'date\npwd'),
      'steps: [{name: read, run: "date\\npwd"}]'],
  ])('%s', (_, result, expected) => expect(result).toBe(expected))

  it('declares a sign-in at the start and an event field at its first use', () => {
    const events = {
      'box.changed': {
        service: 'Box', label: null, schedule: '* * * * *', signIn: { slug: 'box', access: ['read'] }, watcher: null,
        inputs: [{ name: 'items', type: 'number', many: true, optional: true }],
      },
      'shop.sold': { service: 'Shop', label: null, schedule: null, signIn: null, watcher: null, inputs: [{ name: 'items', type: 'text', many: false, optional: true }] },
      'shop.returned': { service: 'Shop', label: null, schedule: null, signIn: null, watcher: null, inputs: [{ name: 'items', type: 'text', many: false, optional: true }] },
    }
    const steps = (text: string) => workflowSteps(readWorkflow(text)!, events, {})
    const start = 'kind: Workflow\nruns: {onDemand: true}\nsteps: [{name: print, run: date}]\n'
    const changed = changeStart(start, 'onEvent', 'box.changed', events['box.changed'])
    const event = declareInputs(changed, steps(start), steps(changed))
    expect(event).toBe(start.replace('onDemand: true', 'onEvent: {box.changed: {}}') + 'inputs:\n  - {name: account, type: box}\n')
    const script = event.replace('run: date', 'run: echo .workflow.items')
    const used = declareInputs(script, steps(event), steps(script))
    expect(used).toBe(script + '  - {name: items, type: number, many: true, optional: true}\n')
    const daily = changeStart(used, 'onSchedule', '0 9 * * *')
    expect(steps(declareInputs(daily, steps(used), steps(daily))).steps[0]!.missing)
      .toEqual([{ name: 'items', field: 'run' }])

    const hidden = used.replace('echo .workflow.items', `"echo ['workflow']['items']"`)
    const hiddenDaily = changeStart(hidden, 'onSchedule', '0 9 * * *')
    expect(declareInputs(hiddenDaily, steps(hidden), steps(hiddenDaily))).toContain('{name: items')
    expect(possibleReaders(steps(hidden), 'items')).toEqual(['Print'])
    expect(possibleReaders(steps(hidden), 'items', 0)).toEqual(['Print'])

    const called = event.replace('run: date', 'call: shop.send, with: {post: {to: ["{{ workflow.items }}"]}}')
    expect(declareInputs(called, steps(event), steps(called))).toBe(called + '  - {name: items, type: number, many: true, optional: true}\n')

    const sold = 'kind: Workflow\nruns: {onEvent: {shop.sold: {when: "{{ event.items }}", includeBots: true}}}\nsteps: [{name: print, outputs: [{name: items, value: tea}]}, {name: read, run: echo .workflow.items}]\n'
    expect(changeStart(sold, 'onEvent', 'shop.returned', events['shop.returned'])).toBe(sold.replace('shop.sold', 'shop.returned'))
    const described = writeValue(sold, ['description'], 'Print it')
    expect(declareInputs(described, steps(sold), steps(described))).toBe(described)
  })

  it('makes an input optional for another event only when no line of inputs under the event fills it', () => {
    const event = { service: 'Shop', label: null, schedule: null, signIn: null, watcher: null, inputs: [] }
    const events = { 'shop.sold': event, 'shop.returned': event }
    const steps = (text: string) => workflowSteps(readWorkflow(text)!, events, {})
    const sold = 'kind: Workflow\nruns: {onEvent: {shop.sold: {inputs: {buyer: "{{ event.name }}"}}}}\ninputs: [{name: buyer, type: text}, {name: note, type: text}]\nsteps: []\n'
    const returned = changeStart(sold, 'onEvent', 'shop.returned', event)
    expect(declareInputs(returned, steps(sold), steps(returned)))
      .toBe(sold.replace('shop.sold', 'shop.returned').replace('note, type: text', 'note, type: text, optional: true'))
  })

  it.each(['steps: [', 'steps: [draft]', 'steps: &steps []', 'steps: [{<<: {name: read}}]', 'runs: {onEvent: []}'])(
    'leaves %s to the YAML tab', (part) => expect(readWorkflow(`kind: Workflow\n${part}`)).toBeNull(),
  )
})
