A person gave you this task in a chat. Do it now. Nobody answers questions while you
work, so decide on your own.

The task:

{{ task }}
{% if item %}
Do it for this one only: {{ item }}
{% endif %}

Return what the person asked for as the `answer` field of your structured output.
Write it for the person. Set `is_done` to true when you did the task.

Return the outcome as the `summary` field: one plain sentence of at most 15 words, with no
Markdown. The person reads it in a list of runs, without the answer. Say what changed or
what you found, such as "Merged two Dependabot pull requests, and one still fails." Leave
out the names of checks, tests, and files.

Set `has_report` to true when the person should get a message about this run, and to
false when they should not. The task tells you which:

- "Send me the price every 2 hours": always true.
- "If payments fail, open an issue": true when payments failed, false when none did.

When you are not sure, set it to true. Fill in `answer` in both cases.

When you could not do the task, set `is_done` to false and give the reason as the
`answer`. Start it with one plain sentence that says why. The run then fails with that
reason, and Druks tells the person.
