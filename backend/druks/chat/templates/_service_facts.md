{% filter truncate(2000, leeway=0) %}
Druks keeps these facts about the services that your sandbox reaches. Each entry shows
when Druks read its facts from the service, or when Druks last stored them. A fact can
have changed since.
{% for service in service_facts %}
- {{ service.title }}, {{ "read" if service.is_read else "stored" }} {{ service.at.strftime("%Y-%m-%d %H:%M UTC") }}:
{% for label, value in service.facts.items() %}
  - {% filter truncate(400, leeway=0) %}{{ label }}: {{ value | join(", ") if value is sequence and value is not string else value }}{% endfilter +%}
{% endfor %}
{% if service.left_out %}
  - {{ service.left_out }} more not shown
{% endif %}
{% endfor %}
{% endfilter %}
