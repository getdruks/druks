import { expect, test as base, type APIRequestContext, type Page, type Request } from '@playwright/test'

interface Person {
  username: string
  /** A page in a browser context of its own. The page and its request act as the person. */
  page: Page
}

// The identity of playwright.config.ts, the admin of the stack.
const ADMIN = 'e2e@druks.test'
const API = '/api/apps/software_factory'

const test = base.extend<{ enroll: () => Promise<Person> }>({
  // Druks creates the account of a new identity at its first request.
  enroll: async ({ browser }, provide) => {
    const pages: Page[] = []
    await provide(async () => {
      const username = `qa-${crypto.randomUUID().slice(0, 8)}@druks.test`
      const page = await browser.newPage({ extraHTTPHeaders: { 'X-Forwarded-Email': username } })
      pages.push(page)
      return { username, page }
    })
    await Promise.all(pages.map((page) => page.close()))
  },
})

// The board, the page of a ticket and the API of the tickets are on only when Druks is the tracker.
test.beforeAll(async ({ request }) => {
  await setTracker(request, 'druks')
})

// Null removes the override, so the tracker goes back to its default.
test.afterAll(async ({ request }) => {
  await setTracker(request, null)
})

async function setTracker(request: APIRequestContext, tracker: string | null) {
  const response = await request.patch('/api/settings/apps', {
    data: { appSettings: { software_factory: { tracker } } },
  })
  expect(response.status(), await response.text()).toBe(200)
}

async function createProject(request: APIRequestContext, repoCount: number) {
  const name = Array.from({ length: 6 }, () => String.fromCharCode(97 + Math.floor(Math.random() * 26))).join('')
  const response = await request.post(`${API}/projects`, { data: { name } })
  expect(response.status(), await response.text()).toBe(201)
  const { id }: { id: number } = await response.json()
  const repos = Array.from({ length: repoCount }, (_, index) => `qa/${name}-${index + 1}`)
  for (const fullName of repos) {
    const added = await request.post(`${API}/projects/${id}/repos`, { data: { fullName } })
    expect(added.status(), await added.text()).toBe(201)
  }
  return { id, name, repos }
}

async function createTicket(
  request: APIRequestContext,
  ticket: {
    title: string
    repo: string
    description?: string
    status?: string
    priority?: string
    assignee_id?: string
  },
) {
  const response = await request.post(`${API}/tickets`, { data: ticket })
  expect(response.status(), await response.text()).toBe(201)
  const { identifier }: { identifier: string } = await response.json()
  return identifier
}

async function getTicket(request: APIRequestContext, identifier: string) {
  const response = await request.get(`${API}/tickets/${identifier}`)
  expect(response.status(), await response.text()).toBe(200)
  return response.json()
}

async function getAccountId(request: APIRequestContext): Promise<string> {
  const response = await request.get('/api/auth/me')
  expect(response.status(), await response.text()).toBe(200)
  return (await response.json()).account.id
}

// A column of the board has no role. It is the .dui-column that holds the heading with its name.
function getColumn(page: Page, name: string) {
  return page.locator('.dui-column', { has: page.getByRole('heading', { name, exact: true }) })
}

// The board shows these tickets and no other. A card is a link in a column.
async function expectCards(page: Page, identifiers: string[]) {
  await expect(page.locator('.dui-column').getByRole('link')).toHaveCount(identifiers.length)
  for (const identifier of identifiers) {
    await expect(page.getByRole('link', { name: identifier })).toBeVisible()
  }
}

test('the board filters combine, and its address keeps them', async ({ page, context, request, enroll }) => {
  const [project, otherProject] = [await createProject(request, 2), await createProject(request, 1)]
  const [repo, otherRepo] = project.repos
  const creator = await enroll()
  const wanted = { repo, status: 'in_progress', priority: 'high' }
  const matching = await createTicket(creator.page.request, { ...wanted, title: 'Matches each filter' })
  const lowPriority = await createTicket(creator.page.request, { ...wanted, title: 'Low', priority: 'low' })
  const done = await createTicket(creator.page.request, { ...wanted, title: 'Finished', status: 'done' })
  const byAdmin = await createTicket(request, { ...wanted, title: 'Made by the admin' })
  const assigned = await createTicket(creator.page.request, {
    ...wanted,
    title: 'Assigned',
    assignee_id: await getAccountId(request),
  })
  const inOtherRepo = await createTicket(creator.page.request, { ...wanted, title: 'Other repo', repo: otherRepo })
  await createTicket(creator.page.request, { ...wanted, title: 'Other project', repo: otherProject.repos[0] })

  await page.goto('/software_factory/board')
  await page.getByRole('combobox', { name: 'Project' }).selectOption({ label: project.name })
  await expect(page.getByRole('combobox', { name: 'Repo' }).getByRole('option')).toHaveText(['Any', ...project.repos])
  const shown = [matching, lowPriority, done, byAdmin, assigned, inOtherRepo]
  await expectCards(page, shown)
  // Each choice leaves out one more ticket.
  const choices: [string, string, string][] = [
    ['Repo', repo, inOtherRepo],
    ['Assignee', 'Unassigned', assigned],
    ['Creator', creator.username, byAdmin],
    ['Status', 'In Progress', done],
    ['Priority', 'High', lowPriority],
  ]
  for (const [filter, label, leftOut] of choices) {
    await page.getByRole('combobox', { name: filter }).selectOption({ label })
    shown.splice(shown.indexOf(leftOut), 1)
    await expectCards(page, shown)
  }

  const secondTab = await context.newPage()
  await secondTab.goto(page.url())
  for (const filter of ['Project', ...choices.map(([name]) => name)]) {
    const value = await page.getByRole('combobox', { name: filter }).inputValue()
    await expect(secondTab.getByRole('combobox', { name: filter })).toHaveValue(value)
  }
  await expectCards(secondTab, [matching])
})

test('a new ticket from the board goes to Backlog', async ({ page, request }) => {
  const project = await createProject(request, 1)
  const [repo] = project.repos
  const title = 'Made in the dialog'
  const description = 'Written in the dialog'

  await page.goto(`/software_factory/board?project=${project.id}`)
  await page.getByRole('button', { name: 'New ticket' }).click()
  const dialog = page.getByRole('dialog', { name: 'New ticket' })
  await dialog.getByRole('textbox', { name: 'Title' }).fill(title)
  await dialog.getByRole('combobox', { name: 'Repo' }).selectOption(repo)
  await dialog.getByRole('textbox', { name: 'Description' }).pressSequentially(description)
  await dialog.getByRole('button', { name: 'New ticket', exact: true }).click()
  await expect(page.getByText('New ticket done.')).toBeVisible()

  await page.reload()
  await expect(page.locator('.dui-column').getByRole('link')).toHaveCount(1)
  await getColumn(page, 'Backlog').getByRole('link', { name: title }).click()
  await expect(page.getByRole('textbox', { name: 'Title' })).toHaveValue(title)
  const identifier = new URL(page.url()).pathname.split('/').at(-1)!
  await expect(page.getByRole('heading', { level: 1, name: identifier, exact: true })).toBeVisible()
  await expect(page.getByRole('textbox', { name: 'Description' })).toHaveText(description)
  await expect(page.getByRole('combobox', { name: 'Repo' })).toHaveValue(repo)
  await expect(page.locator('.dui-fact', { hasText: 'Created by' })).toContainText(ADMIN)
  await expect(page.getByRole('link', { name: 'Open build' })).toHaveCount(0)
})

test('a card dragged to Blocked moves there and starts no build', async ({ page, request }) => {
  const project = await createProject(request, 1)
  const identifier = await createTicket(request, { title: 'Dragged', repo: project.repos[0] })

  await page.goto(`/software_factory/board?project=${project.id}`)
  const [backlog, blocked] = [getColumn(page, 'Backlog'), getColumn(page, 'Blocked')]
  const writes: Request[] = []
  const recordWrite = (sent: Request) => {
    if (sent.method() !== 'GET' && new URL(sent.url()).pathname.startsWith('/api/')) writes.push(sent)
  }
  page.on('request', recordWrite)
  await backlog.getByRole('link', { name: identifier }).dragTo(blocked.locator('[data-cards-zone]'))
  await expect(blocked.getByRole('link', { name: identifier })).toBeVisible()
  page.off('request', recordWrite)
  expect(writes.map((write) => [write.method(), new URL(write.url()).pathname, write.postDataJSON()])).toEqual([
    ['POST', `${API}/tickets/${identifier}/status`, { status: 'blocked' }],
  ])

  await page.reload()
  await expect(blocked.getByRole('link', { name: identifier })).toHaveCount(1)
  await expect(backlog.getByRole('link', { name: identifier })).toHaveCount(0)
  await blocked.getByRole('link', { name: identifier }).click()
  await expect(page.getByRole('heading', { level: 1, name: identifier, exact: true })).toBeVisible()
  await expect(page.getByRole('link', { name: 'Open build' })).toHaveCount(0)
})

test('the edits of a ticket stay', async ({ page, request, enroll }) => {
  const project = await createProject(request, 2)
  const [repo, otherRepo] = project.repos
  const identifier = await createTicket(request, { title: 'Before', description: 'Written before', repo })
  const adminId = await getAccountId(request)
  const title = 'After'
  const description = 'Written after'

  await page.goto(`/software_factory/tickets/${identifier}`)
  const titleField = page.getByRole('textbox', { name: 'Title' })
  await titleField.fill(title)
  await titleField.blur()
  await expect.poll(() => getTicket(request, identifier)).toMatchObject({ title })
  const descriptionField = page.getByRole('textbox', { name: 'Description' })
  await descriptionField.click()
  await descriptionField.press('ControlOrMeta+A')
  await descriptionField.pressSequentially(description)
  await descriptionField.blur()
  await expect.poll(() => getTicket(request, identifier)).toMatchObject({ description })
  await page.getByRole('combobox', { name: 'Priority' }).selectOption({ label: 'High' })
  await expect.poll(() => getTicket(request, identifier)).toMatchObject({ priority: 'high' })
  await page.getByRole('combobox', { name: 'Assignee' }).selectOption({ label: ADMIN })
  await expect.poll(() => getTicket(request, identifier)).toMatchObject({ assigneeId: adminId })
  await page.getByRole('combobox', { name: 'Repo' }).selectOption(otherRepo)
  await expect.poll(() => getTicket(request, identifier)).toMatchObject({ repo: otherRepo })

  const reader = await enroll()
  await reader.page.goto(`/software_factory/tickets/${identifier}`)
  await expect(reader.page.getByRole('heading', { level: 1, name: identifier, exact: true })).toBeVisible()
  await expect(reader.page.getByRole('textbox', { name: 'Title' })).toHaveValue(title)
  await expect(reader.page.getByRole('textbox', { name: 'Description' })).toHaveText(description)
  await expect(reader.page.getByRole('combobox', { name: 'Priority' })).toHaveValue('high')
  await expect(reader.page.getByRole('combobox', { name: 'Assignee' })).toHaveValue(adminId)
  await expect(reader.page.getByRole('combobox', { name: 'Repo' })).toHaveValue(otherRepo)
  await expect(reader.page.locator('.dui-fact', { hasText: 'Created by' })).toContainText(ADMIN)
})

test('another person sees a comment once, with its bold word and its author', async ({ page, request, enroll }) => {
  const project = await createProject(request, 1)
  const identifier = await createTicket(request, { title: 'Discussed', repo: project.repos[0] })
  const topic = crypto.randomUUID().slice(0, 8)
  const body = `Check **this** for ${topic}`

  await page.goto(`/software_factory/tickets/${identifier}`)
  await page.getByRole('textbox', { name: 'Comment' }).pressSequentially(body)
  await page.getByRole('button', { name: 'Comment', exact: true }).click()
  await expect.poll(() => getTicket(request, identifier)).toMatchObject({ comments: [{ author: ADMIN, body }] })

  const reader = await enroll()
  await reader.page.goto(`/software_factory/tickets/${identifier}`)
  // A comment is a card with no role. Its title is the username of its author.
  const comment = reader.page.locator('.dui-card', { hasText: topic })
  await expect(comment).toHaveCount(1)
  await expect(comment.locator('strong')).toHaveText('this')
  await expect(comment.locator('.dui-card-title')).toHaveText(ADMIN)
})

test('a ticket takes other tickets as blockers, and gives them up', async ({ page, request }) => {
  const project = await createProject(request, 1)
  const [repo] = project.repos
  const identifier = await createTicket(request, { title: 'Waits', repo })
  const blockers = [
    await createTicket(request, { title: 'Comes first', repo }),
    await createTicket(request, { title: 'Comes second', repo }),
  ]

  await page.goto(`/software_factory/tickets/${identifier}`)
  // The list holds each ticket of the install, so the test searches before it ticks.
  const search = page.getByRole('searchbox', { name: 'Search Blocked by' })
  const choices = page.getByRole('group', { name: 'Blocked by' })
  await search.fill(identifier)
  await expect(choices.getByText('No match.')).toBeVisible()
  await expect(choices.getByRole('checkbox')).toHaveCount(0)

  for (const [index, blocker] of blockers.entries()) {
    await search.fill(blocker)
    await choices.getByRole('checkbox', { name: blocker }).check()
    await expect.poll(() => getTicket(request, identifier)).toMatchObject({ blockedBy: blockers.slice(0, index + 1) })
    await page.reload()
  }
  for (const blocker of blockers) {
    await expect(choices.getByRole('checkbox', { name: blocker })).toBeChecked()
  }

  for (const [index, blocker] of blockers.entries()) {
    await search.fill(blocker)
    await choices.getByRole('checkbox', { name: blocker }).uncheck()
    await expect.poll(() => getTicket(request, identifier)).toMatchObject({ blockedBy: blockers.slice(index + 1) })
    await page.reload()
  }
  for (const blocker of blockers) {
    await expect(choices.getByRole('checkbox', { name: blocker })).not.toBeChecked()
  }
})

test('a title has 1 to 200 characters', async ({ page, request }) => {
  const project = await createProject(request, 1)
  const [repo] = project.repos
  const title = 'Within the limits'
  const identifier = await createTicket(request, { title, repo })
  const longest = 'x'.repeat(200)
  const refusals: [string, string][] = [
    ['   ', 'at least 1 character'],
    [`${longest}x`, 'at most 200 characters'],
  ]

  await page.goto(`/software_factory/tickets/${identifier}`)
  const titleField = page.getByRole('textbox', { name: 'Title' })
  for (const [refused, reason] of refusals) {
    await titleField.fill(refused)
    await titleField.blur()
    await expect(page.getByText(reason)).toBeVisible()
    expect((await getTicket(request, identifier)).title).toBe(title)
  }
  await titleField.fill(longest)
  await titleField.blur()
  await expect.poll(() => getTicket(request, identifier)).toMatchObject({ title: longest })

  await page.goto(`/software_factory/board?project=${project.id}`)
  await page.getByRole('button', { name: 'New ticket' }).click()
  const dialog = page.getByRole('dialog', { name: 'New ticket' })
  const dialogTitle = dialog.getByRole('textbox', { name: 'Title' })
  const create = dialog.getByRole('button', { name: 'New ticket', exact: true })
  await dialog.getByRole('combobox', { name: 'Repo' }).selectOption(repo)
  for (const [refused, reason] of refusals) {
    await dialogTitle.fill(refused)
    await create.click()
    await expect(dialog.getByText(reason)).toBeVisible()
  }
  await dialogTitle.fill(longest)
  await create.click()
  await expect(page.getByText('New ticket done.')).toBeVisible()

  await page.reload()
  await expect(page.locator('.dui-column .dui-card-title')).toHaveText([longest, longest])
})

test('comments show oldest first, each with its author', async ({ page, request, enroll }) => {
  const project = await createProject(request, 1)
  const identifier = await createTicket(request, { title: 'Discussed twice', repo: project.repos[0] })
  const coworker = await enroll()
  const topic = crypto.randomUUID().slice(0, 8)
  const comments: [APIRequestContext, string][] = [
    [request, `First on ${topic}`],
    [coworker.page.request, `Second on ${topic}`],
  ]
  for (const [author, body] of comments) {
    const response = await author.post(`${API}/tickets/${identifier}/comments`, { data: { body } })
    expect(response.status(), await response.text()).toBe(201)
  }

  await page.goto(`/software_factory/tickets/${identifier}`)
  // A comment is a card with no role. Its title is the username of its author.
  const thread = page.locator('.dui-card', { hasText: topic })
  await expect(thread.locator('.dui-card-title')).toHaveText([ADMIN, coworker.username])
  await expect(thread.locator('.dui-markdown')).toHaveText(comments.map(([, body]) => body))

  await page.getByRole('textbox', { name: 'Comment' }).pressSequentially('   ')
  await page.getByRole('button', { name: 'Comment', exact: true }).click()
  await expect(page.getByText('at least 1 character')).toBeVisible()
  expect((await getTicket(request, identifier)).comments).toHaveLength(2)
})

test('a removed repository takes its tickets with it', async ({ page, request, enroll }) => {
  const [project, otherProject] = [await createProject(request, 1), await createProject(request, 1)]
  const [repo] = project.repos
  const identifier = await createTicket(request, { title: 'Goes with its repository', repo })
  const otherTitle = 'Stays in its project'
  const otherIdentifier = await createTicket(request, { title: otherTitle, repo: otherProject.repos[0] })

  await page.goto('/software_factory/projects')
  const repoButton = page.getByRole('region', { name: project.name, exact: true }).getByRole('button', { name: repo })
  await repoButton.click()
  page.once('dialog', (dialog) => dialog.accept())
  await page.getByRole('region', { name: repo, exact: true }).getByRole('button', { name: 'Remove' }).click()
  await expect(repoButton).toBeHidden()

  const coworker = await enroll()
  await coworker.page.goto(`/software_factory/tickets/${identifier}`)
  await expect(coworker.page.getByText('No such ticket')).toBeVisible()

  await page.goto('/software_factory/board')
  const repoFilter = page.getByRole('combobox', { name: 'Repo' })
  await expect(repoFilter).toBeVisible()
  await expect(repoFilter.getByRole('option', { name: repo, exact: true })).toHaveCount(0)

  await coworker.page.goto(`/software_factory/tickets/${otherIdentifier}`)
  await expect(coworker.page.getByRole('textbox', { name: 'Title' })).toHaveValue(otherTitle)
})
