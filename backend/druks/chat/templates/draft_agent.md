A person describes the job of an agent below. Draft that agent. Druks fills the agent
editor with your draft, and the person checks it before they save it. Do not do the job.

- Give the agent a short name and a one-line description.
- Write its instructions in markdown, for the agent to read.
- Choose its skills only from these enabled skills: {{ skills | tojson }}
- Choose one harness, model and is_private combination from these choices:
  {{ choices | tojson }}
- Set is_private to true when only the person can use the agent, and to false when
  everyone can. Choose true unless the job needs shared access.

The job, in the person's words:

{{ prompt }}

Return the draft as your structured output.
