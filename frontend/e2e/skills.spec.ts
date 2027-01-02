import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

import { expect, test, type APIRequestContext, type Locator, type Page } from '@playwright/test'

import type { SkillCollection } from '../src/api/types'

// The suite runs again on the same install, so each folder and skill name has a random part.
const suffix = crypto.randomUUID().slice(0, 8)
const [team, crew] = [`team-${suffix}`, `crew-${suffix}`]
const [alpha, beta, gamma] = [`alpha-${suffix}`, `beta-${suffix}`, `gamma-${suffix}`]
const SIZE_LIMIT = 25 * 1024 * 1024

let temporaryFolder: string

test.beforeEach(() => {
  temporaryFolder = mkdtempSync(join(tmpdir(), 'skills-'))
})

// An agent that names no skill gets every skill of the install, so a failed test leaves none.
test.afterEach(async ({ request }) => {
  rmSync(temporaryFolder, { recursive: true })
  for (const { id } of await listFolders(request)) {
    const response = await request.delete(`/api/apps/skills/${id}`)
    expect(response.status(), await response.text()).toBe(204)
  }
})

function writeSkill(parent: string, name: string) {
  const folder = join(parent, name)
  mkdirSync(folder, { recursive: true })
  writeFileSync(join(folder, 'SKILL.md'), `---\nname: ${name}\ndescription: Says ${name}.\n---\nSay ${name}.\n`)
  return folder
}

async function uploadFolder(field: Locator, folder: string, status: number) {
  const upload = field.page().waitForResponse(
    (response) => response.request().method() === 'POST' && response.url().endsWith('/upload'),
  )
  await field.setInputFiles(folder)
  const response = await upload
  expect(response.status(), await response.text()).toBe(status)
}

function getCard(page: Page, folder: string) {
  return page.locator('.skill-col').filter({ hasText: folder })
}

async function expectCardSkills(page: Page, folder: string, skills: string[]) {
  const card = getCard(page, folder)
  await card.getByRole('button', { name: folder }).click()
  await expect(card.getByRole('button', { name: 'Enabled:' })).toHaveCount(skills.length)
  for (const skill of skills) await expect(card.getByRole('button', { name: `Enabled: ${skill} skill` })).toBeVisible()
}

/** The uploaded folders of this run. */
async function listFolders(request: APIRequestContext) {
  const response = await request.get('/api/apps/skills')
  expect(response.status(), await response.text()).toBe(200)
  const collections: SkillCollection[] = await response.json()
  return collections
    .filter((collection) => collection.name.endsWith(suffix))
    .map(({ id, name, skills }) => ({ id, name, skills: skills.map((skill) => skill.name) }))
}

test('a folder uploads its skills only, and Upload again replaces them', async ({ page, request }) => {
  const folder = join(temporaryFolder, team)
  writeSkill(folder, alpha)
  writeSkill(folder, beta)
  writeFileSync(join(folder, 'README.md'), 'The skills of the team.\n')
  mkdirSync(join(folder, 'notes'))
  // Druks refuses the upload if the page sends this file too.
  writeFileSync(join(folder, 'notes', 'plan.md'), Buffer.alloc(SIZE_LIMIT + 1))

  await page.goto('/settings/skills')
  await uploadFolder(page.getByLabel('Upload a folder'), folder, 200)
  await page.reload()
  await expectCardSkills(page, team, [alpha, beta])
  const folders = await listFolders(request)
  expect(folders).toEqual([{ id: expect.any(String), name: team, skills: [alpha, beta] }])

  rmSync(join(folder, alpha), { recursive: true })
  rmSync(join(folder, beta), { recursive: true })
  writeSkill(folder, gamma)
  await uploadFolder(getCard(page, team).getByLabel('Upload again'), folder, 200)
  expect(await listFolders(request)).toEqual([{ id: folders[0].id, name: team, skills: [gamma] }])
})

test('a folder name or a skill name that is in use refuses the upload', async ({ page }) => {
  const first = join(temporaryFolder, 'first', team)
  writeSkill(first, alpha)
  writeSkill(first, beta)
  const sameName = join(temporaryFolder, 'second', team)
  writeSkill(sameName, gamma)
  const sameSkill = join(temporaryFolder, crew)
  writeSkill(sameSkill, alpha)

  await page.goto('/settings/skills')
  const field = page.getByLabel('Upload a folder')
  await uploadFolder(field, first, 200)
  await uploadFolder(field, sameName, 409)
  await uploadFolder(field, sameSkill, 422)
  await expect(page.getByRole('alert')).toContainText(alpha)

  await page.reload()
  await expectCardSkills(page, team, [alpha, beta])
  await expect(getCard(page, crew)).toHaveCount(0)
})

test('a folder of 1000 files uploads, and one of more files or more than 25 MiB does not', async ({ page }) => {
  const [fits, crowded, heavy] = [`fits-${suffix}`, `crowded-${suffix}`, `heavy-${suffix}`]
  const fitsSkill = writeSkill(join(temporaryFolder, fits), alpha)
  const crowdedSkill = writeSkill(join(temporaryFolder, crowded), beta)
  // Starlette parses at most 1000 files in a form, the SKILL.md included.
  for (let index = 1; index < 1000; index++) {
    writeFileSync(join(fitsSkill, `note-${index}.md`), 'A note.\n')
    writeFileSync(join(crowdedSkill, `note-${index}.md`), 'A note.\n')
  }
  writeFileSync(join(crowdedSkill, 'note-1000.md'), 'A note.\n')
  writeFileSync(join(writeSkill(join(temporaryFolder, heavy), gamma), 'data.bin'), Buffer.alloc(SIZE_LIMIT + 1))

  await page.goto('/settings/skills')
  const field = page.getByLabel('Upload a folder')
  await uploadFolder(field, join(temporaryFolder, fits), 200)
  await uploadFolder(field, join(temporaryFolder, crowded), 400)
  await expect(page.getByRole('alert')).toContainText('1000')
  await uploadFolder(field, join(temporaryFolder, heavy), 413)

  await page.reload()
  await expectCardSkills(page, fits, [alpha])
  for (const folder of [crowded, heavy]) await expect(getCard(page, folder)).toHaveCount(0)
})

test('a new agent is offered the skills that are on, and none after Remove', async ({ page }) => {
  const folder = join(temporaryFolder, crew)
  writeSkill(folder, alpha)
  writeSkill(folder, beta)
  const card = getCard(page, crew)
  const skillsDialog = page.getByRole('dialog', { name: 'Add skills' })

  await page.goto('/settings/skills')
  await uploadFolder(page.getByLabel('Upload a folder'), folder, 200)
  await card.getByRole('button', { name: crew }).click()
  await card.getByRole('button', { name: `Enabled: ${beta} skill`, pressed: true }).click()
  await expect(card.getByRole('button', { name: `Enabled: ${beta} skill`, pressed: false })).toBeVisible()

  await page.goto('/agents/new')
  await page.getByRole('link', { name: 'Skills and services' }).click()
  await page.getByRole('button', { name: 'Add skills' }).click()
  await expect(skillsDialog.getByRole('checkbox', { name: alpha })).toBeVisible()
  await expect(skillsDialog.getByRole('checkbox', { name: beta })).toHaveCount(0)

  await page.goto('/settings/skills')
  page.once('dialog', (confirm) => confirm.accept())
  await card.getByRole('button', { name: 'Remove' }).click()
  await expect(card).toHaveCount(0)

  await page.goto('/agents/new')
  await page.getByRole('link', { name: 'Skills and services' }).click()
  await page.getByRole('button', { name: 'Add skills' }).click()
  await expect(skillsDialog).toBeVisible()
  for (const skill of [alpha, beta]) await expect(skillsDialog.getByRole('checkbox', { name: skill })).toHaveCount(0)
})
