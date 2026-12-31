import type { FileSummary } from '../../api/types'

/** A file that Druks holds, or one that the person picked and did not send yet. */
export type PostFile = Pick<FileSummary, 'url' | 'contentType' | 'name'> | File

/** What a post shows of ``values``, the value of each input of its drawing. */
export function readPost(values: Record<string, unknown>) {
  return {
    // A network shows no empty line at the end of a text.
    text: ((values.text as string | null | undefined) ?? '').trimEnd(),
    file: (values.file || null) as PostFile | null,
    cover: (values.cover || null) as PostFile | null,
  }
}
