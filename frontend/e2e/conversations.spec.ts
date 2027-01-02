import type { APIRequestContext, Page, WebSocketRoute } from '@playwright/test'

import type { Agent, Identity } from '../src/api/types'
import type { ConversationSummary } from '../src/chat/state'
import { TOKEN } from './anthropic'
import {
  expect, expectChatFacts, Gate, getConversation, markTurns, send, startConversation, test, TITLE,
} from './fixtures'

function unique(prefix: string) {
  return `${prefix}-${crypto.randomUUID().slice(0, 8)}`
}

function makeIdentityHeader(name: string) {
  return { 'X-Forwarded-Email': `${unique(name)}@druks.test` }
}

async function createAgent(request: APIRequestContext, name: string, isPrivate: boolean): Promise<string> {
  const response = await request.post('/api/agents', {
    data: {
      name, description: '', instructions: 'Say OK.', skills: [], services: [], harness: 'claude', model: 'anthropic/claude-sonnet-4-6', isPrivate,
    },
  })
  expect(response.status(), await response.text()).toBe(201)
  return (await response.json()).id
}

async function createChat(request: APIRequestContext, body: string, agentId?: string): Promise<string> {
  const response = await request.post('/api/apps/chat/conversations', { data: { body, agentId } })
  expect(response.status(), await response.text()).toBe(201)
  return (await response.json()).id
}

async function deleteAgent(page: Page, name: string) {
  await page.goto('/agents')
  await page.getByRole('button', { name: `More for ${name}`, exact: true }).click()
  await page.getByRole('button', { name: 'Delete', exact: true }).click()
  await page.getByRole('alertdialog').getByRole('button', { name: 'Delete agent' }).click()
  await expect(page.getByRole('link', { name, exact: true })).toBeHidden()
}

test('a private agent shows to its owner only', async ({ page, request, browser }) => {
  const member = await browser.newPage({ extraHTTPHeaders: makeIdentityHeader('member') })
  const [privateName, sharedName] = [unique('Private'), unique('Shared')]
  const privateId = await createAgent(member.request, privateName, true)
  const sharedId = await createAgent(member.request, sharedName, false)

  await member.goto('/agents')
  await member.getByRole('button', { name: 'Yours' }).click()
  const yours = member.getByRole('table', { name: 'Agents' })
  await expect(yours.getByRole('row', { name: privateName })).toContainText('Only you')
  await expect(yours.getByRole('row', { name: sharedName }).getByRole('cell', { name: 'You', exact: true })).toBeVisible()
  await member.close()

  await page.goto('/agents')
  await page.getByRole('button', { name: 'From coworkers' }).click()
  await expect(page.getByRole('table', { name: 'Agents' }).getByRole('link', { name: sharedName, exact: true })).toBeVisible()
  await page.getByRole('searchbox', { name: 'Search agents' }).fill(privateName)
  await expect(page.getByRole('status').filter({ hasText: 'No agents match your search.' })).toBeVisible()
  const agents: Agent[] = await (await request.get('/api/agents')).json()
  expect(agents.map((agent) => agent.id)).toContain(sharedId)
  expect(agents.map((agent) => agent.id)).not.toContain(privateId)
})

test('a deleted agent leaves the list, and its page says so after a reload', async ({ page, request, context }) => {
  const [deletedName, keptName] = [unique('Deleted'), unique('Kept')]
  const deletedId = await createAgent(request, deletedName, true)
  await createAgent(request, keptName, true)
  const tab = await context.newPage()
  await tab.goto(`/agents/${deletedId}`)
  await expect(tab.getByRole('heading', { name: deletedName, exact: true })).toBeVisible()

  await deleteAgent(page, deletedName)
  await tab.reload()
  await expect(tab.getByRole('alert').filter({ hasText: `No agent with id ${deletedId}` })).toBeVisible()

  await page.getByRole('link', { name: keptName, exact: true }).click()
  await expect(page.getByRole('heading', { name: keptName, exact: true })).toBeVisible()
})

test('an agent given to a member for the member only leaves the admin', async ({ page, request, browser }) => {
  const member = await browser.newPage({ extraHTTPHeaders: makeIdentityHeader('member') })
  const { account: owner }: Identity = await (await member.request.get('/api/auth/me')).json()
  const [givenName, keptName] = [unique('Given'), unique('Kept')]
  const givenId = await createAgent(request, givenName, false)
  await createAgent(request, keptName, false)

  await page.goto(`/agents/${givenId}/edit`)
  await page.getByRole('combobox', { name: 'Owner', exact: true }).selectOption(owner.id)
  await page.getByRole('radio', { name: 'Only the owner' }).check()
  await page.getByRole('button', { name: 'Save changes' }).click()
  await expect(page).toHaveURL('/agents')
  expect((await request.get(`/api/agents/${givenId}`)).status()).toBe(404)
  await page.getByRole('button', { name: 'Yours' }).click()
  await expect(page.getByRole('table', { name: 'Agents' }).getByRole('link', { name: keptName, exact: true })).toBeVisible()

  await member.goto(`/agents/${givenId}/edit`)
  await expect(member.getByRole('heading', { name: `Edit ${givenName}`, exact: true })).toBeVisible()
  await member.close()
})

test('a tab that changes person shows the agents of the new person', async ({ browser }) => {
  const [firstHeader, secondHeader] = [makeIdentityHeader('first'), makeIdentityHeader('second')]
  const tab = await browser.newPage({ extraHTTPHeaders: firstHeader })
  const secondContext = await browser.newContext({ extraHTTPHeaders: secondHeader })
  const [firstName, secondName] = [unique('First'), unique('Second')]
  await createAgent(tab.request, firstName, true)
  await createAgent(secondContext.request, secondName, true)
  await secondContext.close()

  await tab.goto('/agents')
  const agents = tab.getByRole('table', { name: 'Agents' })
  await expect(agents.getByRole('link', { name: firstName, exact: true })).toBeVisible()
  await tab.context().setExtraHTTPHeaders(secondHeader)
  await expect(tab.getByRole('link', { name: firstName, exact: true })).toBeHidden()
  await expect(agents.getByRole('link', { name: secondName, exact: true })).toBeVisible()

  await tab.reload()
  await expect(agents.getByRole('link', { name: secondName, exact: true })).toBeVisible()
  await expect(tab.getByRole('link', { name: firstName, exact: true })).toBeHidden()
  await tab.close()
})

test('a pin shows in each context of its person, and so does its removal', async ({ page, request, browser }) => {
  const id = await createChat(request, unique('Pin me'))
  const listed = (tab: Page) => tab.getByRole('complementary', { name: 'Conversations' }).locator(`a[href="/chat/${id}"]`)
  const pinned = (tab: Page) => tab.getByRole('region', { name: 'Pinned', exact: true }).locator(`a[href="/chat/${id}"]`)
  const pin = (tab: Page) => tab.getByRole('region', { name: 'Conversation', exact: true }).getByRole('button', { name: `Pin ${TITLE}` })

  await page.goto(`/chat/${id}`)
  await expect(pin(page)).toHaveAttribute('aria-pressed', 'false')
  await pin(page).click()
  await expect(pin(page)).toHaveAttribute('aria-pressed', 'true')
  await expect(pinned(page)).toHaveCount(1)
  await expect(listed(page)).toHaveCount(1)

  const otherPage = await browser.newPage()
  await otherPage.goto(`/chat/${id}`)
  await expect(pinned(otherPage)).toHaveCount(1)
  await expect(pin(otherPage)).toHaveAttribute('aria-pressed', 'true')
  await pin(otherPage).click()
  await expect(pin(otherPage)).toHaveAttribute('aria-pressed', 'false')
  await otherPage.close()

  await page.reload()
  await expect(listed(page)).toHaveCount(1)
  await expect(pinned(page)).toHaveCount(0)
})

test('a chat of another person is not found', async ({ page, request, browser }) => {
  const phrase = unique('Secret')
  const id = await createChat(request, phrase)
  const member = await browser.newPage({ extraHTTPHeaders: makeIdentityHeader('member') })

  await member.goto(`/chat/${id}`)
  await expect(member.getByRole('region', { name: 'Conversation', exact: true }).getByRole('alert')).toHaveText('Conversation not found.')
  await expect(member.getByRole('main')).not.toContainText(phrase)
  expect((await member.request.get(`/api/apps/chat/conversations/${id}`)).status()).toBe(404)
  await member.close()

  await page.goto(`/chat/${id}`)
  await expect(page.getByRole('log', { name: 'Messages' })).toContainText(phrase)
})

test('an agent chosen before the first message answers the new chat', async ({ page, request }) => {
  const name = unique('Chosen')
  const agentId = await createAgent(request, name, true)
  const listChats = async () => {
    const chats: ConversationSummary[] = await (await request.get('/api/apps/chat/conversations')).json()
    return chats.filter((chat) => chat.agentId === agentId).map((chat) => chat.id)
  }

  await page.goto('/chat/new')
  const picker = page.getByRole('combobox', { name: 'Talk to' })
  await picker.selectOption(agentId)
  await expect(page).toHaveURL(`/chat/new?agent=${agentId}`)
  await expect(picker).toHaveValue(agentId)
  expect(await listChats(), 'a chosen agent starts no chat').toEqual([])

  const greeting = unique('Hello')
  const message = page.getByRole('textbox', { name: 'Message', exact: true })
  await message.fill(greeting)
  await message.press('Enter')
  await expect(page).toHaveURL(/\/chat\/[0-9a-f-]{36}$/)
  const id = new URL(page.url()).pathname.split('/').at(-1)!
  expect(await listChats()).toEqual([id])
  await expect.poll(async () => (await getConversation(request, id)).messages.map(({ role, body }) => ({ role, body })), { timeout: 120_000 }).toEqual([
    { role: 'user', body: greeting },
    { role: 'assistant', body: 'OK' },
  ])

  await page.reload()
  const turn = page.getByRole('log', { name: 'Messages' }).getByRole('article', { name: 'Message and reply' })
  await expect(turn).toHaveCount(1)
  await expect(turn).toContainText(greeting)
  await expect(turn).toContainText(name)
  await expect(turn).toContainText('OK')
})

test('a message sent during a reply waits, and each message gets its own reply', async ({ page, request, anthropic, violations }) => {
  const [first, second] = markTurns(2)
  const gate = new Gate()
  anthropic.script(first.user, [`${first.reply} Thinking`, gate, ' done.'])
  anthropic.script(second.user, [`${second.reply} Next one.`])
  const log = page.getByRole('log', { name: 'Messages' })

  const id = await startConversation(page, `${first.user} Think it over.`)
  await expect(log).toContainText(`${first.reply} Thinking`)
  await expect(page.getByRole('button', { name: 'Stop', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Send', exact: true })).toBeVisible()
  await send(page, `${second.user} Then this.`)
  await expect(log.getByRole('article', { name: 'Message and reply' }).filter({ hasText: second.user })).toContainText('Queued')

  gate.open()
  await expect(log).toContainText(`${second.reply} Next one.`)
  await page.reload()
  await expectChatFacts({ page, request, violations }, { id, model: anthropic, credential: `Bearer ${TOKEN}` })
})

test('a lost connection comes back, and the reply shows each part once', async ({ page, request, anthropic, violations }) => {
  const sockets: WebSocketRoute[] = []
  await page.routeWebSocket('**/api/apps/chat/conversations/*/ws', (socket) => {
    socket.connectToServer()
    sockets.push(socket)
  })
  const [turn] = markTurns(1)
  const gate = new Gate()
  anthropic.script(turn.user, [`${turn.reply} The first part,`, gate, ' and the second part.'])
  const reply = `${turn.reply} The first part, and the second part.`
  const log = page.getByRole('log', { name: 'Messages' })
  const reconnecting = page.getByRole('region', { name: 'Conversation', exact: true }).getByRole('status').filter({ hasText: 'Reconnecting…' })
  const countSecondParts = async () => (await log.innerText()).split('the second part.').length - 1

  const id = await startConversation(page, `${turn.user} Answer in two parts.`)
  await expect(log).toContainText(`${turn.reply} The first part,`)
  const opened = sockets.length
  await sockets.at(-1)!.close()
  await expect(reconnecting).toBeVisible()
  await expect(reconnecting).toBeHidden()
  expect(sockets.length, 'the page has a new socket').toBeGreaterThan(opened)

  gate.open()
  await expect(log).toContainText(reply)
  expect(await countSecondParts()).toBe(1)
  await page.reload()
  await expect(log).toContainText(reply)
  expect(await countSecondParts()).toBe(1)
  expect([...violations], 'no marker showed twice or out of order').toEqual([])
  await expect.poll(async () => (await getConversation(request, id)).messages.map(({ role, body }) => ({ role, body }))).toEqual([
    { role: 'user', body: `${turn.user} Answer in two parts.` },
    { role: 'assistant', body: reply },
  ])
})

test('the open chat of a deleted agent says so, and leaves the list', async ({ page, request, context }) => {
  const name = unique('Gone')
  const agentId = await createAgent(request, name, true)
  const [agentPhrase, otherPhrase] = [unique('Hello agent'), unique('Hello Druks')]
  const id = await createChat(request, agentPhrase, agentId)
  const otherId = await createChat(request, otherPhrase)
  const list = page.getByRole('complementary', { name: 'Conversations' })
  const conversation = page.getByRole('region', { name: 'Conversation', exact: true })

  await page.goto(`/chat/${id}`)
  await expect(conversation.getByRole('log', { name: 'Messages' })).toContainText(agentPhrase)
  await expect(list.locator(`a[href="/chat/${id}"]`)).toHaveCount(1)
  await deleteAgent(await context.newPage(), name)
  await expect(conversation.getByRole('status').filter({ hasText: 'This agent was deleted. Start a new chat with another agent.' })).toBeVisible()
  await expect(list.locator(`a[href="/chat/${id}"]`)).toHaveCount(0)

  await conversation.getByRole('link', { name: 'Back to conversations' }).click()
  await expect(page).toHaveURL('/chat')
  await page.reload()
  await list.locator(`a[href="/chat/${otherId}"]`).click()
  await expect(page.getByRole('log', { name: 'Messages' })).toContainText(otherPhrase)
  await expect(list.locator(`a[href="/chat/${id}"]`)).toHaveCount(0)
})
