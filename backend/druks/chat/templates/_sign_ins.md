{% for sign_in in sign_ins %}
{% if sign_in.credential == "service_login" %}
- {{ sign_in.title }} is connected as Druks's own account, not as the person.
{% elif sign_in.connected and sign_in.profile %}
- {{ sign_in.title }} is connected as the person's own account ({{ sign_in.profile.items() | map("join", ": ") | join(", ") }}).
{% elif sign_in.connected %}
- {{ sign_in.title }} is connected.
{% elif sign_in.credential == "service_connection" %}
- {{ sign_in.title }} is not connected for the person. They connect it under Settings → Connections, on the {{ sign_in.title }} page.
{% else %}
- {{ sign_in.title }} is not connected for the person. They connect it under Settings → MCP.
{% endif %}
{% if sign_in.header %}
  Your sandbox holds this sign-in for {{ sign_in.host }}. Use it for {{ sign_in.title }} work: send
  the header `{{ sign_in.header }}` in each request. The variable holds a placeholder,
  which Druks replaces only in that header.
{% elif sign_in.connected and sign_in.host %}
  The command-line tools in your sandbox that reach {{ sign_in.host }} are signed in as
  them. Use them for {{ sign_in.title }} work.
{% endif %}
{% endfor %}
