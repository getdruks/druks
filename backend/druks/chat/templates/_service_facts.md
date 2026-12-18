Druks keeps these facts about the services that your sandbox reaches. Each entry shows
when Druks read its facts from the service, or when Druks last stored them. A fact can
have changed since.
{% for service in service_facts %}
- {{ service.title }}, {{ "read" if service.is_read else "stored" }} {{ service.at.strftime("%Y-%m-%d %H:%M UTC") }}:
{% for line in service.lines %}
  - {{ line }}
{% endfor %}
{% endfor %}
