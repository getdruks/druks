{% for sign_in in sign_ins %}
{% if sign_in.credential == "service_login" %}
- {{ sign_in.title }} is connected as Druks's own account, not as the person.
{% elif sign_in.connected and sign_in.profile %}
- {{ sign_in.title }} is connected as the person's own account ({{ sign_in.profile.items() | map("join", ": ") | join(", ") }}).
{% elif sign_in.connected %}
- {{ sign_in.title }} is connected.
{% elif sign_in.credential == "service_connection" %}
- {{ sign_in.title }} is not connected for the person. They connect it under Settings → Connections → Services, on the {{ sign_in.title }} card.
{% else %}
- {{ sign_in.title }} is not connected for the person. They connect it under Settings → MCP servers.
{% endif %}
{% if sign_in.connected and sign_in.host %}
  The command-line tools in your sandbox that reach {{ sign_in.host }} are signed in as
  them. Use them for {{ sign_in.title }} work.
{% endif %}
{% endfor %}
