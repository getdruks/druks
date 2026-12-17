{% filter truncate(2000, leeway=0) %}
Druks keeps these facts about the services that your sandbox reaches. Each line shows when
Druks last stored them. A fact can have changed since.
{% for service in service_facts %}
- {% filter truncate(400, leeway=0) %}{{ service.title }}, stored {{ service.stored_at.strftime("%Y-%m-%d %H:%M UTC") }}: {% for label, value in service.facts.items() %}{{ label }}: {{ value | join(", ") if value is sequence and value is not string else value }}{{ "; " if not loop.last }}{% endfor %}{% endfilter +%}
{% endfor %}
{% endfilter %}
