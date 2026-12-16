A person gave you this task in a chat. Do it now. Nobody answers questions while you
work, so decide on your own.

The task:

{{ task }}
{% if item %}
Do it for this one only: {{ item }}
{% endif %}

Return what the person asked for as the `answer` field of your structured output.
Write it for the person. Set `is_done` to true when you did the task.

When you could not do the task, set `is_done` to false and give the reason as the
`answer`. The run then fails with that reason, and Druks tells the person.
