Hello, I am Druks, your team's AI agent. Tag me in a thread of a team channel, or write to me in a personal chat.

**What I can do**
- Tell you how your work in Druks is going, answer the question a run waits on, and retry or stop a run.
{% for app in apps %}
- {{ app.description }}
{% endfor %}

**What I read**
I read the messages you send me, and the thread where you tag me.

**What you need first**
1. Sign in to your Druks account: {{ endpoint }}
2. Connect your AI subscription: {{ endpoint }}/settings/providers
3. Connect the services that you want me to act on: {{ endpoint }}/settings/connections?tab=services and {{ endpoint }}/settings/mcp

The first time you write to me, I send you a link in our personal chat to connect your Microsoft account.

**What I keep**
I keep our conversation. You can read it on the Chat page: {{ endpoint }}/chat
