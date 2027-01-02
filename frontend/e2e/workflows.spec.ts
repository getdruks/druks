import type { APIRequestContext, Page } from '@playwright/test'

import { compose, expect, Gate, startConversation, test } from './fixtures'

// The suite runs again on the same install with no cleanup, so each name has a random last word.
const suffix = Math.random().toString(36).slice(2, 8)

/** The name of a Workflow file, and the label that the pages show for it. */
function workflow(word: string) {
  return { name: `e2e-${word}-${suffix}`, label: `E2e ${word} ${suffix}` }
}

const echo = workflow('echo')
const fail = workflow('fail')
const wait = workflow('wait')
const twins = workflow('twins')
const gone = workflow('gone')
const used = workflow('used')
const caller = workflow('caller')
const yearly = workflow('yearly')

// The button reads "Start another" while a run works.
const START = /^Start (now|another)$/

const NOTE_STEPS = `outputs:
  - {name: note, type: text}
steps:
  - name: write
    outputs:
      - {name: note, type: text, value: kept}
`

const BODIES = {
  [echo.name]: `runs: {onDemand: true}
inputs:
  - {name: message, type: text}
  - {name: count, type: number, optional: true}
outputs:
  - {name: echo, type: text}
steps:
  - name: repeat
    outputs:
      - {name: echo, type: text, value: "{{ workflow.message }} x {{ workflow.count or 1 }}"}
`,
  [fail.name]: `runs: {onDemand: true}
steps:
  - {name: fail, run: "echo 'this step always fails' >&2; exit 3"}
`,
  [wait.name]: `runs: {onDemand: true}
steps:
  - {name: wait, run: sleep 90}
`,
  // The pages show "Print text" for both steps.
  [twins.name]: `runs: {onDemand: true}
steps:
  - {name: print_text, run: echo body one}
  - {name: print__text, run: echo body two}
`,
  [gone.name]: `runs: {onDemand: true}\n${NOTE_STEPS}`,
  [used.name]: `runs: {onDemand: true}\n${NOTE_STEPS}`,
  [caller.name]: `runs: {onDemand: true}
steps:
  - {name: call, uses: ${used.name}}
`,
  [yearly.name]: `runs: {onSchedule: "15 4 1 3 *"}\n${NOTE_STEPS}`,
}

/** Restart web and wait until it answers. Druks loads the Workflow files at its start. */
async function restartWeb(request: APIRequestContext) {
  compose('restart', 'web')
  await expect.poll(() => request.get('/health').then((response) => response.ok(), () => false)).toBe(true)
}

async function startRun(request: APIRequestContext, name: string, inputs: Record<string, unknown> = {}): Promise<string> {
  const response = await request.post(`/api/workflows/${name}/start`, { data: inputs })
  expect(response.status(), await response.text()).toBe(202)
  return (await response.json()).id
}

async function getRunState(request: APIRequestContext, id: string): Promise<string> {
  const response = await request.get(`/api/runs/${id}`)
  expect(response.status(), await response.text()).toBe(200)
  return (await response.json()).run.state
}

async function countRuns(request: APIRequestContext, name: string): Promise<number> {
  const response = await request.get(`/api/workflows/${name}`)
  expect(response.status(), await response.text()).toBe(200)
  return (await response.json()).runs.length
}

async function readStoredText(request: APIRequestContext, name: string): Promise<string> {
  const response = await request.get(`/api/workflows/files/${name}.yaml`)
  expect(response.status(), await response.text()).toBe(200)
  return (await response.json()).text
}

async function deleteWorkflow(page: Page, { name, label }: { name: string, label: string }) {
  await page.goto(`/workflows/${name}`)
  await page.getByRole('button', { name: `More for ${label}` }).click()
  await page.getByRole('button', { name: 'Delete', exact: true }).click()
  await page.getByRole('alertdialog', { name: `Delete “${label}”?` }).getByRole('button', { name: 'Delete workflow' }).click()
}

test.beforeAll(async ({ playwright }) => {
  const request = await playwright.request.newContext()
  for (const [name, body] of Object.entries(BODIES)) {
    const text = `apiVersion: druks/v1\nkind: Workflow\nname: ${name}\ndescription: Made by the end-to-end tests.\n${body}`
    const response = await request.post('/api/workflows/files', { data: { text } })
    expect(response.status(), await response.text()).toBe(201)
  }
  await restartWeb(request)
  await request.dispose()
})

test('a command in a chat starts the workflow, and its link opens the run', async ({ page, request }) => {
  const before = await countRuns(request, echo.name)
  const log = page.getByRole('log', { name: 'Messages' })

  await startConversation(page, `!${echo.name} "two words"`)
  await expect(log).toContainText(`${echo.label} started.`)
  const popup = page.waitForEvent('popup')
  await log.getByRole('link', { name: 'Open the run' }).click()
  await expect((await popup).getByRole('region', { name: 'Echo' })).toContainText('two words x 1')
  expect(await countRuns(request, echo.name)).toBe(before + 1)
})

test('a command with no value shows its use and starts nothing', async ({ page, request }) => {
  const before = await countRuns(request, echo.name)
  const log = page.getByRole('log', { name: 'Messages' })

  await startConversation(page, `!${echo.name}`)
  await expect(log.getByRole('code')).toHaveText(`!${echo.name} <message>`)
  await expect(log.getByRole('link', { name: 'Open the run' })).toHaveCount(0)
  expect(await countRuns(request, echo.name)).toBe(before)
})

test('Use my last inputs fills in the last inputs of the person', async ({ page, request, browser }) => {
  await startRun(request, echo.name, { message: 'my message', count: 7 })
  const coworker = await browser.newPage({ extraHTTPHeaders: { 'X-Forwarded-Email': `coworker-${suffix}@druks.test` } })
  await startRun(coworker.request, echo.name, { message: 'their message', count: 9 })
  await coworker.close()
  const before = await countRuns(request, echo.name)
  const start = page.getByRole('dialog', { name: echo.label })
  const message = start.getByRole('textbox', { name: 'Message' })

  await page.goto(`/workflows/${echo.name}`)
  await page.getByRole('button', { name: START }).click()
  await start.getByRole('button', { name: 'Use my last inputs' }).click()
  await expect(message).toHaveValue('my message')
  await expect(start.getByRole('textbox', { name: 'Count' })).toHaveValue('7')
  await message.fill('my new message')
  await start.getByRole('button', { name: echo.label, exact: true }).click()
  await expect(start).toBeHidden()
  await expect.poll(() => countRuns(request, echo.name)).toBe(before + 1)
  const entry = (text: string) => page.getByRole('region', { name: 'History' }).getByRole('listitem').filter({ hasText: `Message: ${text}` })
  for (const text of ['my message', 'their message', 'my new message']) {
    await expect(entry(text)).toHaveCount(1)
  }
  await entry('my new message').getByRole('link').click()
  await expect(page.getByRole('region', { name: 'Echo' })).toContainText('my new message x 7')
})

test('the form refuses an empty message and a count that is no number', async ({ page }) => {
  const starts: string[] = []
  page.on('request', (sent) => {
    if (sent.method() === 'POST' && new URL(sent.url()).pathname === `/api/workflows/${echo.name}/start`) starts.push(sent.url())
  })
  const start = page.getByRole('dialog', { name: echo.label })
  const message = start.getByRole('textbox', { name: 'Message' })
  const count = start.getByRole('textbox', { name: 'Count' })
  const submit = start.getByRole('button', { name: echo.label, exact: true })

  await page.goto(`/workflows/${echo.name}`)
  await page.getByRole('button', { name: START }).click()
  await submit.click()
  await expect(start.getByText('1 field needs a value: Message')).toBeVisible()
  await message.fill('a message')
  await count.pressSequentially('1e')
  await submit.click()
  await expect(start.getByText('1 field needs a change: Count')).toBeVisible()
  await expect(count).toHaveAttribute('aria-invalid', 'true')
  expect(starts).toEqual([])
})

test('Try again after a failed run adds one run', async ({ page, request }) => {
  const first = await startRun(request, fail.name)
  await expect.poll(() => getRunState(request, first)).toBe('failed')

  await page.goto(`/workflows/${fail.name}`)
  await expect(page.getByRole('heading', { name: 'Stopped at “Fail”' })).toBeVisible()
  await page.getByRole('button', { name: 'Try again', exact: true }).click()
  await expect.poll(() => countRuns(request, fail.name)).toBe(2)
  expect(await getRunState(request, first)).toBe('failed')
})

test('the run of a deleted workflow keeps its result, and the list drops it after a restart', async ({ page, request }) => {
  const run = await startRun(request, gone.name)
  await expect.poll(() => getRunState(request, run)).toBe('finished')

  await deleteWorkflow(page, gone)
  await expect(page).toHaveURL('/workflows')
  await page.goto(`/runs/${run}`)
  await expect(page.getByRole('region', { name: 'Note' })).toContainText('kept')

  await restartWeb(request)
  await page.goto('/workflows')
  await expect(page.getByRole('link', { name: echo.label, exact: true })).toBeVisible()
  await expect(page.getByRole('link', { name: gone.label, exact: true })).toHaveCount(0)
})

test('Remove this step removes only the selected one of two steps with one label', async ({ page, request }) => {
  const editor = `/workflows/edit?file=${twins.name}.yaml`
  const steps = page.getByRole('region', { name: 'Steps', exact: true })
  const save = page.getByRole('button', { name: 'Save', exact: true })

  await page.goto(editor)
  await steps.getByRole('button', { name: 'echo body two' }).click()
  await page.getByRole('button', { name: 'Remove this step' }).click()
  await expect(page.getByText('Print text is removed.')).toBeVisible()
  await expect(save).toBeEnabled()
  await save.click()
  await expect(page).toHaveURL(`/workflows/${twins.name}`)

  await page.goto(editor)
  await expect(steps.getByRole('button', { name: 'echo body' })).toHaveCount(1)
  const text = await readStoredText(request, twins.name)
  expect(text).toContain('echo body one')
  expect(text).not.toContain('echo body two')
})

test('the second of two tabs that change one file keeps its text and does not overwrite the first', async ({ page }) => {
  async function openDescription(tab: Page) {
    await tab.goto(`/workflows/edit?file=${echo.name}.yaml`)
    await tab.getByRole('region', { name: 'Steps', exact: true }).getByRole('button', { name: 'Setup' }).click()
    return tab.getByRole('textbox', { name: 'Description' })
  }
  const first = `Changed in the first tab ${suffix}`
  const second = `Changed in the second tab ${suffix}`
  const secondTab = await page.context().newPage()
  const firstDescription = await openDescription(page)
  const secondDescription = await openDescription(secondTab)
  await firstDescription.fill(first)
  await secondDescription.fill(second)

  const firstSave = page.getByRole('button', { name: 'Save', exact: true })
  await expect(firstSave).toBeEnabled()
  await firstSave.click()
  await expect(page).toHaveURL(`/workflows/${echo.name}`)
  const secondSave = secondTab.getByRole('button', { name: 'Save', exact: true })
  await expect(secondSave).toBeEnabled()
  await secondSave.click()
  await expect(secondTab.getByRole('alert')).toContainText('The file changed after you opened it.')
  await expect(secondDescription).toHaveValue(second)

  await expect(await openDescription(await page.context().newPage())).toHaveValue(first)
})

test('Save stays off for the name of another file, a new name and another kind', async ({ page, request }) => {
  const stored = await readStoredText(request, fail.name)
  const file = page.getByRole('textbox', { name: 'Workflow', exact: true })
  const save = page.getByRole('button', { name: 'Save', exact: true })

  await page.goto(`/workflows/edit?file=${fail.name}.yaml&tab=yaml`)
  for (const text of [
    stored.replace(`name: ${fail.name}`, `name: ${echo.name}`),
    stored.replace(`name: ${fail.name}`, `name: e2e-renamed-${suffix}`),
    stored.replace('kind: Workflow', 'kind: Step'),
  ]) {
    await file.fill(text)
    await expect(page.getByText('Not valid', { exact: true })).toBeVisible()
    await expect(save).toBeDisabled()
  }
  expect(await readStoredText(request, fail.name)).toBe(stored)
})

test('a file that another file uses is not deleted', async ({ page, request }) => {
  await deleteWorkflow(page, used)
  await expect(page.getByRole('alert')).toContainText(`${caller.name}.yaml`)
  for (const { name } of [used, caller]) {
    expect(await readStoredText(request, name)).toContain(`name: ${name}`)
  }
})

test('cancel stops one of two runs', async ({ page, request }) => {
  const first = await startRun(request, wait.name)
  const second = await startRun(request, wait.name)
  for (const run of [first, second]) {
    await expect.poll(() => getRunState(request, run)).toBe('running')
  }
  const dialog = page.getByRole('dialog')
  const confirm = dialog.getByRole('button', { name: 'Stop the work', exact: true })
  const back = dialog.getByRole('button', { name: 'Keep it going' })
  const cancel = page.getByRole('button', { name: 'Stop the work', exact: true })
  const sent: string[] = []
  const gate = new Gate()
  await page.route(`**/api/runs/${first}/cancel`, async (route) => {
    sent.push(route.request().method())
    await gate.opened
    await route.continue()
  })

  await page.goto(`/runs/${first}`)
  await cancel.click()
  await dialog.getByRole('textbox', { name: 'Reason optional' }).fill(`Stopped by the end-to-end tests ${suffix}`)
  await confirm.click()
  await expect(confirm).toBeDisabled()
  await expect(back).toBeDisabled()
  gate.open()
  await expect.poll(() => getRunState(request, first)).toBe('cancelled')

  await page.reload()
  await expect(page.getByRole('heading', { name: /^Stopped/ })).toBeVisible()
  await expect(cancel).toHaveCount(0)
  expect(sent).toEqual(['POST'])
  expect(await getRunState(request, second)).toBe('running')

  const response = await request.post(`/api/runs/${second}/cancel`, { data: { reason: `Stopped by the end-to-end tests ${suffix}` } })
  expect(response.status(), await response.text()).toBe(200)
})

test('Run now runs a paused schedule, and the schedule stays paused', async ({ page, request }) => {
  const entry = page.getByRole('button', { name: yearly.label })
  const dialog = page.getByRole('dialog', { name: 'Change the time' }).filter({ hasText: yearly.label })

  await page.goto('/schedules')
  await entry.click()
  await dialog.getByRole('button', { name: 'Pause', exact: true }).click()
  await expect(dialog).toBeHidden()
  await entry.click()
  await expect(dialog.getByRole('button', { name: 'Resume', exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: 'Run now', exact: true }).click()

  // The page of a run does not read the run again after a 404.
  const link = dialog.getByRole('link', { name: 'Open the run' })
  const run = (await link.getAttribute('href'))!.split('/').at(-1)
  await expect.poll(() => request.get(`/api/runs/${run}`).then((response) => response.status())).toBe(200)
  await link.click()
  await expect(page.getByRole('region', { name: 'Note' })).toContainText('kept')
  const response = await request.get(`/api/workflows/${yearly.name}`)
  const { isPaused, schedule } = await response.json()
  expect({ isPaused, schedule }).toEqual({ isPaused: true, schedule: '15 4 1 3 *' })
})
