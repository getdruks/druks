import { expect, test as base, type APIRequestContext, type BrowserContext, type Page } from '@playwright/test'

import type { Account, Team } from '../src/api/types'

interface Person extends Account {
  /** Opens the path in a new browser context, which holds nothing of an earlier visit. */
  open: (path: string) => Promise<Page>
}

// The sign-in setup made the first request of the stack, so its account is the admin. The page
// and request fixtures act as that account.
const test = base.extend<{ enroll: (name: string) => Promise<Person> }>({
  // Druks creates a member at the first request with a new identity. Each test enrolls its own
  // people, so tests share no account.
  enroll: async ({ browser, request }, provide) => {
    const contexts: BrowserContext[] = []
    await provide(async (name) => {
      const headers = { 'X-Forwarded-Email': `${name}-${crypto.randomUUID().slice(0, 8)}@druks.test` }
      const response = await request.get('/api/auth/me', { headers })
      expect(response.status(), await response.text()).toBe(200)
      const { account } = await response.json()
      return {
        ...account,
        open: async (path: string) => {
          const context = await browser.newContext({ extraHTTPHeaders: headers })
          contexts.push(context)
          const page = await context.newPage()
          await page.goto(path)
          return page
        },
      }
    })
    await Promise.all(contexts.map((context) => context.close()))
  },
})

// The test before can leave a team or a second admin, and both change who can open an app.
test.beforeEach(async ({ request }) => {
  const accounts: Account[] = await (await request.get('/api/auth/accounts')).json()
  for (const { id } of accounts.filter((account) => account.role === 'admin' && !account.isDefault)) {
    await request.patch(`/api/auth/accounts/${id}`, { data: { role: 'member' } })
  }
  const teams: Team[] = await (await request.get('/api/teams')).json()
  for (const { id } of teams) await request.delete(`/api/teams/${id}`)
})

async function createTeam(request: APIRequestContext, members: Account[]) {
  const response = await request.post('/api/teams', {
    data: { name: 'Builders', memberIds: members.map((member) => member.id), apps: ['software_factory'] },
  })
  expect(response.status(), await response.text()).toBe(201)
}

const APP_PAGE = '/software_factory/history'

function getDockLink(page: Page, name: string) {
  return page.getByRole('navigation', { name: 'Dock' }).getByRole('link', { name })
}

// A direct link to a settings page takes a person who has no model yet to Set up Druks.
async function openSettings(person: Person, name: string) {
  const page = await person.open(APP_PAGE)
  await getDockLink(page, 'Settings').click()
  await page.getByRole('link', { name }).click()
  return page
}

async function expectAppOpen(page: Page) {
  await expect(page.getByLabel('Filter history')).toBeVisible()
  await expect(getDockLink(page, 'Software Factory')).toBeVisible()
}

async function expectAppRefused(page: Page) {
  await expect(page.getByText("No page matches this address, or you can't use its app.")).toBeVisible()
  await expect(getDockLink(page, 'Software Factory')).toBeHidden()
  const response = await page.request.get('/api/apps/software_factory/work-items/history')
  expect(response.status()).toBe(403)
}

test('a saved theme changes one account only', async ({ enroll }) => {
  const [member, coworker] = [await enroll('member'), await enroll('coworker')]

  const preferences = await openSettings(member, 'Preferences')
  await preferences.getByLabel('Theme').selectOption('Dark')
  await preferences.getByRole('button', { name: 'Save changes' }).click()
  await expect(preferences.getByText('Saved', { exact: true })).toBeVisible()

  const memberPage = await member.open(APP_PAGE)
  await expect(memberPage.locator('html')).toHaveAttribute('data-theme', 'dark')
  const coworkerPreferences = await openSettings(coworker, 'Preferences')
  await expect(coworkerPreferences.getByLabel('Theme')).toHaveValue('system')
})

test('a member gets the team settings with the admin role, and loses them without it', async ({ page, enroll }) => {
  const member = await enroll('member')
  await page.goto('/settings/people')
  const role = page.getByLabel(`Role for ${member.username}`)

  await role.selectOption('Admin')
  await expect(role).toHaveValue('admin')
  const adminSettings = await openSettings(member, 'Teams')
  await expect(adminSettings.getByRole('button', { name: 'Add team' })).toBeVisible()

  await role.selectOption('Member')
  await expect(role).toHaveValue('member')
  const memberSettings = await openSettings(member, 'People')
  await expect(memberSettings.getByRole('link', { name: 'Teams' })).toBeHidden()
})

test('the last admin cannot become a member', async ({ page }) => {
  await page.goto('/settings/people')
  const role = page.getByLabel('Role for e2e@druks.test')

  await role.selectOption('Member')
  await expect(page.getByRole('alert')).toContainText('This account is the last admin.')

  await page.reload()
  await expect(role).toHaveValue('admin')
})

test('a new team opens its app to its people only', async ({ page, enroll }) => {
  const [member, coworker] = [await enroll('member'), await enroll('coworker')]

  await page.goto('/settings/teams')
  await page.getByRole('button', { name: 'Add team' }).click()
  const form = page.getByRole('region', { name: 'Add team' })
  await form.getByLabel('Team name').fill('Builders')
  await form.getByRole('button', { name: member.username }).click()
  await form.getByRole('button', { name: 'Software Factory' }).click()
  await form.getByRole('button', { name: 'Create team' }).click()
  const cells = page.getByRole('row', { name: 'Builders' }).getByRole('cell')
  await expect(cells.nth(0)).toHaveText(member.username)
  await expect(cells.nth(1)).toHaveText('Software Factory')

  await expectAppOpen(await member.open(APP_PAGE))
  await expectAppRefused(await coworker.open(APP_PAGE))
})

test('a person who leaves a team loses its app', async ({ page, request, enroll }) => {
  const [member, coworker] = [await enroll('member'), await enroll('coworker')]
  await createTeam(request, [member, coworker])
  const memberPage = await member.open(APP_PAGE)
  await expectAppOpen(memberPage)

  await page.goto('/settings/teams')
  await page.getByRole('button', { name: 'Edit' }).click()
  const form = page.getByRole('region', { name: 'Edit team' })
  await form.getByRole('button', { name: member.username }).click()
  await form.getByRole('button', { name: 'Save team' }).click()
  const cells = page.getByRole('row', { name: 'Builders' }).getByRole('cell')
  await expect(cells.nth(0)).toHaveText(coworker.username)

  await memberPage.reload()
  await expectAppRefused(memberPage)
  await expectAppOpen(await coworker.open(APP_PAGE))
})

test('an app opens to everyone after its last team is deleted', async ({ page, request, enroll }) => {
  const member = await enroll('member')
  await createTeam(request, [])
  const memberPage = await member.open(APP_PAGE)
  await expectAppRefused(memberPage)

  await page.goto('/settings/teams')
  const deleteTeam = page.getByRole('button', { name: 'Delete' })
  page.once('dialog', (dialog) => dialog.dismiss())
  await deleteTeam.click()
  await memberPage.reload()
  await expectAppRefused(memberPage)

  page.once('dialog', (dialog) => dialog.accept())
  await deleteTeam.click()
  await expect(page.getByText('There are no teams yet.')).toBeVisible()
  await memberPage.reload()
  await expectAppOpen(memberPage)
})
