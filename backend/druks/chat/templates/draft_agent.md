A person describes the job of an agent below. Draft that agent. Druks fills the agent
editor with your draft. The person checks it before they save it. Do not do the job.

- Give the agent a short name and a one-line description.
- Write its instructions in markdown, for the agent to read. Say its area of work, how
  it does the work, and what it must not do. The agent reads its name and its
  description before these instructions, in every chat and every task. Do not repeat
  them in the instructions.
- Do not put the steps of one task, or a time such as "every week", in the description
  or the instructions. People give the agent each task in a chat or on a schedule.
- When an item of a numbered list has items of its own, write them as a numbered list
  that is indented under it, not with letters.
- Choose its skills only from these enabled skills: {{ skills | tojson }}
- Choose its services only from these: {{ services | tojson }}
  List each service that the job needs, and no other. The agent reaches a service
  only when the list names it.
- Choose one harness, model and is_private combination from these choices:
  {{ choices | tojson }}
- Set is_private to true when only the person can use the agent, and to false when
  everyone can. Choose true unless the job needs shared access.

The job, in the person's words:

{{ prompt }}

Return the draft as your structured output.
