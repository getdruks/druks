import { expect, it } from 'vitest'

import type { Follows, Link } from '../api/types'
import { fillPath, hrefForLink, subjectIdentity } from './pages'

it('encodes the path and puts the other arguments in the query', () => {
  expect(fillPath('/field_notes/notes/{note_id}', {
    note_id: 'a/b!', edit: '1', 'a+b': 'a & b/#~*',
  })).toBe('/field_notes/notes/a%2Fb%21?edit=1&a%2Bb=a+%26+b%2F%23%7E*')
})

it('encodes the subject id of a link for an app without its own subject path', () => {
  const link: Link = {
    block: 'link',
    label: 'Open',
    page: '',
    arguments: {},
    url: '',
    subject: { subjectApp: 'reviews', subjectType: 'pull_request', subjectId: 'acme/web#8105' },
  }
  expect(hrefForLink(link, 'reviews', [])).toBe('/reviews/pull_request/acme%2Fweb%238105')
})

it('gives a subject link no address outside an app', () => {
  const link: Link = {
    block: 'link',
    label: 'Open',
    page: '',
    arguments: {},
    url: '',
    subject: { subjectApp: 'field_notes', subjectType: 'note', subjectId: '7' },
  }
  // A review context lent to an app's own frontend has no app pages around it.
  expect(hrefForLink(link, '', [])).toBe('')
})

it('tells apart the subjects of two apps that have the same type and id', () => {
  const ours: Follows = { subjectApp: 'newsletter', subjectType: 'post', subjectId: '1' }

  expect(subjectIdentity({ ...ours, subjectApp: 'marketing' })).not.toBe(subjectIdentity(ours))
})
