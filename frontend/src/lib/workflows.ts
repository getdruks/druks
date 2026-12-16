import { CircleCheck, CircleDot, CircleHelp, CircleSlash, CircleX, Clock, Play, Zap } from 'lucide-react'

import type { RunState, WorkflowRow, WorkflowRun } from '../api/types'

const capitalize = (words: string) => words.charAt(0).toUpperCase() + words.slice(1)

export function workflowLabel(name: string): string {
  return capitalize(name.replaceAll(/[-_]/g, ' '))
}

/** The start by one of ``events``, such as "When a pull request opens in GitHub". An event
 * with no label shows its name. */
export function eventWords(events: string[], labels: Record<string, string> = {}): string {
  const words = events.map((event) => {
    const label = labels[event]
    return label ? `when ${label.charAt(0).toLowerCase()}${label.slice(1)}` : `on ${event}`
  })
  return capitalize(words.join(' or '))
}

export const isFailed = (run: WorkflowRun) => run.state === 'failed' || run.state === 'orphaned'

// Druks loads a file only when it starts, so a saved change waits for that start.
export const STATE_NOTES: Partial<Record<WorkflowRow['state'], string>> = {
  new: 'Druks runs this workflow after its next start.',
  changed: 'Druks runs the change after its next start. That start cancels the live runs of this workflow.',
  removed: 'Druks stops this workflow at its next start. That start cancels its live runs.',
}

export const LOOKS: Record<RunState, [string, typeof CircleCheck, string]> = {
  finished: ['finished', CircleCheck, 'Finished'],
  running: ['running', CircleDot, 'Running'],
  scheduled: ['running', CircleDot, 'Running'],
  parked: ['waits', CircleHelp, 'Waits for an answer'],
  failed: ['failed', CircleX, 'Failed'],
  orphaned: ['failed', CircleX, 'Failed'],
  cancelled: ['none', CircleSlash, 'Cancelled'],
}

/** The examples of New workflow. Each names an agent; the editor puts in one that the person has. */
export const EXAMPLES = [
  {
    Icon: Play,
    title: 'Check blog post',
    text: 'You paste a draft. It checks the facts, then corrects the language.',
    file: `apiVersion: druks/v1
kind: Workflow
name: check-blog-post
description: Checks the facts of a draft, then corrects its language.
agent: technical-writer
runs:
  onDemand: true
inputs:
  - {name: draft, type: markdown}
instructions:
  - name: find_mistakes
    prompt: |
      List each wrong name, number and link in this draft,
      with a source: {{ workflow.draft }}
    outputs:
      - {name: mistakes, type: markdown}
  - name: correct
    prompt: |
      Correct these mistakes, then the grammar. Keep the voice of
      the writer. Mistakes: {{ workflow.mistakes }}
      Draft: {{ workflow.draft }}
    outputs:
      - {name: post, type: markdown}
steps:
  - {name: check_facts, instruction: find_mistakes}
  - {name: correct_text, instruction: correct}
outputs:
  - {name: post}
`,
  },
  {
    Icon: Clock,
    title: 'Watch our competitors',
    text: 'Every Monday, it reads their news and writes what changed.',
    file: `apiVersion: druks/v1
kind: Workflow
name: watch-our-competitors
description: Reads the news of our competitors and writes one page about what changed.
agent: sales-researcher
runs:
  onDemand: true
  onSchedule: "0 9 * * 1"
instructions:
  - name: list_changes
    prompt: |
      Read the news and the changelogs of Fabrikam, Contoso and
      Adventure Works. List what changed in the last seven days.
    outputs:
      - {name: changes, type: markdown}
  - name: write_page
    prompt: |
      Write one page from this list. Start with the change that
      matters most to us: {{ workflow.changes }}
    outputs:
      - {name: page, type: markdown}
steps:
  - {name: read_the_news, instruction: list_changes}
  - {name: write_one_page, instruction: write_page}
outputs:
  - {name: page}
`,
  },
  {
    Icon: Zap,
    title: 'Explain pull request',
    text: 'When one opens in GitHub, it posts a comment on what changes.',
    file: `apiVersion: druks/v1
kind: Workflow
name: explain-pull-request
description: Reads a new pull request and posts a comment that says what changes.
agent: technical-writer
runs:
  onEvent:
    github.pr_opened: {}
inputs:
  - {name: repo, type: repository}
  - {name: pr_number, label: Pull request, type: number}
instructions:
  - name: explain
    prompt: |
      Read pull request {{ workflow.pr_number }} of {{ workflow.repo }}.
      Say in plain words what changes, and what can break.
    outputs:
      - {name: summary, type: markdown}
  - name: comment
    prompt: |
      Post this text as a comment on pull request
      {{ workflow.pr_number }}: {{ workflow.summary }}
steps:
  - {name: read_the_change, instruction: explain}
  - {name: post_the_comment, instruction: comment}
outputs:
  - {name: summary}
`,
  },
  {
    Icon: CircleHelp,
    title: 'Reply to customer',
    text: 'It drafts the reply, then waits for your answer.',
    file: `apiVersion: druks/v1
kind: Workflow
name: reply-to-customer
description: Drafts the reply to a customer and asks you before it goes on.
agent: support-lead
runs:
  onDemand: true
inputs:
  - {name: message, type: markdown}
instructions:
  - name: draft
    prompt: |
      Draft a short reply to this customer: {{ workflow.message }}
      Ask what you need to know, such as a price or a date.
    outputs:
      - {name: reply, type: markdown}
      - {name: questions, type: text, many: true}
  - name: finish
    prompt: |
      Put these answers in the reply: {{ workflow.answers }}
      Reply: {{ workflow.reply }}
    outputs:
      - {name: final_reply, type: markdown}
steps:
  - {name: draft_the_reply, instruction: draft}
  - {name: ask_you, ask: [reply, questions]}
  - {name: finish_the_reply, instruction: finish}
outputs:
  - {name: final_reply}
`,
  },
]
