import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

import type { AgentSchedule } from '../src/api/types'

const suffix = crypto.randomUUID().slice(0, 8)
test.use({ extraHTTPHeaders: { 'X-Forwarded-Email': `schedules-${suffix}@druks.test` } })

// A schedule that stays would start its tasks again on each weekday.
test.afterEach(async ({ request }) => {
  for (const path of ['/api/schedules', '/api/apps/chat/reminders']) {
    for (const { id } of await (await request.get(path)).json()) await request.delete(`${path}/${id}`)
  }
})

interface Reminder {
  id: string
  body: string
  nextSendAt: string
}

async function createAgent(request: APIRequestContext): Promise<string> {
  const response = await request.post('/api/agents', {
    data: {
      name: `Planner ${crypto.randomUUID().slice(0, 8)}`, description: '', instructions: 'Say OK.', skills: [], services: [],
      harness: 'claude', model: 'anthropic/claude-sonnet-4-6', isPrivate: true,
    },
  })
  expect(response.status(), await response.text()).toBe(201)
  return (await response.json()).id
}

async function getSchedule(request: APIRequestContext, agentId: string, id: string) {
  const response = await request.get(`/api/agents/${agentId}/schedules`)
  expect(response.status(), await response.text()).toBe(200)
  const schedules: AgentSchedule[] = await response.json()
  return schedules.find((schedule) => schedule.id === id)
}

/** A schedule on weekdays at 09:00 for North and South. It reports in a chat, which can also
 * hold reminders. */
async function createSchedule(request: APIRequestContext, agentId: string, task: string) {
  const response = await request.post(`/api/agents/${agentId}/schedules`, {
    data: { task, for_each: ['North', 'South'], cron: '0 9 * * 1-5', room: null },
  })
  expect(response.status(), await response.text()).toBe(201)
  const { id } = await response.json()
  return (await getSchedule(request, agentId, id))!
}

async function createReminder(
  request: APIRequestContext, data: { body: string, conversation_id: string | null, cron?: string, send_at?: string },
): Promise<Reminder> {
  const response = await request.post('/api/apps/chat/reminders', { data })
  expect(response.status(), await response.text()).toBe(201)
  return response.json()
}

async function getReminder(request: APIRequestContext, id: string) {
  const response = await request.get('/api/apps/chat/reminders')
  expect(response.status(), await response.text()).toBe(200)
  const reminders: Reminder[] = await response.json()
  return reminders.find((reminder) => reminder.id === id)
}

async function setTimezone(request: APIRequestContext, timezone: string) {
  const response = await request.patch('/api/settings/personal', { data: { timezone } })
  expect(response.status(), await response.text()).toBe(200)
}

/** The window that changes the schedule or the reminder with the name. */
function getDialog(page: Page, name: string) {
  return page.getByRole('dialog', { name: 'Change the time' }).filter({ hasText: name })
}

test('a new time keeps the pause', async ({ page, request }) => {
  const task = `Check the pump ${suffix}`
  const agentId = await createAgent(request)
  const { id } = await createSchedule(request, agentId, task)
  const pause = await request.patch(`/api/schedules/${id}`, { data: { isEnabled: false } })
  expect(pause.status(), await pause.text()).toBe(200)

  await page.goto('/schedules')
  const entry = page.getByRole('button', { name: task })
  const dialog = getDialog(page, task)
  await entry.click()
  await dialog.getByLabel('Time', { exact: true }).fill('10:00')
  await dialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(dialog).toBeHidden()

  await page.reload()
  await expect(entry).toContainText('10:00')
  await expect(entry).toContainText('Weekdays')
  // Paused is the last section, so an entry that follows its heading is paused.
  await expect(page.getByRole('main')).toMatchAriaSnapshot(`
    - heading "Paused"
    - list:
      - listitem:
        - button /${task}/
  `)
  await entry.click()
  await expect(dialog.getByRole('button', { name: 'Resume' })).toBeVisible()
  expect(await getSchedule(request, agentId, id)).toMatchObject({ cron: '0 10 * * 1,2,3,4,5', isEnabled: false, nextRunAt: null })
})

test('a day less', async ({ page, request }) => {
  const task = `Sweep the yard ${suffix}`
  const agentId = await createAgent(request)
  const { id } = await createSchedule(request, agentId, task)

  await page.goto('/schedules')
  const entry = page.getByRole('button', { name: task })
  const dialog = getDialog(page, task)
  await entry.click()
  await dialog.getByRole('checkbox', { name: 'Friday' }).uncheck()
  await expect(dialog).toContainText('Changes when you save')
  await dialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(dialog).toBeHidden()

  await page.reload()
  await entry.click()
  for (const day of ['Monday', 'Tuesday', 'Wednesday', 'Thursday']) {
    await expect(dialog.getByRole('checkbox', { name: day })).toBeChecked()
  }
  for (const day of ['Friday', 'Saturday', 'Sunday']) {
    await expect(dialog.getByRole('checkbox', { name: day })).not.toBeChecked()
  }
  await expect(dialog.getByLabel('Time', { exact: true })).toHaveValue('09:00')
  await expect(dialog.getByRole('button', { name: 'Pause' })).toBeVisible()
  expect(await getSchedule(request, agentId, id)).toMatchObject({ cron: '0 9 * * 1,2,3,4', isEnabled: true })
})

test('an item more', async ({ page, request }) => {
  const task = `Count the boats ${suffix}`
  const agentId = await createAgent(request)
  const { id } = await createSchedule(request, agentId, task)

  await page.goto(`/agents/${agentId}`)
  await page.getByRole('region', { name: 'Schedules' }).getByRole('button', { name: task, exact: true }).click()
  const dialog = getDialog(page, task)
  const items = dialog.getByLabel('Run it once for each (optional)')
  await items.fill('West')
  await items.press('Enter')
  await expect(dialog.getByRole('button', { name: 'Remove West' })).toBeVisible()
  await dialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(dialog).toBeHidden()

  expect(await getSchedule(request, agentId, id)).toMatchObject({ forEach: [{ item: 'North' }, { item: 'South' }, { item: 'West' }] })
  await page.goto('/schedules')
  await expect(page.getByRole('button', { name: task })).toContainText('for 3')
})

test('pause, resume, delete', async ({ page, request }) => {
  const [firstTask, secondTask] = [`Feed the fish ${suffix}`, `Wash the van ${suffix}`]
  const agentId = await createAgent(request)
  const first = await createSchedule(request, agentId, firstTask)
  const second = await createSchedule(request, agentId, secondTask)

  await page.goto(`/agents/${agentId}`)
  const schedules = page.getByRole('region', { name: 'Schedules' })
  const toggle = schedules.getByRole('switch', { name: `Run ${firstTask} on its schedule` })
  await toggle.click()
  await expect(toggle).not.toBeChecked()
  await page.reload()
  await expect(schedules.getByRole('switch', { name: `Run ${secondTask} on its schedule` })).toBeChecked()
  await expect(toggle).not.toBeChecked()

  const entry = schedules.getByRole('button', { name: firstTask, exact: true })
  const dialog = getDialog(page, firstTask)
  await entry.click()
  await dialog.getByRole('button', { name: 'Resume' }).click()
  await expect(dialog).toBeHidden()
  await expect(toggle).toBeChecked()
  // The second schedule has the same times and never paused.
  const resumed = await getSchedule(request, agentId, first.id)
  expect(resumed!.nextRunAt).toBe((await getSchedule(request, agentId, second.id))!.nextRunAt)

  await entry.click()
  await dialog.getByRole('button', { name: 'Delete' }).click()
  await expect(dialog).toBeHidden()
  await page.reload()
  await expect(schedules.getByRole('switch', { name: `Run ${secondTask} on its schedule` })).toBeChecked()
  await expect(entry).toBeHidden()
  await page.goto('/schedules')
  await expect(page.getByRole('button', { name: secondTask })).toBeVisible()
  await expect(page.getByRole('button', { name: firstTask })).toBeHidden()
  expect(await getSchedule(request, agentId, first.id)).toBeUndefined()
  expect(await getSchedule(request, agentId, second.id)).toMatchObject({ isEnabled: true })
})

test('the limit of the list', async ({ page, context, request }) => {
  const task = `Read the meters ${suffix}`
  const agentId = await createAgent(request)
  const { id } = await createSchedule(request, agentId, task)
  // Druks refuses a list that repeats an item, so each item differs.
  const added = Array.from({ length: 99 }, (_, index) => `Meter ${index + 1}`)
  await context.grantPermissions(['clipboard-write'])

  await page.goto('/schedules')
  const entry = page.getByRole('button', { name: task })
  const dialog = getDialog(page, task)
  const removeLast = dialog.getByRole('button', { name: 'Remove Meter 99', exact: true })
  await entry.click()
  await page.evaluate((text) => navigator.clipboard.writeText(text), added.join('\n'))
  await dialog.getByLabel('Run it once for each (optional)').press('ControlOrMeta+V')
  await expect(removeLast).toBeVisible()
  await dialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(dialog.getByRole('alert')).toContainText('at most 100 items')
  expect(await getSchedule(request, agentId, id)).toMatchObject({ forEach: [{ item: 'North' }, { item: 'South' }] })

  await removeLast.click()
  await dialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(dialog).toBeHidden()
  const items = ['North', 'South', ...added.slice(0, -1)]
  expect(await getSchedule(request, agentId, id)).toMatchObject({ forEach: items.map((item) => ({ item })) })
  await expect(entry).toContainText('for 100')
})

test('a reminder that moves over midnight', async ({ page, request }) => {
  const body = `Call the bakery ${suffix}`
  await setTimezone(request, 'Asia/Tokyo')
  const agentId = await createAgent(request)
  const { conversationId } = await createSchedule(request, agentId, `Open the shop ${suffix}`)
  // Asia/Tokyo is nine hours ahead of UTC all year, so this is the date of tomorrow there.
  const date = new Date(Date.now() + (9 + 24) * 3_600_000).toISOString().slice(0, 10)
  const nextDate = new Date(Date.parse(date) + 24 * 3_600_000).toISOString().slice(0, 10)
  const { id } = await createReminder(request, { body, conversation_id: conversationId, send_at: `${date}T12:00:00+09:00` })

  await page.goto('/schedules')
  const entry = page.getByRole('button', { name: body })
  const dialog = getDialog(page, body)
  await entry.click()
  await dialog.getByLabel('Time', { exact: true }).fill('00:01')
  await dialog.getByLabel('Date', { exact: true }).fill(nextDate)
  await dialog.getByRole('button', { name: 'Save changes' }).click()
  await expect(dialog).toBeHidden()

  await page.reload()
  await entry.click()
  await expect(dialog.getByLabel('Date', { exact: true })).toHaveValue(nextDate)
  await expect(dialog.getByLabel('Time', { exact: true })).toHaveValue('00:01')
  const reminder = await getReminder(request, id)
  expect(Date.parse(reminder!.nextSendAt)).toBe(Date.parse(`${date}T15:01:00Z`))
})

test('one of two reminders', async ({ page, request }) => {
  const agentId = await createAgent(request)
  const { conversationId } = await createSchedule(request, agentId, `Close the shop ${suffix}`)
  const first = await createReminder(request, { body: `Stretch your legs ${suffix}`, conversation_id: conversationId, cron: '0 8 * * 1-5' })
  const second = await createReminder(request, { body: `Drink some water ${suffix}`, conversation_id: conversationId, cron: '0 17 * * 1-5' })

  await page.goto('/schedules')
  await page.getByRole('button', { name: first.body }).click()
  const dialog = getDialog(page, first.body)
  await dialog.getByRole('button', { name: 'Delete' }).click()
  await expect(dialog).toBeHidden()

  await page.reload()
  await expect(page.getByRole('button', { name: second.body })).toContainText('17:00')
  await expect(page.getByRole('button', { name: first.body })).toBeHidden()
  expect(await getReminder(request, first.id)).toBeUndefined()
  expect(await getReminder(request, second.id)).toEqual(second)
})

test('a new time zone', async ({ page, request }) => {
  const [task, body] = [`Lock the gate ${suffix}`, `Water the plants ${suffix}`]
  await setTimezone(request, 'UTC')
  const agentId = await createAgent(request)
  const schedule = await createSchedule(request, agentId, task)
  const reminder = await createReminder(request, { body, conversation_id: schedule.conversationId, cron: '0 9 * * *' })

  await page.goto('/schedules')
  // A direct link to a settings page takes a person who has no model yet to Set up Druks.
  await page.getByRole('navigation', { name: 'Dock' }).getByRole('link', { name: 'Settings' }).click()
  await page.getByRole('link', { name: 'Preferences' }).click()
  await page.getByLabel('Timezone', { exact: true }).selectOption('Asia/Tokyo')
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page.getByText('Saved', { exact: true })).toBeVisible()

  await page.goto('/schedules')
  await expect(page.getByRole('button', { name: task })).toContainText('09:00')
  await expect(page.getByRole('button', { name: body })).toContainText('09:00')
  // 09:00 in Asia/Tokyo is 00:00 UTC.
  const { nextRunAt } = (await getSchedule(request, agentId, schedule.id))!
  const { nextSendAt } = (await getReminder(request, reminder.id))!
  expect(new Date(nextRunAt!).toISOString().slice(11, 16)).toBe('00:00')
  expect(new Date(nextSendAt).toISOString().slice(11, 16)).toBe('00:00')
})

test('the messages of a deleted reminder', async ({ page, request }) => {
  const [task, body] = [`Mop the floor ${suffix}`, `Take a break ${suffix}`]
  const agentId = await createAgent(request)
  const { conversationId } = await createSchedule(request, agentId, task)
  const { id } = await createReminder(request, { body, conversation_id: conversationId, cron: '* * * * *' })
  const listMessages = async () => {
    const response = await request.get(`/api/apps/chat/conversations/${conversationId}`)
    expect(response.status(), await response.text()).toBe(200)
    const { messages }: { messages: { id: string, body: string }[] } = await response.json()
    return messages.map((message) => ({ id: message.id, body: message.body }))
  }

  await expect.poll(async () => (await listMessages()).map((message) => message.body), { timeout: 120_000 }).toContain(body)
  const messages = await listMessages()
  await page.goto('/schedules')
  await page.getByRole('button', { name: body }).click()
  const dialog = getDialog(page, body)
  await dialog.getByRole('button', { name: 'Delete' }).click()
  await expect(dialog).toBeHidden()

  expect(await listMessages()).toEqual(messages)
  expect(await getReminder(request, id)).toBeUndefined()
  await page.reload()
  await expect(page.getByRole('button', { name: task })).toBeVisible()
  await expect(page.getByRole('button', { name: body })).toBeHidden()
})
