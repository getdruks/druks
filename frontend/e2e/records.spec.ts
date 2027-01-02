import { fileURLToPath } from 'node:url'

import { expect, test as base, type APIRequestContext, type Page, type Route } from '@playwright/test'

import { compose } from './fixtures'

const ACTIONS = '/api/e2e_records/actions/records'
const KEY_FIELDS: Record<string, string> = { topic: 'name', post: 'title', parcel: 'code' }
const APPROVE = 'Approve'
// Two pictures with one size and other pixels.
const RED_PICTURE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAAD0lEQVR4AQEEAPv/ANwoKAMQAS0xPbAvAAAAAElFTkSuQmCC', 'base64')
const BLUE_PICTURE = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAAD0lEQVR4AQEEAPv/AChQ3AH4AVWo72dJAAAAAElFTkSuQmCC', 'base64')

interface Row {
  record: string
  id: number
  key: string
}

/** startRun waits until the run asks its question. The end of the test cancels a run that still asks. */
const test = base.extend<{ startRun: (row: Row, workflow: string) => Promise<string> }>({
  startRun: async ({ request }, provide) => {
    const runs: string[] = []
    await provide(async (row, workflow) => {
      const response = await request.post(`${ACTIONS}/${row.record}/${row.id}/workflows/${workflow}/start`, { data: {} })
      expect(response.status(), await response.text()).toBe(202)
      const { id } = await response.json()
      runs.push(id)
      await expect.poll(async () => (await request.get(`/api/gates/${id}`)).status()).toBe(200)
      return id
    })
    for (const run of runs) {
      if ((await request.get(`/api/gates/${run}`)).ok()) {
        const response = await request.post(`/api/runs/${run}/cancel`, { data: { reason: 'The test ended.' } })
        expect(response.status(), await response.text()).toBe(200)
      }
    }
  },
})

// A second install of the same file changes nothing, so each run of the suite installs it.
test.beforeAll(async ({ request }) => {
  // compose runs in the folder of the installation, so the path is absolute.
  compose('cp', fileURLToPath(new URL('records.yaml', import.meta.url)), 'web:/app/data/manifests/e2e-records.yaml')
  compose('run', '--rm', 'web', 'druks', 'init-db')
  compose('restart', 'web')
  await expect.poll(() => request.get('/health').then((response) => response.ok(), () => false)).toBe(true)
})

// The suite runs again on the same install, so each key has a random part.
function makeKey(record: string) {
  return `${record}_${Math.random().toString(36).slice(2, 8)}`
}

async function addRow(request: APIRequestContext, record: string, values: Record<string, unknown> = {}): Promise<Row> {
  const key = makeKey(record)
  const response = await request.post(`${ACTIONS}/${record}/add`, { data: { [KEY_FIELDS[record]]: key } })
  expect(response.status(), await response.text()).toBe(201)
  const row = { record, id: (await response.json()).id, key }
  if (Object.keys(values).length) await editRow(request, row, values)
  return row
}

async function editRow(request: APIRequestContext, row: Row, values: Record<string, unknown>) {
  const response = await request.patch(`${ACTIONS}/${row.record}/${row.id}/edit`, { data: values })
  expect(response.status(), await response.text()).toBe(200)
}

/** The fields of the row, or undefined when the row is gone. */
async function getFields(request: APIRequestContext, row: Row) {
  const response = await request.get(`${ACTIONS}/${row.record}`, { params: { key: row.key } })
  expect(response.status(), await response.text()).toBe(200)
  return (await response.json()).rows[0]?.fields
}

async function getRunState(request: APIRequestContext, run: string) {
  const response = await request.get(`/api/runs/${run}`)
  expect(response.status(), await response.text()).toBe(200)
  return (await response.json()).run.state
}

async function upload(request: APIRequestContext, name: string, buffer: Buffer): Promise<string> {
  // Druks takes the type of a file from its name.
  const response = await request.post('/api/e2e_records/uploads', { multipart: { file: { name, mimeType: 'application/octet-stream', buffer } } })
  expect(response.status(), await response.text()).toBe(200)
  return (await response.json()).id
}

/** The link that opens a file on the page of its row. */
function getFileLink(page: Page, name: string) {
  return page.getByRole('listitem').filter({ hasText: name }).getByRole('link', { name: 'Open', exact: true })
}

async function getUsername(request: APIRequestContext): Promise<string> {
  const response = await request.get('/api/auth/me')
  expect(response.status(), await response.text()).toBe(200)
  return (await response.json()).account.username
}

test('a file stays, and a new one replaces it', async ({ page, request }) => {
  const post = await addRow(request, 'post')
  const cover = page.getByLabel('Cover', { exact: true })
  const save = page.getByRole('button', { name: 'Save changes', exact: true })
  const edit = page.getByRole('link', { name: 'Edit post', exact: true })
  const firstLink = getFileLink(page, 'first.txt')
  const secondLink = getFileLink(page, 'second.txt')

  await page.goto(`/e2e_records/post/${post.id}`)
  await edit.click()
  await cover.setInputFiles({ name: 'first.txt', mimeType: 'text/plain', buffer: Buffer.from('The first file.') })
  await save.click()
  await expect(firstLink).toBeVisible()

  await edit.click()
  await page.getByLabel('Remark', { exact: true }).fill('A remark.')
  await save.click()
  await expect(page.getByRole('status').filter({ hasText: `${post.key} saved.` })).toBeVisible()
  await expect(firstLink).toBeVisible()

  await edit.click()
  await cover.setInputFiles({ name: 'second.txt', mimeType: 'text/plain', buffer: Buffer.from('The second file.') })
  await save.click()
  await expect(secondLink).toBeVisible()

  await page.reload()
  await expect(secondLink).toBeVisible()
  await expect(firstLink).toHaveCount(0)
  expect(await (await request.get((await secondLink.getAttribute('href'))!)).text()).toBe('The second file.')
})

test('the Inbox opens the row at the selected question', async ({ page, request, startRun }) => {
  const topic = await addRow(request, 'topic', { brief: 'Is the topic ready?' })
  const run = await startRun(topic, 'ask_once')

  await page.goto('/')
  await page.getByRole('tabpanel').getByText(topic.key, { exact: true }).click()
  await page.getByRole('link', { name: 'Open the topic' }).click()
  await expect(page).toHaveURL((url) => url.pathname === `/e2e_records/topic/${topic.id}` && url.searchParams.get('run') === run)
  await expect(page.getByRole('button', { name: 'Confirm', exact: true })).toBeVisible()
})

test('a late answer gets an alert and the next question', async ({ page, context, request, startRun }) => {
  const topic = await addRow(request, 'topic', { questions: ['Which color?'], more_questions: ['Which size?'] })
  const run = await startRun(topic, 'ask_twice')
  const heldAnswers: Route[] = []
  await page.route(`**/api/gates/${run}/answer`, (route) => void heldAnswers.push(route), { times: 1 })
  await page.goto(`/e2e_records/topic/${topic.id}`)
  const secondTab = await context.newPage()
  await secondTab.goto(`/e2e_records/topic/${topic.id}`)

  // The heading of the card is the question, so its input has a name of its own.
  await expect(page.getByRole('heading', { name: 'Which color?' })).toBeVisible()
  await page.getByLabel('Your answer').fill('red')
  await page.getByRole('button', { name: 'Send answer', exact: true }).click()
  await expect.poll(() => heldAnswers.length).toBe(1)
  await secondTab.getByLabel('Your answer').fill('blue')
  await secondTab.getByRole('button', { name: 'Send answer', exact: true }).click()
  await expect.poll(async () => {
    const response = await request.get(`/api/gates/${run}`)
    return response.ok() ? (await response.json()).ask.questions.map((question: { prompt: string }) => question.prompt) : []
  }).toEqual(['Which size?'])
  const { parkedAt } = await (await request.get(`/api/gates/${run}`)).json()

  await heldAnswers[0].continue()
  await expect(page.getByRole('alert').filter({ hasText: 'This question has an answer already.' })).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Which size?' })).toBeVisible()
  await expect(page.getByLabel('Your answer')).toHaveValue('')
  expect((await (await request.get(`/api/gates/${run}`)).json()).parkedAt).toBe(parkedAt)

  await page.getByLabel('Your answer').fill('large')
  await page.getByRole('button', { name: 'Send answer', exact: true }).click()
  await expect.poll(async () => (await getFields(request, topic)).result).toBe('first blue; second large')
})

test('an answered question leaves its page', async ({ page, request, startRun }) => {
  const first = await addRow(request, 'topic', { brief: 'Is the first topic ready?' })
  const second = await addRow(request, 'topic', { brief: 'Is the second topic ready?' })
  await startRun(first, 'ask_once')
  const secondRun = await startRun(second, 'ask_once')
  const firstPath = `/e2e_records/topic/${first.id}`

  await page.goto(firstPath)
  await page.getByRole('button', { name: 'Confirm', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Answer sent.' })).toBeVisible()
  await expect(page).not.toHaveURL((url) => url.pathname === firstPath)

  await page.goto(firstPath)
  await expect(page.getByRole('heading', { level: 1, name: first.key })).toBeVisible()
  // The page shows the row first and then reads its question.
  await expect(page.getByText('Loading the question…')).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Confirm', exact: true })).toHaveCount(0)
  await expect(page.getByRole('alert')).toHaveCount(0)
  expect((await request.get(`/api/gates/${secondRun}`)).status()).toBe(200)
})

test('Stop ends the run of one row', async ({ page, request, startRun }) => {
  const values = { questions: ['Which color?'], more_questions: ['Which size?'] }
  const first = await addRow(request, 'topic', values)
  const second = await addRow(request, 'topic', values)
  const firstRun = await startRun(first, 'ask_twice')
  const secondRun = await startRun(second, 'ask_twice')

  await page.goto(`/e2e_records/topic/${first.id}`)
  await page.getByRole('button', { name: 'Stop without answering', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: 'Stop the work', exact: true }).click()
  await expect.poll(() => getRunState(request, firstRun)).toBe('finished')
  expect((await getFields(request, first)).result).toBeNull()
  expect((await request.get(`/api/gates/${firstRun}`)).status()).toBe(409)
  expect((await request.get(`/api/gates/${secondRun}`)).status()).toBe(200)

  await page.goto(`/events?q=${first.key}`)
  await expect(page.getByRole('list', { name: 'Activity history' }).getByRole('button', { name: `first_round: stopped by ${await getUsername(request)}` })).toBeVisible()
})

test('a row inside a row joins the list of its parcel', async ({ page, request }) => {
  const parcel = await addRow(request, 'parcel')
  const otherParcel = await addRow(request, 'parcel')
  const item = makeKey('item')

  await page.goto(`/e2e_records/parcel/${parcel.id}/items`)
  await page.getByRole('button', { name: 'Add item', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'Add item' })
  await expect(dialog.getByLabel('Parcel')).toHaveCount(0)
  await dialog.getByLabel('Name').fill(item)
  await dialog.getByRole('button', { name: 'Add item', exact: true }).click()
  await expect(dialog).toBeHidden()
  await expect(page.getByRole('row', { name: item })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Items 1', exact: true })).toBeVisible()

  await page.goto(`/e2e_records/parcel/${otherParcel.id}/items`)
  await expect(page.getByText('No items yet')).toBeVisible()
})

test('a workflow with a form starts with its defaults', async ({ page, request }) => {
  const parcel = await addRow(request, 'parcel', { title: 'Books' })

  await page.goto(`/e2e_records/parcel/${parcel.id}`)
  // The header has one main button, Add item. The other actions are in its menu.
  await page.getByRole('button', { name: 'More', exact: true }).click()
  await page.getByRole('menuitem', { name: 'Weigh', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: 'Weigh' })
  // The form shows the value of the row that the workflow takes when nobody changes it.
  await expect(dialog.getByLabel('Title')).toHaveValue('Books')
  await expect(dialog.getByLabel('Factor')).toHaveValue('3')
  await dialog.getByRole('button', { name: 'Weigh', exact: true }).click()
  await expect.poll(() => getFields(request, parcel)).toMatchObject({ summary: 'weighed Books by 3', title: 'Books' })
})

test('a removed row cancels its run', async ({ page, request, startRun }) => {
  const topic = await addRow(request, 'topic', { brief: 'Is the topic ready?' })
  const run = await startRun(topic, 'ask_once')
  const remove = page.getByRole('button', { name: 'Remove topic', exact: true })
  const dialog = page.getByRole('dialog', { name: `Remove ${topic.key}?` })

  await page.goto(`/e2e_records/topic/${topic.id}?edit=1`)
  await remove.click()
  await dialog.getByRole('button', { name: 'Cancel', exact: true }).click()
  await expect(dialog).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Confirm', exact: true })).toBeVisible()
  expect(await getFields(request, topic)).toBeDefined()
  expect((await request.get(`/api/gates/${run}`)).status()).toBe(200)

  await remove.click()
  await dialog.getByRole('button', { name: 'Remove topic', exact: true }).click()
  await expect(page).toHaveURL((url) => url.pathname === '/e2e_records/topic')
  expect(await getFields(request, topic)).toBeUndefined()
  await expect.poll(() => getRunState(request, run)).toBe('cancelled')
})

test('an edit after an approval clears it only for an approved value', async ({ page, request, startRun }) => {
  const username = await getUsername(request)
  const post = await addRow(request, 'post', { body: 'The first body.', cover: await upload(request, 'cover.png', RED_PICTURE) })
  await startRun(post, 'review_post')
  const save = page.getByRole('button', { name: 'Save changes', exact: true })

  await page.goto(`/e2e_records/post/${post.id}`)
  await page.getByRole('button', { name: APPROVE, exact: true }).click()
  await expect.poll(() => getFields(request, post)).toMatchObject({ approval: { by: username }, credit: `Approved by ${username}` })

  await page.goto(`/e2e_records/post/${post.id}?edit=1`)
  await page.getByLabel('Remark', { exact: true }).fill('A remark.')
  await save.click()
  await expect.poll(() => getFields(request, post)).toMatchObject({ remark: 'A remark.', approval: { by: username } })

  await page.goto(`/e2e_records/post/${post.id}?edit=1`)
  await page.getByLabel('Body', { exact: true }).fill('The second body.')
  await save.click()
  await expect.poll(() => getFields(request, post)).toMatchObject({ body: 'The second body.', approval: null })
})

test('an edit during a review leaves the post unapproved', async ({ page, request, startRun }) => {
  const post = await addRow(request, 'post', { body: 'The first body.', cover: await upload(request, 'cover.png', RED_PICTURE) })
  const run = await startRun(post, 'review_post')
  const approve = page.getByRole('button', { name: APPROVE, exact: true })

  await page.goto(`/e2e_records/post/${post.id}`)
  await expect(approve).toBeVisible()
  await editRow(request, post, { body: 'The second body.' })
  await approve.click()
  await expect.poll(() => getRunState(request, run)).toBe('finished')
  expect(await getFields(request, post)).toMatchObject({ approval: null, credit: null })
})

test('another file with the same name clears the approval', async ({ page, request, startRun }) => {
  const cover = await upload(request, 'cover.png', RED_PICTURE)
  const post = await addRow(request, 'post', { body: 'The first body.', cover })
  await startRun(post, 'review_post')

  await page.goto(`/e2e_records/post/${post.id}`)
  await page.getByRole('button', { name: APPROVE, exact: true }).click()
  await expect.poll(async () => (await getFields(request, post)).approval).not.toBeNull()

  await page.goto(`/e2e_records/post/${post.id}?edit=1`)
  await page.getByLabel('Cover', { exact: true }).setInputFiles({ name: 'cover.png', mimeType: 'image/png', buffer: BLUE_PICTURE })
  await page.getByRole('button', { name: 'Save changes', exact: true }).click()
  await expect.poll(async () => (await getFields(request, post)).cover.id).not.toBe(cover)
  expect(await getFields(request, post)).toMatchObject({ cover: { name: 'cover.png', size: RED_PICTURE.length }, approval: null })
})

test('one of two files goes on Save and not before, and the other stays', async ({ page, request }) => {
  const post = await addRow(request, 'post', {
    cover: await upload(request, 'cover.png', RED_PICTURE),
    extra: await upload(request, 'extra.txt', Buffer.from('The extra file.')),
  })
  const remove = page.getByRole('button', { name: 'Remove cover.png', exact: true })

  await page.goto(`/e2e_records/post/${post.id}?edit=1`)
  await remove.click()
  await expect(remove).toHaveCount(0)
  expect(await getFields(request, post)).toMatchObject({ cover: { name: 'cover.png' } })

  await page.getByRole('button', { name: 'Save changes', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: `${post.key} saved.` })).toBeVisible()
  await expect(getFileLink(page, 'extra.txt')).toBeVisible()
  expect(await getFields(request, post)).toMatchObject({ cover: null, extra: { name: 'extra.txt' } })
})
