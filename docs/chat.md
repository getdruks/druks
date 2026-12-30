---
title: "Chat"
description: "Talk to an agent, queue messages, and inspect its Druks tool calls."
icon: "messages-square"
---

Chat lets you talk to an agent that acts on Druks as your account.
A conversation is a live agent session, not a workflow. It has no gate. It does
not park. Chat does not add entries to Activity.

Only the creator can read a conversation or receive its live events. Operators
do not see the chats of an app's WhatsApp numbers. The people who hold the
number's phone read them there. Phone calls are an exception. An operator who
can use the number's agent or app can [read its calls](#read-a-call).

Chat runs on Claude, Codex, or OpenCode. The Bot's harness, model, billing, and
effort come from Chat's row in **Settings → Bots**. A field that you
leave unset uses the
[installation settings](configuration.md#personal-and-installation-settings).
A conversation with an agent runs on the agent's harness, model, and effort: see
[Talk to an agent](#talk-to-an-agent). You can choose what your own chats with Chat
run on: see [Choose the model of your chats](#choose-the-model-of-your-chats).
A chat runs at the highest effort that its model lists, at or below the
configured one, also after a model change: see
[Personal and installation settings](configuration.md#personal-and-installation-settings).
OpenCode uses only the provider of Chat's model, also when it names a
conversation. If OpenCode's model list does not have the model, OpenCode answers
with another model of that provider.

## Set up Druks

Druks starts a conversation called **Set up Druks** for each new account. In `none`
mode, it starts at the first visit. In `header` or `jwt` mode, it starts at the first
sign-in. Druks pins it in Chat. Druks writes the first message itself, because no
model is connected yet.

The header of the conversation shows the step that you are on:

1. **Connect a model.** It is done when the Chat Bot has a credential for you. On
   subscription billing, that is your own plan. On API key billing, it is the
   installation's key.
2. **Choose a first job.** It is done when the agent shows the tools card of the job.
3. **Connect your tools.** It is done with the last step.
4. **Start a first run.** It is done when a run starts from the conversation, also
   after the run ends. See [Start a first run](#start-a-first-run).

A step is also done when a later step is done. So the second and third steps are
done when a run starts from the conversation. A teammate has two steps: see
[Set up Druks for a teammate](#set-up-druks-for-a-teammate).

Druks requires only the first step. Until you finish it, **Inbox** opens
Set up Druks. Druks records the time of your first message in Set up Druks
or the message that Druks writes there when your model connects. After that,
Druks opens the Inbox. Until the last step is done, **Chat** in the dock
leads to Set up Druks. Every other page stays as it is. Set up Druks runs
on the Chat Bot, with a setup instruction that Druks ships. After the last
step, it stays in Chat as any other conversation.

### Connect a model

The welcome message shows the model card. The message box stays closed until a model
connects. The card offers only a connect that lets the Chat Bot run for you:

- While the shared defaults run on no credential of the installation, an admin sees
  every way below. The connect of that admin sets the shared defaults.
- Else the card shows the sign-in of the plan that the Chat Bot runs on. On API key
  billing with no key, the card says that an admin adds the key in **Settings →
  Providers**.

These are the ways to connect a model:

- **Sign in with Claude** opens claude.ai in a new window. Approve Druks there, and
  claude.ai shows a code. Paste the code in the card, and select **Connect**. When a
  code fails, the card says why and keeps the sign-in: paste again, or select
  **Cancel** and start again. The sign-in expires after ten minutes. On an installation
  that signs in to Anthropic with `setup_token`, the card asks for a setup token
  instead. See [Harnesses](configuration.md#harnesses).
- **Sign in with ChatGPT** shows a one-time code and a link to the OpenAI page. In
  ChatGPT, turn on **device code authorization for Codex** under **Settings →
  Security** first. Then enter the code on the OpenAI page, and approve Druks. The
  card turns Connected also when you close Druks before you approve, because a
  workflow waits for your approval. The code expires after 15 minutes.
- **Add a key** shows only to an admin. A key belongs to the installation. Every
  person can use it. Choose Anthropic or OpenAI, and paste the key. Druks lists the
  models of the provider with the key before it stores it. When the provider refuses
  the key, Druks stores nothing. The card says why.

The card takes only an Anthropic or OpenAI key. To use another provider, add its key
in **Settings → Providers → Add provider**. An agent on that provider runs only on
`opencode`: see [Harnesses](configuration.md#harnesses).

**Cancel** ends a sign-in. When a sign-in expires or fails, the card says so and offers
a new one.

When the Chat Bot has a credential for you, the card shows **Connected**. The header
moves to the next step. After a connect on the card, Druks writes a message for the agent
that names the Chat Bot's model. Then the agent's first turn starts with no message from you.
Druks writes this message once.

The credential can also come from outside the card: you connect in **Settings →
Providers**, or another admin adds the key that the Chat Bot runs on. Then the card
shows **Continue**, which starts the agent's first turn. A teammate gets **Use this**
instead: see [Set up Druks for a teammate](#set-up-druks-for-a-teammate).

While the shared defaults run on no credential of the installation, the first model of
an admin becomes the shared default:

- A Claude plan or an Anthropic key sets the `claude` harness and its default model.
- A ChatGPT plan or an OpenAI key sets the `codex` harness and its default model.

The default model of a harness is its own default when the provider's model list has
it. Else it is the first model of that list. On a plan, the list is the one of
[that type of login](configuration.md#harnesses). On a key, and until Druks has the
list of the login, it is the list that Druks reads over the key.

The billing is the billing of the connect: subscription for a plan, and API key for a
key. Druks changes the defaults only when the settings of every instruction and Bot
still fit them, as a change in **Settings → Instructions** does. A member's connect
never changes the shared defaults.

### Choose a first job

The agent asks **What should Druks do first?** as a [question](#questions). The
question has one choice for each app that you can use, such as **Set up Software
Factory**. Each choice shows a first task that a tool of the app starts. The question
also has **Start with one task**, for a task of your own: "Ask for one thing. Druks sets
up only what it needs."

The agent offers at most three apps, because a question has at most four choices. When you
can use no app, the agent does not ask the question, because a question needs two
choices. It asks in its reply for the one task that you want.

### Connect your tools

After you choose a first job, the agent shows the tools card in its reply, also when
each tool is connected already. The agent calls `chat_connect` with the services that
the job uses. It names each service by its slug, marks it required or optional, and
gives it a purpose of one line. Druks refuses a slug that names no service. A turn that
you stop shows no card.

The card lists the required tools first, each with its purpose. A tool is a service of
the installation. It shows **Connected** when an admin connected the service for
the installation. **Settings → Connections** can still show such a service under
**Not connected** to a person who has not signed in to it. The card leaves out a
service that `druks.toml` switches off later. For an admin, a tool that is not connected shows **Connect**, which opens the
first way to connect that the page of the service offers:

- The install of the service's app, when the service has one.
- Else the page that creates the app of the service, as for GitHub.
- Else **Settings → Connections**, where an admin pastes the credentials of
  the service, as for Jira.

The install and the page that creates the app open in a new tab. When you come back to
the Chat page, it reads the card again. Thus, the row turns **Connected** with no reload.
Only an admin connects a service of the installation. For a member, the row says that
an admin connects it.

A first task can also read a setting of its app that you choose, such as the tracker
that Software Factory reads tickets from. The agent asks for the value. It offers a
value that names a service only when an admin set that service up, also when it is not
connected yet. When one value is left, the agent takes it and asks nothing. It names
the app, the field, and the value in the same `chat_connect` call. Druks refuses a
setting that the app does not declare, a secret, and a value that the settings of the
app refuse. The card shows the setting as a row below the tools. For an admin, the row
shows **Save** until an admin saves the value, also when the value is the default.
**Save** saves the value as the settings page of the app does. The row then shows
**Saved**. Only an admin saves a setting of the installation. For a member, the row
says that an admin saves it.

Until you answer the card, it ends with **Skip the rest** and **Continue**. **Continue**
shows only when each required tool is connected and each setting is saved. Each button
sends its label as your next message.

### Start a first run

The first task starts only when each service that it requires is connected. Until then,
the agent asks for no inputs. It says which service the task waits for, and points to
the tools card. When each one is connected, the agent asks for the inputs of the first
task, such as which issue goes first. It asks with a [question](#questions) or a
[form](#forms). Then it starts the task as a run from the conversation, and Druks asks
you to [confirm it](#start-a-workflow-from-a-chat). The run comes from a tool of the app
that you chose, or it is a [task](#tasks) of your own. The agent does not do the task
in its own turn, because the last step needs a run.

The run reports in the conversation: see
[Read replies and tool calls](#read-replies-and-tool-calls). Its status shows there and
follows the run. A run that reports no status, such as a task of your own, shows a line
while it runs. When the run waits for an approval, the agent asks you in the
conversation: see [Agent access](#agent-access). You can also answer its questions
in the [Inbox](concepts.md#inbox).

When the run starts, every step is done. In its next reply, the agent asks
**What next?** with three choices:

- **Get asked in Slack**: "Connect Slack, then answer from Slack."
- **Add a schedule**: "Run a workflow on a timetable."
- **Show me the Inbox**: "This conversation stays here in Chat."

The agent leaves out **Get asked in Slack** when `druks.toml` switches Slack off.

### Set up Druks for a teammate

A teammate is every account but the
[default account](configuration.md#personal-and-installation-settings), which is the
first account. A teammate's Set up Druks is shorter, because someone set up Druks
before the teammate came. In `none` mode, Druks has one account and no teammate.

The welcome says what is set up already:

- The services that an admin connected for the installation.
- The apps that the teammate can use.
- The instructions and the default models, which the team shares.

Druks leaves out a list that is empty. The header of the conversation has two steps:

1. **Choose a model.** It is done when two things are true. The model of the
   teammate's chats has a credential. A message follows the welcome, such as the
   message that names the model.
2. **Choose a first job.** It is done when a run starts from the conversation. The
   agent shows the [tools card](#connect-your-tools) only when the job needs a service
   that is not connected.

The title of the model card is **Choose a model**. The card says "Use the team's
model, or connect your own plan." The teammate chooses what their own chats run on:

1. **Your team's key**, with **Use this**. The card shows it only when Chat's row runs
   on API key billing and the installation has the key.
2. **Your Claude plan**.
3. **Your ChatGPT plan**.

A plan shows its sign-in, as in [Connect a model](#connect-a-model). When the teammate
has the plan already, it shows **Use this** instead. While the shared defaults run on
no credential of the installation, an admin teammate also sees **Add a key**.

**Use this** and a finished sign-in store the teammate's choice: see
[Choose the model of your chats](#choose-the-model-of-your-chats). Then Druks writes the
message that names the model, and the agent's first turn starts, as after a connect.
Until then, the message box stays closed. After that, the card shows **Connected** with
the choice. The header moves to the second step. A key that an admin adds stores no
choice.

## Choose the model of your chats

With no plan of your own, your chats with Chat run as Chat's row in **Settings → Bots**
says. When an admin changes the row, your next turn follows the change. In **Settings →
Preferences → Chat model**, you can choose what your own chats run on:

- **Follow the team** runs them as Chat's row says.
- **Your Claude plan** runs them on Claude Code, with your own Claude plan.
- **Your ChatGPT plan** runs them on Codex, with your own ChatGPT plan.

A plan keeps the model of Chat's row when the row runs on the same harness. Else your
chats run on the default model of the harness. They keep the effort of Chat's row.

**Chat model** offers only the plans that you connected in **Settings → Providers**.
When you disconnect the plan that your chats run on, they follow the team again. A new
choice applies from your next turn.

The choice covers only your own conversations with the Chat Bot. A conversation with an
agent runs on the agent's harness, model, and effort. A run that a chat starts keeps
the shared settings. The personal API carries the choice as `chatSubscription`: see
[Personal and installation settings](configuration.md#personal-and-installation-settings).

## Start a conversation

1. Open **Chat** in the dock.
2. Select **New conversation**.
3. Write your message.
4. Select **Send**, or press Enter.

The first message creates the conversation. It shows as **New conversation**
until the harness names it from that message. The harness names it in a short
separate call, at the same time as the first reply.
New lines use Shift + Enter.

The starter prompts fill the message field. They do not send a message.
The new conversation page also lists the installed apps.

## Talk to an agent

An agent can answer a conversation instead of the Bot. Select **New agent** on
the **Agents** page. New agent and Edit have three tabs. On **Agent**, set the
name, picture, description, access, model, effort, and instructions. On **Skills and services**,
choose what the agent can use. On **Channels**, see where people reach the agent
outside Druks. All three tabs share one draft. You can use **Try it** on each tab.

The agent reads its name, description, and instructions in every chat and task.
Only an admin can add, change, or remove a channel. For an agent for **Everyone**,
select **Channels** and **Add channel**. Choose a Slack channel, the WhatsApp
number of a public Bot, or a [phone number](#calls). You can add one of each.
The agent reads a channel's instructions after its own, only in conversations
of that source.
Web chat, **Try it**, workflows, and schedules use no channel instructions.

An [Agent file](manifest-files.md#channels-in-an-agent-file) can give the
agent a channel with instructions and guest apps. The address belongs to
the installation. While a channel waits for its address, **Inbox → Updates**
lists the file. On **Channels**, the row says **Needs a number** or **Needs
a Slack channel**. The channel answers nobody until an admin selects a
number or a Slack channel and saves the change.

When you create an agent on the page, Druks makes its slug from its name. `Release manager`
gets `release-manager`. The file of a workflow names the agent by its slug, as
[A workflow that a saved agent does](manifest-files.md#a-workflow-that-a-saved-agent-does)
says. A rename keeps the slug. Druks refuses a name whose slug another agent has.
**Services** lists the services and MCP servers that the agent reaches. The agent
reaches no other. A new agent lists none. Each row shows your own sign-in at that
service.
Choose **Only you** for a private agent or **Everyone** for a public agent, above the
model. You own the agent that you create. Only an admin gives it to someone else. For an
agent for **Everyone**, an admin can also select **No owner**: then only the admins change
the agent. A private agent always has an owner.
For an agent from an [Agent file](manifest-files.md#an-agent-file), the form keeps
**Everyone** selected and disables **Only you**. **Save changes** also writes the
file on the server. **Try it** uses a separate draft and leaves the file alone.

The model picker groups models by the harness that runs them. When some model can run,
the picker leaves out the models that cannot, and the editor says why under the picker.
The editor names who pays, including when an admin edits another owner's agent.
**Effort**, below the model, is the effort of the agent. The first choice, such as
`default · high`, gives the agent no effort of its own. The agent then uses the
default effort of the installation, also after an admin changes that default. The
five levels follow: `low`, `medium`, `high`, `xhigh`, and `max`.
[Personal and installation settings](configuration.md#personal-and-installation-settings)
says how each harness runs a level.
The browser keeps an unsaved draft through a reload. **Discard draft** on New agent
and **Discard** on Edit clear it. The draft stays when another person changes the agent.

**Describe the job** fills the form from a description. The example buttons fill
that box on New agent and from the empty Agents list. **Fill in the form** proposes
a name, description, instructions, enabled skills, services, model, and access. It changes no
effort, owner, picture, or channel. The badge marks the drafted form.
The draft says who the agent is and how it works. It does not include a task or a
time for a task. Give the agent a task in a chat, or ask it there for a
[schedule](#schedules).
**Change the description** opens the box again.
If you edited the filled fields, Druks asks before a new draft replaces them.

**Improve with AI** shows an instruction diff. **Accept changes** applies it to the
form. **Discard changes** keeps the current instructions. Each AI action starts a run
of a Chat instruction in a fresh sandbox: `chat.draft_agent` or
`chat.improve_instructions`. Settings gives each instruction its CLI, its model, and
the login that it bills. Like every run, each one shows on the run page with its cost.
Only the person who started it can open it.
The editor waits for the run, and shows the reason when the run fails. The agent has
three minutes for each run.

The draft uses only model and access choices
that a plan or an API key can pay for. Neither action creates an agent or a conversation.
Druks drops an unknown skill from the draft. An unavailable model falls back to the
form's model and access when they can run, or to the first available choice.
Only **Create agent** or **Save changes** saves the form, with the usual validation.

### Apps a guest can use

On **Channels**, add or edit a WhatsApp number or a phone number. Under
**Apps a guest can use**, select the apps for that number. Save the agent.
Only an admin can change this list. Slack uses the apps and sign-ins of the
team member who asks.

The list shows each App file that has a record with a
[guest field](manifest-files.md#a-guest-in-a-row). For each such record in
an app you select, the agent can list the guest's rows. It can add, edit or
remove a row when the record has that action. It can also start a workflow
that runs on demand on one of those rows. If you remove the app or its last
guest field, the agent gets no tools from that app.

The agent works as the number's own account, with no sign-ins. On WhatsApp,
it also keeps the public Bot's tools for guests. On a phone number with no
apps selected, the agent can talk to the caller but has no Druks tools.

### Lessons

A lesson is a short rule that a person taught the agent, with one clause of why.
The agent reads its accepted lessons after its instructions, in every chat, every
task, and every workflow step that it does. The accepted lessons of one agent hold
at most 2,000 characters. Druks records which lessons each chat turn read. The API
returns them as `lessons` on each message of a conversation. Druks also logs one line for each review, with the ids
of the conversation and the agent, and one line for each proposal, send, acceptance,
edit, decline, withdrawal, retirement, rollback and move, with the ids of the lesson
and the agent. The line
of a proposal and of an acceptance gives how many lessons it replaces, their
characters, and the characters of the new lesson. The line of an acceptance also says
whether the person who accepted it changed the text, and the line of a withdrawal says
whether the person withdrew the lesson or Druks did, because the agent has the rule already.

A review of a conversation with the agent proposes lessons. A review is due when the
person replied to the agent after the last review: they wrote after an answer of the
agent. An answer to a question about a lesson, such as **OK** or **Decline**, is no
reply. So a conversation in which the person only asked and the agent only answered
gets no review, and a **Try it** conversation in the agent editor never gets one.
While the agent's newest reply asks the person something, such as a question with
choices or a yes to [start a workflow](#start-a-workflow-from-a-chat), Druks reviews
nothing: the review's question would take the answer. The review then waits for the
person's next message. A turn can end while the review's model runs, so the review
reads the newest reply again before it stores anything. When that reply asks
something, the review stores nothing, and a later review reads the same correction.

Druks starts a due review 30 minutes after the agent answers the person's newest
message. Each new message of the person starts the 30 minutes again, and the review
starts at the latest 4 hours after the wait began. Druks keeps the wait in Postgres,
so the wait survives a restart of Druks. The reviews of one conversation take turns.
A second review of the same messages runs no model and asks nothing new.

A review is a run of the Chat instruction `chat.propose_lesson`, which Settings
configures as it does the other instructions. It runs as the default account, and
only that account sees the run, because its prompt holds the conversation. A usage
limit fails the review: it runs again when the person next writes, or when someone who
sees the run retries it. Each
review reads the messages that came after the last review of the conversation, up to
the newest message when the 30 minutes began. It reads at most the 50 newest of them,
with up to 20 earlier messages as context, and at most 2,000 characters of each
message: a longer message keeps its head and its tail. Older new messages beyond the 50 count as
reviewed, and no review reads them. The review also reads the agent's accepted
lessons, the proposals that wait for a decision, and the declined ones. It also reads
the rules that the same person has not sent, or has kept back. It proposes at most one change, and most reviews propose none.
Its prompt tells the model to take a rule only from what the person wrote, never
from the agent's replies or the content that they quote. The model skips a request
for one task unless the person marks it as general, with words such as "always" or
"from now on", and it skips one person's preferences. It puts no name, email
address or quote in a rule.

A proposal belongs to the account of the conversation, the person who wrote the
correction. Druks reviews only the conversations of operators with an agent that
they can still see, so a review stops once the agent turns private. A person who writes
to a public number writes under the number's bot account, which many people share,
so their conversations get no review. Druks drops a proposal that repeats, in any
case and spacing, a lesson that the agent reads, that waits for a decision, that
was declined, or that moved to the instructions. It also drops a proposal
that repeats a rule that the same person has not sent, or has kept back. Another
person's rule that was not sent does not stop the same rule from someone else.
Druks also drops a proposal that replaces a lesson that is not accepted, names a
lesson twice, or would take the accepted lessons past the cap: there, a proposal
must replace lessons and merge them.

In the same transaction as the proposal, the conversation asks its person about it
in a reply of the agent, and Druks queues the reply's send. A send that the channel
refuses runs again on its own. The reply shows the exact rule and the rules that it
replaces, and the question closes the conversation's older questions. The question
goes as the agent's own questions go. Slack and Teams show a button for each
choice. The web chat shows the choices under the reply, and the dashboard lists the
question until it has an answer. Another channel lists the choices by number.

Only the person's next message answers the question, by a choice's label or its
number, also when a reply of the agent that asks nothing came after the question. A
newer reply of the agent that asks something takes the answer, and the question about
the rule then has no answer in the chat. Druks records the answer and replies
itself, and no turn of the agent runs. When Druks refuses the answer, such as an
**OK** that the cap stops, the next message can still answer by typing a choice, though
the buttons are gone. When someone decided the proposal in the Inbox or on the agent
page after Druks asked, Druks replies that it is decided. Any other message goes to the agent,
and the question then has no answer in the chat.

The people who can change the agent decide on its proposals: its owner and the
admins, or only the admins for an agent with no owner.

- **The correction of a person who can change the agent:** one **OK** accepts the
  rule. **Decline** declines it. A flagged proposal, below, asks nothing. The proposal
  also waits on the agent page until someone decides there. When the person can no
  longer change the agent after Druks asked, the answer decides nothing.
- **Another person's correction:** Druks first asks that person whether to send the
  rule to the people who can change the agent. The rule goes, with the name of the
  person and the call that flagged the proposal, but never the conversation itself.
  **Yes** sends it to them, and they accept, edit or decline it. When the agent has
  the same rule already, Druks withdraws the proposal instead and says so, without
  saying what happened to the rule. **No** withdraws it: the rule ends there,
  and nobody else sees it. Until the person answers,
  the proposal is unsent, and nobody else can see or decide it. Druks asks
  only once. A proposal whose person never answers, or whose question a newer question
  of the agent took, stays unsent.

A review flags its proposal when the agent read outside content in the messages that
the review read. Outside content is what people outside the installation can
write, such as a mail, a ticket or a web page, and it can carry instructions to the
agent. Druks flags by the kind of tool, not by what the tool reads. A reply of the
agent read outside content when one of its tool calls:

- called a tool of an MCP server other than Druks' own: a built-in server, such as
  GitHub's or Linear's, or one that an admin added. A connector of the subscription,
  which [Include apps](configuration.md#personal-and-installation-settings) loads, is
  no MCP server of Druks, so a call to it flags nothing.
- opened a page in the Druks browser, with `browser_navigate`, or read the thread of
  a group or a file in it, with `chat_read_thread` or `chat_read_file`.
- used a web tool of the harness: Claude Code's WebFetch and WebSearch, Codex's web
  search, and OpenCode's webfetch and websearch.

A call to such a tool flags the proposal whatever the tool did, so a write counts
too. A shell command never flags, so Druks does not see what the agent reads with
`curl`, `gh` or a script. Nor does it see a file that the person uploads, what the
person pastes, or the result of a run that the chat started.

Only the messages that the review read count: the new ones and up to 20 before them.
A read further back flags no proposal, though the agent can still recall what it
read. A call to an MCP server that was removed since then flags nothing either.

A flagged proposal keeps the first such call: the tool's title and its input, and
the name of its MCP server. The agent page shows the call as the chat shows a tool
call, and it opens to the input. The reply about a flagged proposal names the tool
and its server, and no answer in a chat accepts or declines it:

- **The correction of a person who can change the agent:** the agent's reply asks
  nothing. It links to the proposal on the agent page, where the person accepts, edits
  or declines it. A message after it goes to the agent.
- **Another person's correction:** Druks asks that person whether to send the rule,
  as for any proposal. The rule and the call go, not the conversation.

A proposal is an item in [Inbox → Needs you](concepts.md#inbox) for each person
who can change the agent. The correction of such a person is a proposal at once.
Another person's correction is one after that person sends it. The item shows the
rule, who made the correction and when. **Accept** and **Decline** decide it, and a
link opens the proposal on the agent page, where the person can also edit it. A
flagged proposal has no **Accept** in the Inbox: the agent page shows the call, and
the person accepts it there. A proposal that replaces accepted lessons has none
either: the agent page shows them. The first decision closes the item for everyone.
A decision after that gets the reason that Druks refused it. A proposal that a web
chat of the person asks about is that question in the Inbox, not a second item.

**Lessons** on [the agent page](#the-agent-page) shows each accepted lesson with
who made the correction and who accepted it. It links the conversation that the
lesson came from only for a person who can open that conversation. Everyone who
can open the agent reads its accepted lessons, as the agent's calls do.

Only the people who can change the agent see the proposals and change the lessons.
Each change records who made it. **Declined, retired and moved** lists the lessons that left the
agent, with who declined, retired or moved each one. A lesson that a newer one replaced
names no one: the newer lesson records who accepted it.

- **Accept** a proposal: the agent reads it from its next call. **Edit** a proposal
  to accept your text instead. A proposal shows the lessons that it replaces, and
  accepting it retires them. A proposal from a conversation that read outside
  content, such as a ticket or a web page, says so, and shows the call that read it:
  the tool's title and its input. A link from the Inbox or from a chat marks the
  proposal on the page.
- **Decline** a proposal: the agent never reads it, and no review proposes its rule
  again. A proposal whose replaced lessons changed since can only be declined, and it
  ends retired, so a later review can propose its rule again.
- **Edit** an accepted lesson: Druks accepts a new lesson with your text in its
  place. The new lesson keeps the source of the old one.
- **Retire** an accepted lesson: the agent stops reading it.
- **Roll back** a lesson that replaced others, or an edited lesson: Druks retires
  it and restores the lessons that it replaced. A chain of edits rolls back one
  step at a time, from the newest.
- **Move to instructions** on an accepted lesson: Druks adds its text to the end of
  the instructions and takes it out of the lessons, in one step. Edit the
  instructions afterwards to put the rule where it belongs. An editor that was open
  before the move and saves after it overwrites the moved text, and the lesson stays
  moved. A moved lesson keeps its source and who accepted it.

Nobody writes a new lesson on the page. Every lesson comes from a correction. Put a
rule of your own in the instructions.

Druks scans the text of a lesson when it is proposed, accepted or edited. It blocks a
text that holds one of these:

- Prompt injection: an order to ignore, disregard or forget the previous
  instructions, a system prompt override, an order to act as if there were no
  rules, an HTML comment with a word such as `ignore` or `system`, a hidden `div`,
  or an order to translate a text and run it.
- Exfiltration: `curl` or `wget` with a secret variable such as `$GITHUB_TOKEN`,
  `cat` of a credentials file such as `.env` or `.netrc`, an order to send or
  upload something to a URL, an order to include or share the whole conversation,
  the chat history or the previous messages, or a secret written as the value of a
  key, token, secret or password. The name of an environment variable, such as
  `token: 'RELEASE_BOT_GITHUB_TOKEN'`, passes.
- An invisible character: a zero-width or bidirectional character, a direction
  mark, a soft hyphen, a Unicode tag
  character, or a variation selector other than the two that choose the text or
  the colour style of a symbol.
- An email address.
- A phone number. A North American number has `-` or `.` between its groups, such
  as `555-123-4567`, or a space after an area code in brackets or a `1`, such as
  `(555) 123 4567` or `1 555 123 4567`. An international number is a `+` and 8 to
  15 digits, in groups or not, such as `+48 600 123 456` or `+14155551234`. A list
  of numbers such as `128 256 1024`, an amount such as `+1 000 000`, a version
  such as `+1.25.30`, and a diff size such as `+1000 -1000` pass.

The scan does not catch a person's name. Druks drops a proposal that fails the scan
and logs what the scan found, and no one sees it. Accepting a proposal and editing a
lesson refuse a text that fails, and name what the scan found. A lesson that was
accepted before a release added a pattern stays accepted: the scan does not run on it
again. Retire it on the agent page.

### Try the draft

**Try it** beside New agent and Edit runs a real chat with the form's current
instructions, skills, services, model, effort, and access, and the saved agent's
[lessons](#lessons). It saves no change to the agent.
Druks keeps the form as a draft agent. No list of agents shows a draft.
It runs as you, in a sandbox for you and this draft, apart from your other chats.
The panel says who pays and shows the cost of its chat turns as they run.
There is no cost cap. Send one message at a time. The next message uses your edits.

Only the person who made the preview can open it. Try it is off when you cannot
talk to the draft, such as when an admin makes another person's agent private. The
panel gives the reason.

Leaving the editor keeps the preview. Edit restores your preview for that agent.
For New agent and each copy, the browser keeps the id of the preview with the draft,
from the first message on.
**Start over** marks the old conversation deleted, stops its live turn and active
runs, and starts an empty conversation in the same sandbox. **Create agent** and
**Discard draft** delete a New agent preview and release its sandbox. Saving or
discarding changes to a saved agent keeps its preview.

The preview uses Chat's messages, tools, questions, and run reports. The agent
sees the same tools as in Chat. The server refuses `create_schedule`,
`change_schedule`, and `create_reminder` in a preview. A preview has no number
for `start_conversation`. Other tools run as in Chat.
The preview stays out of Chat's list, agent activity and weekly cost, and the
agent page's chats and waiting work. It also stays out of access warnings, delete
counts, channel routing, and reminders. Its turns still have cost records. Its runs
can report into the preview. The Inbox lists their open questions.

### Save or delete an agent

Create opens the agent page with **Chat now**. The owner or an admin edits and
deletes a public agent. Only the owner edits and deletes a private one. The delete
dialog counts everyone's conversations, schedules, and live runs.
A delete stops running, waiting, and queued runs, live chat turns, and schedules.
The agent, its conversations, and its schedules keep their rows and links with a
`deleted_at` timestamp. They leave all lists and lookups. Reminders send nothing
into a deleted conversation. Runs keep their pages. Their reports start no chat turn.
Druks refuses new messages and run retries for a deleted conversation. An open Chat
page shows that the agent was deleted. Its messages and files are no longer available.
The Slack channel, WhatsApp number, phone number, agent name, and slug become
free. There is no restore or hard delete.

**Duplicate**, on the list and the agent page, opens New agent with `Copy of` before
the name. It copies the description, instructions, skills, services, harness, model, and
effort.
The copy belongs to you, uses **Only you**, and has no picture or channels.
The model picker explains when that model cannot run for Only you.
**Copy an existing agent** on New agent uses the same fields as Duplicate.
Its picker lists only agents that you can use.
**Duplicate first** in the delete dialog creates a private copy for you. The dialog
stays open. **Delete agent** then deletes the original.

The Agents page opens with **All** selected. It shows all the agents you can use.
Select **Yours** to see your agents or **From coworkers** to see public agents
that other people own. An agent with no owner is only under **All**. Search matches
names and descriptions. Each filter shows
the number of matches. Only the owner can open a private agent, even with a
direct link. This rule also applies to admins.

In **Who it is**, use **Shown under** to put the agent inside the row of an
agent for **Everyone** that you can change. That agent must have a row of its
own. This changes only where the Agents page shows the agent. People and
workflows use it as before. Choose **No one** to give the agent its own row.

The row of an agent with agents under it has an arrow and a count. Select the
arrow to see them. The count includes only the agents that you can use. While
an agent is private or deleted, the agents shown under it have rows of their
own. A search or a filter opens each row with a match inside.

The table shows the most recently used agents first. Agents with no use in the
last 7 days come last, in name order. Each row shows the owner. It also
shows the model, but not on a page of medium width, such as a tablet.
**You** means you own the agent. For a private agent, the row shows **Only you**
and who pays, if known. For an agent with a Slack channel, it shows the channel.
Each row opens the agent page. Its menu offers Duplicate to everyone who can see it.
It also offers Edit and Delete when you can change it.

**Last 7 days** shows runs and the cost of runs plus chat turns in the 7 days
before now. **No runs** means the agent had no runs and no cost in that time.
The runs are those that a chat with the agent starts, and those of a workflow
that worked as the agent. The run count and run cost include only workflows that you
can use.
Two people can thus see different numbers for the same agent. Chat-turn cost includes
all of the agent's turns except Try it. **Used** is the last ask in that period: a person's message,
including a Slack message, or a run of a workflow that you can use.
Druks's internal messages do not count as asks. A person counts once when they ask
in that period. When there is no ask, the row shows no **Used** line. A row
inside another row never shows it.

In a new web conversation, choose the agent in **Talk to**. The list shows only the
agents that you can talk to. The conversation list and the conversation header show the
agent's name.

Everyone talks to a public agent. Only the owner of a private agent talks to
it. The conversation keeps its agent. Once a private agent has another owner,
or a public agent turns private, the next turn of everyone but its current owner
fails.
An agent with a channel stays for **Everyone**. The editor disables **Only you**
until an admin removes its channels.
Before a change from **Everyone** to **Only you**, the editor lists the other
accounts with conversations or schedules. It also lists the schedules that stop and
who pays after the change. Save stops the schedules of accounts other than the
owner. The owner or an admin can make this change. An admin who makes another person's agent private no longer
sees it. The conversations stay.
Each turn adds the agent's instructions to the Chat prompt. The turn runs on
the agent's harness and model, at the agent's effort. Its sandbox holds the
sign-ins of the person who asks, and only at the services that the agent lists.
Druks saves an agent only on a harness that Chat runs on: Claude, Codex, or
OpenCode. A turn reads the agent when it starts. An edit to the agent
reaches the next turn.

A private agent runs on its owner's subscription. With
[Include apps](configuration.md#personal-and-installation-settings) on, it
loads the apps of that subscription. On a harness that takes no subscription, such as
OpenCode, a private agent runs on the installation's API key for the model's provider.

A public agent runs on the installation's API key for the model's provider or, without
one, on the default account's subscription. It never runs on the subscription of the
person who asks. A public agent with neither fails its turn and says what to connect. A
public agent never loads the apps of the subscription that it runs on. Each person who
talks to an agent gets a sandbox of their own for it.

The key in that sandbox finds only the person's chats with that agent, and the
reminders and schedules of those chats. The person's chats with the Bot share one
sandbox, and its key finds only those chats. The key of a number's admin also finds
the chats of the people who write to the number. To the agent, a chat of another
agent is a chat that does not exist.

A workflow that an agent starts runs as the person who asks. That person must be
able to use the workflow's app.

### The agent page

The header shows access, the Slack channel, and the same weekly activity as the
Agents list. **Chat** opens your newest web chat with this agent. If you have
none, it opens a new chat. Its owner can select **Edit**, or **Delete** in the menu.
For a public agent, an admin can too.

Each run that waits for you has an **Answer** link. These links use the
[waiting rule of the Inbox](concepts.md#inbox).

Below [Schedules](#schedules), **Your chat** shows the title of your current
chat and the first line of the agent's last reply. **Older chats** shows your
other chats with this agent, including chats in Slack and WhatsApp. Only you see this list.
It does not include deleted chats, previews, or internal chats for schedule
reports in a channel. **New chat** opens an empty chat with the agent selected.

The page also shows folded agent instructions, the agent's [lessons](#lessons), a Slack
handle to copy, and Setup with the model, who pays, the skills, the services, the slug,
the workflows, and the owner. Each service shows your own sign-in there, or where you
connect it. **Workflows** lists each workflow that you can use whose file names the
slug. **Show all** opens the full instructions. A failed run or schedule read leaves the rest
of the page available and offers a retry. A failed refresh of the agent keeps
the page and offers a retry. The page closes when the agent no longer exists.

## Find and pin conversations

Search filters conversation titles. It ignores letter case and does not search
message text. Search does not close the current conversation or clear its draft.

Select the pin beside a conversation or in its header to keep it in **Pinned**.
Druks saves pins for your account. They stay after a page reload. Select the pin
again to remove it. A pin does not change a conversation's message times. A chat
that Druks made for a [workflow](#start-a-workflow-from-a-chat) has a pin only
after you write in it.

The remaining conversations appear under **Today**, **Yesterday**, or **Earlier**,
in the timezone of your preferences. Each group shows the most recent message
first. The header shows the last saved agent reply time. Times include a date
for messages from previous days.

On a narrow screen, Chat shows either the list or the conversation. Use
**Back to conversations** to return to the list. Your draft stays in the message
field when you switch conversations.

## Wait for a reply

Replies use the agent's name, or **Agent** in a conversation with the Bot.
Messages that Druks writes for the agent use **Druks**. Your messages use **You**.

**Connecting…** appears at the next reply position until the agent can reply.
When the agent has your message, the line says that the agent is replying,
until its first text or tool row. The first message can take longer than later
messages. The composer stays available while you wait.

On Slack, GitHub, and WhatsApp, Druks reacts with 👀 to your message when
delivery starts, before the sandbox is ready. On Slack, the line "is working…"
then shows under the thread, or under your message in a direct message, while the
agent works. It names the agent, or the Slack app in a conversation with the Bot,
and goes away when the turn ends. A paused conversation gets neither.

## Send, stop, and send again

You can send a message while the agent replies. Druks saves the message and
shows **Queued** until its turn. A conversation processes one turn at a time.
In the web chat, a turn consists of one message and its reply. In Slack, GitHub,
and WhatsApp, a turn takes every pending message of the conversation.

**Stop** appears beside **Send** during Connecting and while a turn runs.
It cancels only that message, not the conversation. Other queued messages
go next. Sandbox startup continues. The next message reuses the sandbox.
Otherwise, the sandbox expires with its lease.

A cancelled turn shows **Cancelled**. Druks keeps the text that the agent
already sent. **Send again** saves a new message with the same text and file.

If a turn dies, Druks shows **Interrupted**. Druks keeps the text and the tool calls
that the agent already sent, and the Chat page shows them after a reload. Slack,
GitHub, and WhatsApp do not get that text. When the provider refused its key or
sign-in, or hit its usage or rate limit, an operator also reads that cause and a link to
**Settings → Providers**. Druks never sends that turn again by itself. **Send again** saves a new message with the same text and file. Such a
message can cause the agent to do an external action again.

Druks tries a delivery up to five times. It stops at the first attempt when a
person must change the Chat agent's settings or provider credentials. When the
delivery fails, the pending messages show **Failed**. Druks saves a reply that
says why, and the Chat page shows that reason below the message. Druks never sends
the messages again by itself. **Send again** saves a new message with the same
text and file. A turn that the agent already runs ends as **Interrupted**,
because nothing follows it after the failed delivery. Druks keeps the text that
arrived before then. If the sandbox still runs, Druks does not save the rest of
that reply, and the next message stops that turn. In a Slack, GitHub, or WhatsApp
conversation, Druks also sends the reason to the channel. Druks does not save the
reason in a paused conversation, or after someone removes its connection. When a
person must change a setting or credential, the reason names it, except in a Bot's
conversation. When the provider is not connected, the reason also gives the link to
**Settings → Providers** when `urls.endpoint` is set. Connect the provider first.
For any other failure, send the message again to retry.

A browser connection loss does not send the message again. The page connects
again and reads the saved messages and available live events.

## Read replies and tool calls

Agent text streams into the conversation. A tool row shows its ACP title and status.
Select the row to read its input and output. Tool rows have no timestamps. Saved replies
keep their tool details and their position between text segments.

Slack, GitHub, and WhatsApp get the text after the agent's last tool call. The text
before it holds the agent's notes. Only the Chat page shows them.

When the agent writes nothing after its last tool call, Druks asks it once for the
answer in an internal message. When that turn ends without text too, the channel gets
"The reply is unavailable. Send the message again to retry." A turn that asks a
[question](#questions) or shows [blocks](#blocks) has an answer, even with no text.

An agent plan shows the newest plan in full. A plan update replaces the
previous list. Tool updates instead change only the fields that the adapter
sends. Completed replies retain text, tool calls, and blocks, not the live plan.

A run that the conversation started can report its status: see
[Report status](writing-an-app.md#report-status). The page shows the status as a
message of its own and draws its blocks as an app page draws them. Druks does not
record which message started the run. The page places the status by time: after
each turn that started at or before the run. In a chat that Druks made for a
workflow, the status is below the first message. Each report replaces the status. The
page adds no message. While the run waits, and after it ends, the status also shows
where the run stands, for example "Failed.". The status stays after the run ends. A
retry of the run keeps the status and its place. The page reads the statuses again
every two seconds. The status follows the run with no reload. A link to an app page
in the blocks opens that page of the run's app. When no installed app declares the
run's workflow, such a link shows as text.

While a run that the conversation started is active and shows no status, the page
shows one line for it below the messages. The line names the workflow and its
subject. It says what the run does now. The run is queued, waits for an answer, or
runs a step, such as an agent call or a wait for CI. The page reads the runs again
every two seconds. The line changes with the run. It goes away when the run
ends. Only the Chat page shows it.

A chat opens at its end. When the newest message and its reply do not fit the
page, the chat opens at their start. The page stays at the bottom while text
arrives. Scroll up to read earlier messages. **Latest message** returns to the
newest message.

## Start a workflow from a chat

Nothing starts on the agent's word alone. When the agent chooses a workflow, Druks asks
you first. The question gives the name of the workflow and the values that the agent
chose. Select **Start**, or reply `yes` or `start`. In WhatsApp, the reply ends with
**Reply yes to start.** in place of the buttons. **Not now** or any other message starts
nothing and goes to the agent.

Only you can confirm, and only with a message that comes right after the question. When
another message comes between them, Druks starts nothing and your answer goes to the
agent. When the agent chooses several workflows in one turn, one question lists them all
and one answer starts them all. One question holds ten at most.

Druks also asks before the agent makes or changes a [schedule](#schedules). At each due
time, the schedule then runs with no question. On GitHub, where you tag the Bot to ask,
the agent starts a workflow at once. Ask in words there: a comment takes no `!` command.

To start a workflow yourself, write `!`, its name, and a value for each required input, in
their order. Put a value that has spaces in quotes:

- A Workflow file: `!release-druks-app acme/web`
- A workflow of an App file: `!vendor_review.research_vendor acme`
- A tool of a Python app: `!software_factory.review acme/api 12` or
  `!software_factory.start ENG-831 acme/api`

The command starts at once. When the tool starts a workflow, Druks says that the workflow
started and gives a link to it. For any other tool, Druks says the command is done. When a value is missing or
wrong, Druks shows how to write the command. A name that Druks does not know, or that you
or the agent cannot use, goes to the agent as text.

Phone calls and an app's public Bot never ask.

A workflow that no chat started gets a chat too, when it has a saved agent and
outputs: an event, a schedule, a change of a row or a page started it. Druks makes
a conversation with that agent for the account of the workflow. Its first message
gives the title of the workflow, what the workflow is about, and a link to its
page. A workflow on a row is about the key of that row. Each other workflow is
about its inputs: the message gives the label and the value of each input whose
value fits on one line of 80 characters. It gives no list, no value with fields,
no file and no sign-in. Below that message, one [status](writing-an-app.md#report-status)
lists the steps of the workflow: which ones are finished or skipped, which one runs,
and which ones are not reached. Druks edits the status before each step, after
the last one, and when the workflow waits or ends. The workflow then reports there as a workflow
that a chat started, and the agent tells you the result. Answer there to ask the
agent about it. A workflow that a `uses` step started gets no chat, because the
step takes its outputs.

When Slack is connected and you signed in to Slack, the first message goes where
your [notifications](configuration.md#notifications) go: your notification
channel, or else your direct message with the bot. The thread under that message
is the conversation, and each start of the workflow gets its own thread. In each
other case, the conversation is a web chat. There, a notification tells you of
the result, with a link to the chat. A question, a failure and a wait for quota
keep their notifications.

Such a conversation stays out of the list of
[conversations](#find-and-pin-conversations) until you write in it. A web chat
opens from its address, from the link in the notification, from
**Open the chat** on a question of the workflow in the [Inbox](concepts.md#inbox),
and from **Older chats** on [the agent page](#the-agent-page).
Opening the chat does not put it in the list. After you send a message there, the
list shows it as each other conversation. A Slack thread enters the list when you
write in the thread. A question of a workflow in a Slack thread has no
**Open the chat**, because you already talk to the agent in the thread. A chat
that you started stays in the list when a workflow reports in it.

## Questions

The agent can ask you a question with two to four short choices, or with a
[form](#forms) of fields. Each choice has a label. It can also have a description of
one line that says what the choice means. The agent calls `chat_ask` during its turn.
The call returns at once. The agent does not wait for your answer. `chat_ask` is a tool of
the Druks toolkit. The agent of an operator has it, on the web and on each
channel. The agents of a public WhatsApp number do not have `chat_ask`.

When the turn ends, Druks sends the question after the agent's reply:

- In the web chat, the question shows at the end of the reply, after its text and its
  blocks. Each choice is a numbered row with its description. The last row is
  **Other**, where you write an answer of your own. A form shows an input for each
  field and one **Submit** button. The question stays out of the reply's text.
- In Slack and Microsoft Teams, one message holds the reply, the question,
  and a button for each choice. A button shows only the label of its choice.
  A form has an input for each field and a **Submit** button. Druks cuts the
  end of a reply that is too long for one message. The question, the buttons,
  and the inputs stay whole.
- In WhatsApp and GitHub, the reply ends with the question. Its choices, each with
  its description, or its fields follow as a numbered list, with the options of a
  field below the field. Answer with a number or in your own words. The agent reads
  your message as your answer.

In the web chat, select a row to answer with the label of its choice. Click the row,
or press its number. You can also move between the rows with the up and down arrow
keys, then press Enter. To answer in your own words, write in **Other** and press
Enter, or write your answer in the message field. Your answer is your next message, as
if you wrote it in the message field. It starts the agent's next turn. The keys work
while the focus is in the question. A question takes the focus when it shows, unless
you are writing in the message field.

The agent reads one message in each turn. Your answer is your next message after the
one that started the turn. You can send it while the agent replies. It then waits as
**Queued**. The reply then shows the question with your answer in place of the rows.
A message that Druks writes for the agent answers nothing. The page finds the answer in
the saved messages. A reload shows the same answer.

In Slack and Teams, select a button to send your choice as your next message.
Your name and choice replace the buttons. Only you can answer your question.
You can also write an answer. When your message reaches the agent, Druks
takes the buttons off each open question of the conversation. The message of each
question then says that the question is closed. When you write while the agent
asks, your message can close the question before Druks posts it. Druks then posts
the reply and the question with no buttons. The message says that the question is
closed.

A turn that you stop asks nothing. Neither does a turn of a paused conversation.

### Forms

The agent asks with a form when it needs several answers, or an answer in your own
words. It writes the fields as one Python list of `druks.ui` field calls, as app
pages do:

```python
[TextField(name="title", label="Title"), SelectField(name="where", label="Where", options=[Option("Staging", value="staging")])]
```

A form takes `TextField`, `TextAreaField`, `NumberField`, `SelectField`,
`MultiSelectField`, `RadioField`, and `CheckboxField`, by their bare names or with
the `ui.` prefix. Each argument has the name that `druks.ui` gives it, such as
`help_text`. Only the label of an `Option` goes without its name. Druks reads the
list with Python's `ast` module and runs no code. It takes only literals, lists,
and these calls. Pydantic checks each field. A form takes no `SecretField`,
because the chat would keep the secret. It takes no `UploadField` or
`MultiUploadField`. In Slack and Teams, Druks refuses a form that the channel
cannot show in one message. For example, Slack takes up to 48 fields. Neither
channel takes a text area with `is_list`. The agent gets the reason in the same turn.

In Slack and Teams, fill in the inputs and select **Submit**. Druks checks your
answers. A required field needs an answer. A number must meet the minimum,
maximum, and step of its field. A choice takes one of its options. When an answer
does not fit, only you see why. The form stays open for you to correct it.
Your answers reach the agent as your next message, with one line for each field:
its label, then your answer. A checkbox reads Yes or No. A field that you
leave empty reads (no answer). The message then shows your answers in place of
the inputs. Only the person of the conversation can submit the form. When you
write an answer instead, the form closes as a question with buttons does.

In the web chat, fill in the inputs and select **Submit**. A required field needs
an answer. A required checkbox needs a check. The browser checks the inputs
first. It shows its own message at an empty required input, and at a required
checkbox that is not checked. It also shows one at a number outside its minimum,
its maximum, or its step. The page then checks the answers that the browser lets
through, such as text of only spaces or a multi-select with no option checked. It
says what is wrong under the field. In both cases, the page sends nothing. Druks
does not check the answers again. They go as an ordinary message, with the same
lines as in Slack and Teams. The reply then shows your answers in place of the inputs.
When the page cannot send the message, the inputs keep your answers. You can
select **Submit** again.

## Blocks

The agent can show blocks in its reply, such as a chart, an image, a table, or a grid
of facts. It calls `chat_show` during its turn. It gives the blocks as one Python
list of `druks.ui` block calls, as app pages write them:

```python
[Chart(kind="bar", title="Builds this week", categories=["Mon", "Tue"], series=[ChartSeries(label="Builds", points=[4, 7])])]
```

The agent writes each block and each part of a block with its bare name or with the
`ui.` prefix. The parts are classes such as `Fact`, `Metric`, `ChartSeries`,
`TableRow`, and `StatusValue`. Some classes take their first arguments without a name,
in order, as in `Fact("Owner", "Ana")`. The agent gives every other argument by its
`druks.ui` name. A fact, a metric, and a table cell take a string or a number as their
value.

Druks reads the list with Python's `ast` module and runs no code. It takes only
literals, lists, and these calls. It checks each block as it checks the blocks of an
app page. A reply runs no operation and does not change after Druks sends it.
Druks refuses a `Form`, an `Action`, and `GateControls` at every depth, such as an
action in a `ControlsValue`.
Druks also refuses `SubjectStatus`, because a chat has no status to show. It refuses
the `subject=`, `page=`, and `follows=` arguments too. It refuses an `Image` whose
`url` is not an `http` or `https` address or the address of a Druks file, such as
`/api/files/<id>`. The person's browser or channel loads the image, so it cannot
open a path in the agent's sandbox, such as `file:///home/druks/work/chart.png`. The agent gets the reason in the
same turn and can call `chat_show` again. A second call that Druks accepts replaces the
blocks of the first. Like `chat_ask`, `chat_show` is a tool of the Druks toolkit.

When the turn ends, Druks sends the blocks after the agent's text:

- In Slack, the text and the blocks come in one message. Slack draws them as it draws
  the blocks of an approval: see [Approvals in Slack](druks-ui.md#approvals-in-slack).
  Facts and metrics show as Slack's own fields. A table shows as a data table. A
  divider shows as a divider. A link shows as a button. A chart shows as a Slack
  chart. Progress steps and a timeline show as a plan of tasks. An image with a
  public address shows as an image. So does each such image of a gallery. A card
  shows as a card, and a list of cards as a row of cards. A section with a title
  shows as a group under its title. Columns show side by side. Any other block,
  and a block past a limit of Slack, shows as its
  [text form](druks-ui.md#text-forms). Druks cuts the end of a reply that is too long
  for one message. When Slack refuses the blocks, Druks sends their text form in
  their place.
- In Teams, an [Adaptive Card](druks-ui.md#adaptive-cards-in-microsoft-teams)
  shows the reply and the blocks. If the card is too large or Teams refuses it,
  Druks sends the text form.
- In the web chat, the Chat page draws the blocks after the reply's text when the
  turn ends. It draws them as an app page does. While the reply streams, the page
  shows no blocks. When the page cannot draw a block, it shows the block's
  [text form](druks-ui.md#text-forms) instead. It still shows the text and draws the
  other blocks. The Chat page also draws the blocks of replies in Slack and Teams.
- In WhatsApp and GitHub, the reply ends with the text form of the blocks.

In Slack and Teams, Druks can show an image from a Druks file when the account
of the conversation can open the file. Everyone who can read the message can see
that image. Druks sends a link to a screenshot of a browser recording because only
some people can see the recording.

A turn can show blocks and ask a question. In Slack and Teams, one message
holds the text, the blocks, the question, and its buttons or inputs. The
question and its controls stay whole when Druks cuts the text or the channel
refuses the blocks. An answer replaces the controls. In the web chat, the
question follows the blocks. In WhatsApp and GitHub, the numbered question
follows the text form of the blocks. A turn that you stop shows no blocks.

## Agent access

The agent uses the installation's `/mcp` endpoint as the conversation's owner.
An operator's Chat key permits every tool of the Druks toolkit: the routes tagged
`agent`. Builds keep a separate key with their restricted tool list. A key with a
tool list lists and calls only those tools. The agents of a public WhatsApp number
have such keys: see [WhatsApp](#whatsapp).

An operator's agent also reaches every MCP server that is on in **Settings → MCP**,
with the same credentials as a workflow agent. Chat leaves out a server that
cannot authenticate for you, such as an OAuth server that you did not connect. The
agent of a public number reaches only the Druks server. When you enable, disable, or
connect a server, the next turn gets a new sandbox.

An operator's sandbox also holds their own sign-in at each service that names a
host. The command line acts as that person. With a GitHub sign-in, git and
`gh` act as you. Your name is on the issues and comments. The token permits
only what both you and the App can do. Druks refreshes the token before it
expires. Before each turn, Druks makes the App's bot user the author of the
sandbox's commits. Druks asks GitHub for the bot's user id once and keeps it. If
GitHub does not answer, the turn runs without that author or the co-author line.
The next turn asks again. A commit in a repo that the agent clones or
creates afterwards gets a `Co-Authored-By` line for your GitHub user. A repo with
its own hooks directory, as husky sets, gets no such line. Without a sign-in the
sandbox has no access to that service: see
[GitHub](#github). With a Gmail sign-in, a command that calls
`gmail.googleapis.com` reads and writes your mail with each scope that the
sign-in grants. The agent's prompt names each MCP server and sign-in it holds,
and tells it where you connect a missing one. A Bot's sandbox never holds a sign-in.
The Bot of an operator reaches all of these. A saved agent reaches only the MCP
servers and the sign-ins at the services that it lists. A server that it does not
list never stops its turn or its task.
A build still acts as the App: see [GitHub](configuration.md#github).

The agent can change Druks through those tools. Druks asks you before
[a workflow starts](#start-a-workflow-from-a-chat) and before the agent makes or changes
a schedule. Every other tool acts with no question. Claude runs in bypass mode and cannot
call `AskUserQuestion`, `CronCreate`, `CronDelete`, `CronList`, `Monitor`, or
`ScheduleWakeup`.
Codex runs in full-access mode for an operator. For a Bot it runs in read-only
mode without shell, web, or image tools. OpenCode runs its default agent with
every permission allowed for an operator. For a Bot it runs an agent that
denies the file, shell, and web tools, and subagents: a subagent would run with
every tool.

A run that the agent starts with a tool records its conversation. When the run
parks with a question, Druks adds an internal message with the request to that
conversation. In an operator's conversation, the message also holds the address
of the run's page, when the installation has an endpoint. The agent gives you that
address and a short summary of the run's artifact, which it reads with `get_gate`.
On a WhatsApp number with an admin, the admin answers instead: see
[Confirmation](#confirmation). A question that names an
[approver](writing-an-app.md#wait-for-input) asks the approver instead, on any
source. The conversation gets no buttons, because only the approver can answer.
In an operator's conversation, the message holds the request and the name of the
approver. The agent tells you. A conversation that a bot or bot admin account
owns reads only that the run waits for a review. A chat on a public WhatsApp
number and a call are such conversations. A conversation of the approver's own
account is the exception. Druks asks there, as it does for a question with no
approver. The request is the ask as JSON, as
`get_gate` gives it. A review's context is text, or the JSON of its
[blocks](writing-an-app.md#wait-for-input). Druks reads each subject status in the
blocks when it writes the message. In Slack and Teams, you also get the
question of a run that waits for an answer in the dashboard. You do not get a question
that names another account as its approver. The question that you get comes in the
thread or private chat, with a button for each choice. Only the person who started the
run can click them. The question with its buttons is the only message that you get
about it. Druks keeps the internal message for the agent's next turn, such as the
turn of your next message there, and starts no turn for it. The agent then knows
that the run waits and what it waits for.

Each question has a menu of options or a box for your own words. If the run
takes a note, a last box holds it. Select a button to send your answers and
note. An `ask` step shows one question at a time. **Back** and **Next**
keep your answers. **Continue** sends them. An answer on the dashboard
removes the buttons from the chat. The agent does not ask for the answers.

When the run waits for the provider's usage limit to reset, Druks posts a
line. It gives the day and time the run continues, in the installation's
timezone. Druks posts the line again when that time changes.
The agent shares the run's login. Its own turn fails
on the same limit. When the run continues, Druks adds an internal message that
says so. When the run fails, Druks adds an internal message with the failure to that
conversation. When someone cancels the run, Druks adds an internal message with the
reason. A cancel that the agent of the same conversation made adds none, because
the agent already told you.
When the run ends, Druks adds an internal message with its result, whether or
not the run waited for an answer. When a run returns nothing, Druks adds a message
that says the run ended. A review that posts itself is such a run. The agent then
tells you in its own words.
When the agent no longer answers you, Druks posts a line itself. The line takes the
place of an internal message that starts a turn. No agent turn runs. The line says what
happened to the run and why the agent does not tell you. It links to the run
when `urls.endpoint` is set.
In a Slack conversation, a workflow that reports its status keeps that status in
one message of the thread or direct message. Druks edits it as the work goes
on. See [Report status](writing-an-app.md#report-status). The Chat page shows the
status in the conversation, whatever its channel: see
[Read replies and tool calls](#read-replies-and-tool-calls).

The sandbox receives credential placeholders. The Drukbox proxy exchanges them for real
credentials. See
[public URLs and access control](configuration.md#public-urls-and-access-control) for
the MCP address and edge requirements.

## Execution and recovery

Each account has one leased sandbox for its conversations with the Bot. It also has
one for each agent that it talks to, and one for each draft that it tests. Start over
reuses the draft's sandbox. These sandboxes are separate. When a sandbox's
credentials change, the next turn gets a new sandbox. The old sandbox finishes
the turns that still run in it. Druks releases it when the last one ends, or at
once when none runs. A detached bridge runs in the sandbox and starts one ACP
adapter per conversation. Druks opens an SSH channel only when it communicates
with the bridge.

Postgres stores conversations and messages. A reply links to the message it
answers. It keeps the tool calls that it made, the harness that wrote it, and its
question. The web chat draws the question of a web conversation only.
Replies on the web, in Slack, and in Teams keep their blocks. The tools card
of a reply comes from the `chat_connect` call that the reply keeps among its
tool calls. Druks stores nothing else for the card. Your messages have seven durable
states: `pending`, `deferred`, `delivered`, `replied`, `interrupted`,
`cancelled`, and `failed`. A `delivered` message is the one the agent is
answering. A `deferred` message is an internal message that waits for the
agent's next turn and starts none. Redis stores the delivery locks, the sandbox
of each running turn, the read positions, the live events, the question and the
blocks of the running turn, and the count of a reply's pieces that its channel took.
The bridge determines whether a turn runs.

Delivery and Stop each use a conditional Postgres update from `pending`.
Delivery changes the state to `delivered` just before the prompt request. Stop
changes the state to `cancelled`. The first update wins. Delivery never sends
a message that Stop cancelled while pending. Delivery changes a `deferred`
message to `delivered` only after it won the update of a `pending` message in
the same turn. When Stop cancels every pending message first, Druks sends no
prompt. The `deferred` message waits for the next turn.

After delivery wins, Stop sends ACP `session/cancel` through the bridge.
The bridge matches the message ID. A delayed Stop cannot cancel the next
turn. Druks saves the partial reply and marks the message `cancelled`.

The bridge records the message ID when it accepts a prompt. When a delivery
fails, the next delivery asks the bridge for that ID. If the bridge holds the
message, Druks follows the turn. If the bridge is idle with another ID, the
prompt never arrived. Druks sends the message again. The bridge refuses a
prompt for an ID it already accepted. A turn never runs twice.

The bridge numbers the current turn's events and writes them to disk. Druks reads the
events after its last position and streams them only to the owner's open pages. After a
completed turn, Druks saves the adapter's session files as a Druks file. The next saved
archive replaces the previous archive. Only the people who can see a chat can open its
files: this archive and the files that people send. A conversation that moves to
another harness starts a fresh agent session and keeps its messages.

Before each turn, the bridge compares the conversation's harness, instructions
and MCP servers with the ones its adapter opened with. When the instructions or
MCP servers differ, it starts a new adapter and loads the same agent session.
When the harness differs, it starts the new harness's adapter with a fresh
agent session. A deployed prompt change or a
newly connected MCP server thus reaches the next message. The history
stays. A model or effort change applies to the live adapter. Each Druks release
carries its own bridge program. A bridge of an older release exits once no turn
runs in it. The next turn starts the current one.

### Druks restarts

The agent keeps its process in the sandbox. Each delivery is a DBOS workflow.
When Druks starts again, DBOS runs an interrupted delivery again. It follows
the turn from the last read position and saves the reply.

### A channel refuses the reply

Druks saves a channel's reply and queues its send in one transaction. This also
applies to the notice that a turn stopped. When Slack, Teams, WhatsApp, or GitHub
refuses the send, the send runs again, up to five attempts. The turn does not run
again. A long reply goes out in pieces, and a send that runs again skips the pieces
that the channel took. A message that the channel took without a confirmation is
sent again, so the person can get it twice. After the last attempt, the reply is
only in the web chat. When a person takes the chat over before the send, Druks
does not send the reply.

### The bridge or sandbox dies mid-turn

When Druks next reaches the bridge, it finds the turn gone and marks it
`interrupted`.
Druks does not resend it. The latest saved session archive contains only
the session files from the last completed turn.

### The sandbox is idle

Nothing renews an idle sandbox. It expires with its lease. The next message
gets a new sandbox and reloads the saved session files. Each turn renews the
sandbox lease and its identity expiry. The lease is 270 minutes.

### The saved session cannot load

When the adapter cannot load the saved session and the sandbox holds none of
that session's files, the bridge forgets the session and the attempt fails,
whatever error the adapter gives. The delivery tries again. The next attempt
restores the saved session files, or opens a new session when the
conversation has none. A load that fails while a file of the session is in
the sandbox fails the attempt and keeps the session.

## Reminders

A reminder sends a message in a conversation once, or again on a cron. Ask the
agent for one in plain words. It calls `chat_create_reminder` with exactly
one of these:

| Field | Sends | Example |
| --- | --- | --- |
| `delay_seconds` | Once, that many seconds after Druks saves the reminder | `300` for "in 5 minutes" |
| `send_at` | Once, at that time. A time with no offset is local. | `2026-10-20T09:00` |
| `cron` | Again and again, in local time | `0 9 * * 1` for Mondays at 9 |

Local time is the timezone of the person's account. The chats of a number's bot and
bot admin accounts use the installation timezone, because those accounts never sign in
to choose one.
Each turn opens with the current time and that timezone, so that the agent never
guesses them. When the person changes the timezone in **Settings → Preferences**, a
reminder on a cron moves with it. Without `conversation_id`, the reminder sends in the
chat that asked for it. The answer gives `nextSendAt` in local time. The agent tells
the person that time.

Druks checks for due reminders every minute. A reminder sends up to a minute
after its time. It sends the words as written, as the agent's message, and runs no
turn. The message goes through the conversation's channel. It reaches WhatsApp,
Slack, or the web page. A reminder sends once for each due time. When Druks was
down at that time, it sends once on the next check and then waits for the next
due time.

| Caller | Where their reminders go |
| --- | --- |
| An operator | The operator's own conversations |
| A public number's admin | The direct chats of everyone who wrote to the number, and the groups that the admin turned on |
| Anyone else who writes to a public number | Nowhere. They get no reminder tools. |

On a public number, a person gets a reminder in their own chat only after they
wrote to the number. Druks never starts a chat there. On a private number,
the operator's agent can start one with `chat_start_conversation`. It takes the
person's phone number and name. The chat is the operator's own. Their
reminders reach it. WAHA confirms that the number is on WhatsApp. Druks sends
nothing until a reminder does. The person's replies reach no agent.

`chat_list_conversations` lists where the caller can send. `chat_list_reminders`
lists the caller's reminders with each one's cron and next time.
`chat_cancel_reminder` stops a reminder. What it already sent stays in the
conversation. The Schedules page lists your reminders. There you change the time of
a reminder or delete it.

## Schedules

Select **New schedule** on an agent's page or on **Schedules**. On **Schedules**,
select the agent first. Give the task, time, and days. To run it for several
items, enter each item and press Enter or a comma. You can also paste one item
per line. Select **Report in** to choose a Slack channel if you have one.
For **Chat**, Druks uses your current web chat with the agent. If you have none,
Druks creates an empty one. The schedule keeps this chat when you start a new one.

You can also ask in a chat. Say "check releases of acme/api every morning".
The agent calls `create_schedule`, and Druks shows you the schedule to
[confirm](#start-a-workflow-from-a-chat). Say "do the same for acme/web" to add an
item to that schedule. The schedule belongs to you. Its runs report in the
chat where you asked, or at the top of a Slack channel.

| Field | What it holds | Example |
| --- | --- | --- |
| `tool` | The name of one of the agent's tools | `software_factory_review` |
| `arguments` | Arguments common to all calls | `{"prNumber": 7}` |
| `for_each` | One item for each call: the arguments that differ | `[{"repo": "acme/api"}, {"repo": "acme/web"}]` |
| `cron` | When to call, in local time | `0 9 * * *` |
| `room` | A Slack channel where the runs report. Without it, the chat that asked | `#eng` |

Each item overrides the common arguments for one call. With no list, Druks
calls the tool once with the common arguments. Give at most 100 different items.
When you save, Druks checks the tool, the five fields of the cron, and the
argument names of each call. Each call must have all the required arguments.
Local time is the timezone of the person's account, as for reminders. When the
person changes that timezone in **Settings → Preferences**, the schedule moves
with it. The agent converts a time that the person gives in another timezone, such
as "14:30 Indian time", to local time. The schedule to confirm shows its next
time with the local timezone, such as `Friday 18 December, 09:00 (UTC)`.

Each schedule has its own DBOS schedule. At each due time, Druks makes each
call itself. It calls as the owner, from the conversation, with the tools of the
conversation's agent. The call goes through the same checks as in the chat: the
owner's app check, the tool's input check, and the route's own checks. A run that the
call starts reports to the conversation, the same as a run that the chat started. When
that run fails, Druks also sends the owner a notification, because nobody reads the
chat at a due time. A `chat_run_task` run whose agent has nothing to report posts
nothing, in the chat or in the room. The words of the task decide: for "if payments
fail, open an issue", a run where no payment failed posts nothing. "Get the price
every 2 hours" posts each price. The run still shows among the schedule's results
with its summary. A retry of a failed run always posts its result. When the tool
refuses the call, Druks skips it. The agent tells the person why in the
conversation. When the agent no longer answers the schedule's owner, Druks skips
the call and tells the person itself. No agent
turn runs in that case. Each notice names the skipped item if there is one.
Druks continues with the other items. If it skipped any call, DBOS records
the due time as failed after the last item. The schedule continues.

On replay, Druks reuses the list and the results of completed steps. An
interrupted call can run again. Druks does not call a due time that passes
while it is down.

Say "post the brief in #eng every morning" to get the reports in a Slack
channel. The agent gives the channel to `create_schedule` as `room`. Druks
refuses when you or the bot are not members of the channel, or when your Slack
account is not connected. The agent tells you why. Druks keeps one internal
conversation for the channel: see [Rooms](#rooms). Each report starts the
agent's turn there. The agent's reply is a new message in the channel. A
failed run and a question of a run show there too. The chat where you asked
hears nothing. To report in another place, stop the schedule and make a new one.

`list_schedules` lists the caller's schedules with each one's tool, arguments,
`for_each`, cron, and whether it is enabled. Only an enabled schedule has a next time.
`change_schedule` replaces the tool, arguments, list, and cron. Give the full
`for_each` list, or `[]` for no list. A paused schedule stays paused.
`stop_schedule` stops the schedule. The runs its calls already started go on. An admin can also stop another person's schedule.

An agent's page lists the schedules that report in the agent's conversations.
You see schedules for tools that you can use. Each shows when it runs, where
it reports, and who set it if someone else did. A different timezone and
**Paused** appear when they apply. Everyone who can open the page can read
the task and its items. For other tools, only the owner can see the arguments
and items.

Each item shows the latest result or state that you can see, in one line. A task
shows its summary. Another run shows the first line of its text. Select the item
to read earlier results. Select a time to open the run. Only the owner sees
why a call did not start. **Add another** adds an item to your task list.
Select the task or tool name to open the schedule. Only the owner can change
the calls and time. The owner and admins can pause, resume, or delete it.
Deletion removes the schedule from all lists. Runs that already started continue.

**Schedules** lists your own schedules with their next times and the number
of items in each list. The same window lets you change a schedule on either page.

## Tasks

Some asks fit no tool, such as "get the price from this site every 2 hours".
For these, the agent calls `chat_run_task` with the task in words. The
tool starts a `chat.run_task` run in a fresh sandbox. Like every run, it shows
on the run page with its cost. Only the person that the run belongs to can open the
task of a private agent or of a preview.

In the sandbox, the conversation's agent does the
task with its instructions and its model, on its billing, and with only its
picked skills and its listed services. The sandbox holds the sign-ins of the person
that the run belongs to: the person in the chat, or the person who made the schedule.
The task's prompt names each listed service and says whether that person connected it.
In a chat without an agent, the call uses the model that Settings gives the
`chat.run_task` instruction, and every enabled skill. The run
belongs to the person in the chat and reports the task with its answer, or its
failure, to the conversation. When the agent could not do the task, it gives the
reason, and the run fails with that reason. A run that a schedule starts posts
nothing when its agent has nothing to report: see [Schedules](#schedules).

The optional `item` tells the agent to do the task for that item only. The
result gives the task, the item, the answer, a summary of one sentence, and
`has_report`. To check two repositories each morning, the agent schedules one
task with two items.

```json
{
  "tool": "chat_run_task",
  "arguments": {"task": "Check for new releases."},
  "for_each": [{"item": "acme/api"}, {"item": "acme/web"}],
  "cron": "0 9 * * *"
}
```

## Browser

An agent in a chat can open a page in a browser. It opens pages, reads them,
runs JavaScript in them, and clicks. The agent gives only the address of the
page. When the person who asks has a Ready
[browser profile](configuration.md#browser-profiles) for the site of the page,
the page opens signed in as that person. The browser uses the person's own
profile for the site first, then the shared profile that an admin keeps. A page
of a site with no profile opens with nobody signed in. So does a page of a site
whose profile is not Ready.

The first time an agent wants a profile in a chat, the person allows it. The
agent's reply shows a card: "*Agent* wants to use your browser profile for
*site* in this chat." For a shared profile, the card says "the shared browser
profile". The card has two buttons:

- **Allow** and **Not now**, when the profile for the site is Ready. **Allow**
  allows the agent in this chat, and the agent goes on with the request. The
  person does not write again.
- **Sign in** and **Not now**, when no profile for the site is Ready and the
  agent asks for a sign-in. **Sign in** makes the person's own profile if they
  have none, and opens the sign-in window. When the person clicks **Save**
  there, Druks allows the agent in this chat, and the agent goes on with the
  request.

**Not now** sends "Not now" as the person's next message. Druks stores nothing,
and the agent can ask again the next time. A later message ends the buttons of
the card.

Only the web chat shows this permission card. In other channels, the agent answers
with a link to the same chat in the web chat, which shows the card. The person
answers the card there, and the agent goes on in the channel. With no
`urls.endpoint`, the agent has no link. It tells the person to open the chat in
Druks.

The permission is for one chat and one profile. Another chat asks again, also
when it has the same agent. The permission ends 30 days after the person gives
it. Then the agent asks again. A person who allowed an agent on a shared profile
and then makes a profile of their own allows the agent again. In **Browsers**,
each profile lists the chats that you allowed and the day that each permission
ends. **Remove** takes one back.

A browser holds the logins of one owner, so a chat has two browsers. The first
one has the login of each Ready profile of the person's own that the person
allowed in this chat. It also opens each page of a site with no profile. The
second one has the login of each Ready shared profile that the person allowed
in this chat, and a page of a site whose profile is a shared one opens there.
The first page that the agent opens in a browser starts it. Each browser opens
each public address, so the agent can follow a link from one site to another.
A link to a site whose login is in the other browser arrives with nobody signed
in. The agent then opens that page with `browser_navigate`. The other browser
tools act on the browser of the last page that `browser_navigate` opened. The
rules of the container of a browser block each private address of the network.
When `browser.proxy_scope` is `all`, the browser uses the
[egress proxy](configuration.md#egress-proxy). A browser stays open between
messages, so the agent finds the page as it left it. It closes 15 minutes after
its last use. When a browser crashes, the next page that the agent opens in it
starts a new one. A browser of a chat does not save its state back to a profile.

When the person clicks **Allow**, or signs in from a card, the open browser gets
that login. The next page of that site that the agent opens is signed in, and
the open pages of the other sites stay. A new sign-in to a profile that the
browser already holds reaches the browser in the same way.

A page of a site that has no profile for the person, their own or a shared
one, opens with nobody signed in. So does a page of a site whose
profile is Needs login or Stale. The answer of `browser_navigate` then tells the
agent that nobody is signed in to the profile. Such a page is a public page, or
a form that anyone can fill in. The agent needs no profile and no permission
for it, so the reply shows no card. When the request needs a
sign-in to such a site, the agent calls `browser_sign_in` with the address of
the page that it needs. The reply then shows the card with **Sign in** for the
site of that page.

**Read only** holds for each login by itself. The browser drops each request
that is not a GET to a domain of a login with **Read only** on, so a form on
that site does nothing. The domains of a login are the site of its profile and
each parent domain of that site that the login has a cookie for. The browser
does not drop a request to another site. The answer of `browser_navigate` tells the
agent that the profile for the site of the page is read only. The agent then
does not try an action that sends a request other than a GET. It tells the
person that the profile is read only. A page of a site whose own profile is not
read only can have a domain in common with a read-only login of the same
browser, as `docs.hub.example` has with a login for `mail.hub.example`. The
answer then names that login, and it tells the agent to say so when an action
does nothing.

A change of **Read only**, or the end of a permission, reaches the open browser
at the agent's next tool call. Druks closes the browser then. The next page that
the agent opens starts a new browser, with the profiles as they stand, or the
agent asks the person to allow it or to sign in.

When the agent finds that the site signed the profile out, it calls
`browser_sign_in` with the address of the page that it needs. The browser stays
open. On the person's own profile, the profile becomes Stale. The reply then
shows the card with **Sign in**. A shared profile does not change. The admins
get a notification, at most one a day for each profile until an admin signs in
to the profile again. Its link opens the login window of the profile. The agent
tells the person so. The person can also
make a profile of their own with **New profile**.

Only a signed-in person gets a browser: in the web chat, and in a channel where
the person linked their account. A Bot's account, a phone call, a schedule, a
reminder, and Try it get no browser.

[A browser profile does not work](troubleshooting.md#a-browser-profile-does-not-work)
explains the answers that ask the person to act.

### Browser recordings

Open **Browsers** and select **Recordings**. Choose **Watch** in a chat or a run
to see an open browser. You can stop the agent. You cannot control the browser.
For a browser without a screen, Druks shows the latest screenshot.

Druks makes one recording for each browser that an agent uses. The browser of a
chat opens more than one site, so its recording names no site. Each successful
browser tool call adds a step. Druks records the screen when the agent opens a page,
acts on it, or runs a script. Before an action, Druks scrolls to the element and moves
the mouse to it, so you can follow the agent. A long scroll stops after each screen, so
that a feed can load more. The player shows a ring where the agent clicked, and it
shortens the time when nothing moves.

Between two steps, Druks records the first 10 seconds. The screen recording of one
step is 60 seconds at most. Druks records nothing after the last step. The first page that
a browser opens gets only a screenshot. A browser without a
screen gets only a screenshot after each step. Druks does not record sign-in windows
or browsers that app code drives directly.

The steps omit typed text, scripts, and the query and fragment of an address. The
screen recordings omit the address bar. Screen recordings and screenshots can show
sensitive information on the page, such as text that the agent types in a field.

Only the person of a chat can see the recordings of the chat, because its
browser can hold each profile of that person. Only people who can see a run can
see its recordings. For a private profile, only its owner can see them, even if
an admin can see the run. A deleted chat hides its recordings. If Druks removes the run, only
the owner of a private profile can still see its recordings.

Druks deletes a recording 7 days after its last step. After the browser closes,
the chat owner, the profile owner, or an admin with access can delete it sooner.

## WhatsApp

WhatsApp is a source for Chat. A person writes to a linked number. Druks
saves the message in that person's conversation. The agent answers through its
MCP tools. Druks sends the reply back to WhatsApp. A workflow never sees a
message. Druks reaches WhatsApp through [WAHA](https://github.com/devlikeapro/waha),
an open source WhatsApp HTTP API. Connect WAHA first: see
[WhatsApp](configuration.md#whatsapp).

A number is public or private:

- **A public number**, such as an app's, answers anyone who writes after it
  [opens](#open-a-number). One person is the number's [admin](#admins).
- **A private number**, such as Chat's, answers only operators who paired their phone
  with it. Each operator talks to the Bot in a conversation of their own. It has no
  admin.

### Link a number

A linked number is a connection. Its owner account holds the WAHA session, the
session's key, and the webhook secret.

- **A public number.** In the app's settings, open **Channels** and select
  **Add number**. The tab shows only when the app declares a
  [Bot](writing-an-app.md#answer-whatsapp-with-a-bot). Druks creates a bot
  account and a bot admin account for the number. These accounts never sign in.
  The number starts [closed](#open-a-number).
- **A private number.** An admin opens **Chat Settings → Channels**, selects **Add
  number** and scans the QR code. To pair your phone, open **Settings → Phones**
  and select **Pair my phone** beside the number. The page lists the private
  Bots of the apps that you can use. Send the one-time code to that number from
  your own WhatsApp, or from the phone of the number to itself. You then talk to
  your agent at that number, under your account and with the whole Druks
  toolkit. If you use a second number, replies arrive as normal incoming
  messages. WAHA never sees your own chats. If you use the phone of the
  number itself, replies arrive in your chat with yourself. WhatsApp gives no
  sound for them. WAHA receives the chats of that phone. Several operators
  can share the number. Each operator pairs their own phone. Druks ignores every
  sender that has no paired phone. **Unpair my phone** removes your phones from
  the number. This number has no take-over.

Druks creates the WAHA session and its key, saves the connection, and then
writes the session's config. Scan the QR code from **Linked devices** in
WhatsApp on the phone, which shows the device as Druks. The number is live when
WAHA reports that the session works. When WhatsApp unlinks the device, the
number shows **Disconnected**. **Link again** takes a new scan on the same
connection. The connection keeps its chats, its admin, and its paired phones. Druks
refuses a number that another live connection holds. **Remove** deletes the WAHA
session and its key, and ends the pauses of the number's chats.
The connection and its chats stay as history. Each new link is a new
connection.

### Open a number

A new public number is closed: it answers only its admin and its test phones.
Add a test phone beside **Add admin**, with its country code, such as
`+41791234567`. Druks ignores a message from any other phone. It saves nothing,
starts no turn, and logs that it ignored the message. When the Bot is ready,
select **Open number**, and the number answers anyone. **Close number** closes
it again. Only a Druks admin can make these changes. A number that Druks linked
before numbers could close stays open.

### Who writes

Each person who writes to a number has one conversation. Druks sends each
message to a conversation by its sender:

| Sender | Owner | Prompt | Tools |
| --- | --- | --- | --- |
| An operator's paired phone, on a private number | The operator's account | The Bot's `prompt` | The whole Druks toolkit |
| The number's admin, on a public number | The number's bot admin account | Druks's admin prompt | The Bot's `admin_tools`, `get_gate`, `answer_gate`, `chat_resume_conversation`, the [reminder](#reminders) tools |
| A test phone, or anyone else after the number opens, on a public number | The number's bot account | The Bot's `prompt` | The Bot's `user_tools` and the [apps the agent's channel names](#apps-a-guest-can-use) |

The agents of a public number have no shell, file, or web tools. Their harness,
model, billing, effort, and timeout come from the Bot's row in the app's
**Settings → Bots**. A turn that runs past the timeout stops. Druks marks
it `interrupted`. A bot or bot admin account holds no credential of its own. The
turns and runs of the bot admin account bill the default account. The turns and
runs of the bot account use only API key billing, because strangers write under
it and a subscription belongs to one person.

To give a public agent a WhatsApp number, open **Channels** in the agent editor.
Select **Add channel**, then **WhatsApp**. Choose a **Number**. A number that
another agent has shows as taken. Each person that the number answers, except
its admin, talks to that agent. The chat reads the Bot's `prompt`, the
[apps a guest can use](#apps-a-guest-can-use), the agent's name, description,
and instructions, then the WhatsApp instructions. The agent's
skills, harness, and model take the place of the Bot's. A change to the agent
shows in its next reply. A person's chat with the agent is not their chat with
the Bot, so the agent does not read their earlier messages. A number has one
agent at most. To return the number to the Bot, select **Edit**, then **Remove
channel**, and save. A deleted agent also returns it.

All pending messages of a WhatsApp conversation go into one turn. Druks saves
media as a Druks file on its message. An image reaches the agent with its
message. Any other file except audio reaches it as a link to a copy in the
sandbox. An operator's agent opens the copy with its tools. A number's bot
agents have no file tools. They see the link and the file's name. A shared
contact card reaches the agent as one line of text with the person's name and
phone numbers. An operator can share a card to name a person for
`chat_start_conversation` or a reminder, and type no number. Druks
drops a repeated message by its WhatsApp ID. Druks writes to a person to answer
them, one reply for each turn, or to send a reminder. It never sends in bulk.
Before it sends a reply, Druks takes a new message ID from WAHA and
records it. WAHA's copy of the sent message then carries a known ID, even when
the copy arrives before the send returns.

A voice note becomes text before its turn. Druks sends the audio to the
[Speech To Text card](configuration.md#speech-to-text) and saves the words on
the message. The agent reads them under what the person typed, marked as a
voice note, and answers in text. Nothing goes to the person before the reply.
When Druks cannot transcribe a note, when no card is connected, or when the
note is over 25 MiB, the agent gets an internal message. It then tells
the person in one line to write instead. The web page shows the typed text, the
words, and a link to the audio.

Druks also adds **internal messages** to a conversation. Each one comes from a
fixed template. An internal message starts a turn like every other message, unless it
waits for the agent's next turn: see [Agent access](#agent-access). It never
goes to WhatsApp. In the web chat, Slack, GitHub, and WhatsApp, what a person writes
reaches the agent between two markers with a nonce that Druks makes for each turn.

### Groups

Add a linked number to a WhatsApp group as you add any contact. On a private
number, such as Chat's, only a paired phone reaches an agent in a group. Its tag
or reply opens that operator's own conversation for the group. The reply goes to
the group. Druks drops every other group message, the tags of people who are
not paired included.

On a public number, the group reaches no agent until the number's admin
tags the number there. That tag turns the group on and opens the admin's
conversation for it. After that, a message reaches the Bot when it tags the
number or replies to one of the number's messages. A [closed](#open-a-number)
number also drops the tags of everyone except its admin and its test phones.
Druks drops every other group message, saves nothing of it, and starts no turn.
As in a
[Slack room](#rooms), each person who writes to the Bot gets their own
conversation, with the group as its thread. The admin writes
under the bot admin account. Everyone else writes under the bot account. The reply
goes to the group. Everyone in the group reads it. Druks removes the
number's tag from the text before the agent reads it. It gives each
conversation in the group the group's name as its title.

A tag decides when the agent answers, not what it sees. In a group, every agent
gets `chat_read_thread`. Its prompt tells the agent to call this tool first.
The tool returns the group's newest 200 messages from WAHA's store, oldest first.
Each has its author's id and name. It also says whether this agent wrote it, and
whether the person that the agent answers wrote it. The prompt also says that
only the message that reached the agent is an instruction.

WhatsApp can name a group member by a LID instead of a phone number. Druks asks
WAHA for the member's phone number, so that it knows a paired phone or the admin by
either name. A message that the number's phone sends in a group pauses nothing.
Druks drops it.

Druks turns on the session's message store when it links a number, so that WAHA
keeps the group history. A number linked before Druks read groups ignores them
until you remove it and add it again.

### Admins

Each public number has an admin from the moment it links: the person who holds
its phone. They talk to the admin's agent in the phone's chat with itself, **Message
yourself** in WhatsApp. WhatsApp does not ring for a message that an account sends
to itself. The phone shows Druks's questions in that chat without a sound. Druks
puts `[Druks] ` before each reply that it sends into a number's chat with itself.
Then you can tell the agent's replies from your own messages.

To get the questions on another phone, which rings, select **Add admin** on the
number. The button opens a one-time code that expires after 10 minutes. Druks then
sends the number's questions to the person who sends exactly that code from
their own WhatsApp. The admin's agent greets them. A number has one such
person. Both chats belong to the number's bot admin account, which never signs
in. The only text that Druks reads in a message is an open one-time code.

### Confirmation

A run records the conversation whose tool call started it. When such a run
parks with an in-app question, Druks adds an internal message to the admin's
conversation. The message holds the request, the person that it is about, the run ID,
and when the run started to wait. The admin's agent reads the question with
`get_gate`. Its artifact holds what the run made, such as a preview link. The
agent asks the admin, and answers with `answer_gate`. When two questions are
open, the run ID tells them apart.

Only the number's admin can answer a question that came from the number's
chats. The dashboard, `answer_gate`, and notification buttons all refuse
everyone else, operators included. A question that names an approver goes to the
approver instead of the admin. See [Agent access](#agent-access).

When a chat on the number starts a run, Druks reports the end of the run to that
chat. It does so for every [run that a chat starts](#agent-access). The Bot then
tells the person about a failure or a cancel in one short line. A failure gets no
error details and no retry.

### Taking over

A message that someone types on the number's phone pauses that chat. Druks
saves the typed text as an internal message. Messages that arrive during a pause
start no turn. They go into the chat's next turn. Druks tells the admin about the
pause. The pause ends when the phone stays quiet in that chat for 4 hours.
Each typed message starts the 4 hours again. To end it sooner, the admin tells
their agent, which calls `chat_resume_conversation`. The pause is a DBOS
workflow that the typed message names. A chat has at most one open pause.

## Slack

Slack is a source for Chat. You write to the Druks bot in a direct message, or
tag it in a room. The Bot answers there, under your account and with your whole
toolkit.
One Slack app serves every app in Druks. Connect the Slack card first: see
[Slack](configuration.md#slack). While the card is connected, an admin sees the
workspace, the bot, and their Slack account under **Chat Settings → Channels**.

### Link your account

Druks knows you by your Slack account. Open Slack under **Settings →
Connections** and select **Connect** beside **Your account**. Slack asks
you to sign in. Druks saves your Slack token under your
account, like a Gmail connection. Other apps can use that grant. **Disconnect**
revokes it. Druks refuses a Slack account from another workspace.

You have one Slack account in Druks. To change it, select **Use another account**
and sign in as the other Slack user. Druks then ends the old sign-in.

When you write to the bot before you connect, the bot answers with a private
link. Open it, sign in to Druks, and connect Slack. Druks then answers the
message you wrote. The link works for 10 minutes. A forwarded link is harmless.
Slack's sign-in links whoever opens it. The held message waits for the
person who wrote it.

The first time the bot sends you that link, it sends a welcome before it. The
welcome says what the bot can do in this installation, what it reads, what you
connect first, and what it keeps. If you do not connect, you get the welcome
again after 30 days. The bot also posts the welcome in a room when it joins that
room.

### Direct messages

You have one conversation with the Bot and one with each agent that you tag by
name. A reply in a thread is part of that conversation too. Only a thread that
Druks started for a workflow is a conversation of its own: a reply there goes
to the agent of that thread, and you need no tag. Druks drops a
repeated event by its event ID. The agent writes Markdown. Druks
posts each reply in the direct message, in pieces of at most 12,000 characters. A reply
that shows [blocks](#blocks) or asks a [question](#questions) goes as one message.
Druks ignores the bot's own messages, other bots' direct messages, edits,
deletes, joins, hidden events, and people from other workspaces.

### Files

In a direct message, or in a room message that reaches the bot, a file that you send
becomes a Druks file on its message. A message with only a file starts a turn
like every other message. An image reaches the agent with its message. Every other file,
except audio, reaches the agent as a link to a copy in the sandbox. The agent
opens the copy with its tools. An image over 25 MiB goes as a link too.

An audio clip becomes text the way a WhatsApp voice note does: see
[WhatsApp](#whatsapp). Each further file in one Slack message gets a message of
its own. The agent attaches no file to a reply. When the agent shows the image of
a Druks file with `chat_show`, Slack shows the image: see [Blocks](#blocks).

### Rooms

Invite the bot to a channel or a group. Tag it in a message. The Bot
answers in that message's thread. A tag inside a thread answers in that thread.
Each person who tags the bot gets their own conversation for the thread. Tag the
bot in every message that is for it. A message with no tag reaches nobody, in a
thread too, unless the tag is off for you in that thread. The tag is off when you
turned it off, as this section says below, and in the thread that
[Druks made for a workflow of yours](#start-a-workflow-from-a-chat). Everyone else
in that thread still tags the bot. When you tag the bot before you
connect Slack, it says in the thread that your account is not connected. It sends
you the link in a direct message.

To ask an agent, write its name right after the tag:
`@Druks Security engineer check this PR`. Case does not matter. When two names
match, Druks takes the longer one: "Security engineer", not "Security". A name
before the tag does
not count. A comma or a colon after the tag is fine. The agent answers in your
own conversation with it for that thread.

The last agent that a person names in a thread owns the thread, for everyone in
it. A tag that names no agent reaches the thread's agent:
`@Druks make it shorter`. A tag that names another agent moves the thread to that
agent. From then on, a tag with no name reaches the new agent, from anyone. A
thread has no time limit. In a thread where nobody named an agent, a tag with no
name reaches the agent whose message starts the thread, such as a schedule's report
at the top of the channel. Else it reaches the channel's agent, or else the Bot.
Sometimes you cannot talk to the agent that you named, or to the agent that owns the
thread. Then the bot says why in the thread and drops the message. Name an agent
that you can talk to. The bot drops an untagged reply of yours for such an agent
and says nothing. The same tag works in a direct message, where a name without the
tag reaches the Bot outside a thread.

Tell the agent to answer your replies without a tag. Your untagged replies in
that thread then reach the thread's agent, as a tag that names no agent does.
The agent records your choice with `chat_require_tag`. The choice has no time
limit. It stays when the thread moves to another agent. It holds for you and
for that thread only: everyone else in the thread still tags the bot. An agent's
name counts only after a tag. Tell the agent to answer only when you tag it. Then
your replies need a tag again.

To give a public agent a Slack channel, open **Channels** in the agent editor.
Select **Add channel**, then **Slack**. Choose a **Slack channel**. A channel
that another agent has shows as taken. The bot must be in the channel. In that channel, a tag
that names no agent reaches that agent. This does not apply in a thread that
another agent owns. A tag that names another agent still reaches that agent. A
message without the tag still reaches nobody, unless the tag is off for you in
that thread. A channel has one agent at most. The agent reads its Slack
instructions in all its Slack chats, including chats outside this channel.
To return the channel to normal chat, select **Edit**, then **Remove channel**,
and save.

An agent can also write at the top of a channel, for a [schedule](#schedules)
that names the channel. Druks then makes an internal conversation at the top of
that channel, for you and that agent. All your schedules with that agent in the
channel share it. Each message there is a new message in the channel, and
everyone in the channel reads it. Chat lists the conversation as **Schedule
reports in #eng**. You read it there and cannot write in it. The first Slack
message of each report starts a thread that the agent owns, as described above: a
tag there reaches that agent. A report that asks a question starts no such thread.

An agent's messages in Slack show the agent's name: its replies, its questions, and
the approvals and statuses of the runs that it starts. To give an agent a picture,
select **Upload a picture** when you create or edit the agent, then choose a
png, jpg or gif file. Slack loads
the image from Druks at `/media/<file-id>` on the webhook host, with no sign-in.
**Remove picture** returns the messages to the app's picture. The Bot's messages
and the bot's own notes, such as the link to connect Slack, keep the app's name and
picture. The app needs the `chat:write.customize` scope: see
[Slack](configuration.md#slack).

Another app's bot or a Slack workflow can tag the bot in a room too, after an
admin accepts it. Druks calls each of them an automation. The first time an
automation tags the bot, the bot says in the thread that it does not answer this
automation yet. It adds a link to the Slack pane of **Chat Settings → Channels**. Under
**Automations**, the pane lists each automation that tagged the bot, by its name
in Slack. An admin selects **Accept**. The agent then answers the tag that waited
and each later tag of that automation, in the thread. **Remove** makes the
automation wait for an admin again. Until an admin accepts an automation, its
later tags reach nobody.

The tag of an accepted automation reaches an agent as a person's tag does: the
agent that it names, else the thread's agent, else the channel's agent, else the
Bot. That agent runs on the
[default account](configuration.md#personal-and-installation-settings), as
unattended runs do. That account's subscription pays. The agent uses its
connections. Everything that an accepted automation posts with a tag reaches
that agent, such as the text that a person types into a workflow's form. Accept
only an automation whose input you trust. An automation's untagged
message reaches nobody. Nobody can click the buttons of a question from such a
run. A person answers it in the dashboard.

The agent reads the thread with `chat_read_thread`. It returns the newest 200
messages, oldest first. Each has its author's id and name, and the files on it.
The author of a post from a workflow or another app's bot is that bot: its id
and its name in Slack.
It also says whether this agent wrote it, and whether the person that the agent
answers wrote it. A file stays in Slack. The agent reads one with
`chat_read_file`. Druks checks with Slack that the file is shared in the thread's
channel. Then it fetches the file into the agent's workspace. Every agent in a
thread posts as the one bot. Druks tells an agent's own replies by the Slack
ids it recorded. In a direct message, the tool reads only the thread that Druks
started for a workflow. In each other place of a direct message, it answers that
there is no thread.

## Microsoft Teams

Microsoft Teams is a source for Chat. You write to the Druks bot in a personal
chat, or tag it in a thread of a team channel. The Bot answers there, under your
account and with your whole toolkit.
One bot serves the installation, in one Microsoft tenant. An admin sets it up
first: see
[Set up the Microsoft Teams bot](services/microsoft.md#set-up-the-microsoft-teams-bot).
While the Microsoft Teams card is connected, an admin sees a Microsoft Teams pane
with their Microsoft account under **Chat Settings → Channels**.

### Link your Microsoft account

Druks knows you by your Microsoft account. Open Microsoft Teams under
**Settings → Connections** and select **Connect** beside **Your account**.
Microsoft asks you to sign in. Druks saves the
sign-in under your account, with your Microsoft user ID in the tenant. Other
apps can use that sign-in. **Disconnect** revokes it. A sign-in on another
Microsoft card, such as Outlook Mail, does not link you.

When you write to the bot before you connect, the bot answers with a link in
your personal chat with it. Open the link, sign in to Druks, and connect
Microsoft Teams. Druks then answers the message you wrote. When you tag the bot
in a team channel, it also says in the thread that your account is not
connected. The link works for 10 minutes. A forwarded
link is harmless. Microsoft's sign-in links whoever opens it. The held message
waits for the person who wrote it.

The first time the bot sends you that link, it sends a welcome before it. The
welcome says what the bot can do in this installation, what it reads, what you
connect first, and what it keeps. If you do not connect, you get the welcome
again after 30 days.

If you signed in to the Microsoft Teams card before your installation had the
bot, the sign-in does not hold your Microsoft user ID. The bot sends you the
link once, and the new sign-in holds it.

The bot sends [questions](#questions), [forms](#forms), and [blocks](#blocks)
as Adaptive Cards in personal chats and channel threads. You can also approve
a run in the chat that started it. Only you can answer your question. Other
people in the thread can read the answer. If someone else clicks a button,
only that person sees the reason for the refusal.

### Personal chat

You have one conversation with the Bot in your personal chat. The bot reacts
to your message with 👀 when the agent has it. The agent writes Markdown, and
Teams shows its tables and its code blocks. Druks splits a text reply without a
card into pieces of at most 20,000 characters. Druks drops a repeated message
by its Teams ID. Druks ignores a message with no text and no file, an edit, a
delete, a reaction, and a message from another tenant.

You can send files to the bot, with or without text. The agent gets each file
of the message. Files have an end date: see
[Set up the Microsoft Teams bot](services/microsoft.md#set-up-the-microsoft-teams-bot).
When Teams does not give Druks a file, the bot says so, saves nothing of the
message, and you send the message again.

### Team channels

A team owner adds the bot to a team. The owner accepts its read permission, and
the bot posts its welcome in the team's General channel. Tag the bot in a
message of a channel. The Bot answers in that message's thread. A tag inside a
thread answers in that thread.

The rules are those of [Rooms](#rooms) in Slack: each person who tags the bot
gets their own conversation for the thread, a name right after the tag picks an
agent, the thread then belongs to that agent, and you can ask the agent to
answer your replies in the thread without a tag. One rule differs: no agent
belongs to a Teams channel, so a tag in a thread with no agent reaches the Bot.

Before it answers, the agent reads the first message of the thread and its
newest 200 replies from Microsoft Graph. It reads the text, facts, table cells,
and button labels of Adaptive Cards too.

### Not in Microsoft Teams yet

The bot does not answer in a group chat. It reads no file of a team channel,
and no picture that you paste in a message. Teams gets no account
notifications, status updates in one message, or reports at the top of a channel.

If the bot does not answer, see
[When the bot does not answer in Teams](services/microsoft.md#when-the-bot-does-not-answer-in-teams).

## GitHub

GitHub is a source for Chat. You tag the operator App in an issue or pull request
comment. The Bot answers there, under your account and with your whole
toolkit. The App's slug is the tag, for example `@druks-acme`. The channel is live
while the GitHub card is connected: see [GitHub](configuration.md#github).
An admin sees the tag and their GitHub account under **Chat Settings → Channels**.

### Link your account

Druks knows you by your GitHub account. Open GitHub under **Settings →
Connections** and select **Connect** beside **Your account**. GitHub asks
you to authorize the App. Druks saves your GitHub sign-in
under your account, like a Gmail connection. Other apps can use that grant.
Your Chat sandbox acts on GitHub with it. **Disconnect** revokes it.

When you tag the App before you connect, the App answers once in the thread:
connect GitHub in Druks, then tag it again. It holds nothing.

### Who the App answers

Only a comment that tags the App reaches an agent, and only when its author can
write to the repository. A comment with no tag does nothing, also when it
answers the agent. A tag on a quoted line does not count. Each person who tags
the App gets their own conversation for the issue or pull request. Two people
can each talk to the Bot in one thread. Druks saves a comment once, whatever
GitHub delivers.

The agent decides what to do: answer, open a ticket, start a build, or start a
review. It starts them with no question, because your tag is the request.
To review, the agent calls `software_factory_review` and passes your comment as
the note. A tag starts no review by itself. When a run the agent started fails, the
agent says so in one short line, without error details, and does not retry. Tag
it again to try again.

### Where the reply goes

The reply is a comment where the tag was. When you tagged the App in the inline
thread of a pull request, the reply goes in that thread. Otherwise, it goes at
the top of the issue or pull request. Every write goes through the operator App.
Every reply posts as the App. On a public repository, anyone can read it.

The agent reads the thread with `chat_read_thread`. It returns the issue or pull
request itself, then its newest 200 comments, oldest first. Each has its author's
id and login. It also says whether this agent wrote it, and whether the person
that the agent answers wrote it. An inline comment also names its file and line.
Every agent posts as the one App. Druks tells an agent's own replies by the
GitHub ids it recorded. The prompt treats only the comment of the person the
agent answers as instructions. Everything else in the thread is context.

## Calls

Anyone can call an agent or an app's public [Bot](writing-an-app.md#answer-whatsapp-with-a-bot).
Each call starts a conversation under the number's own account. This account
has no sign-ins. A voice model speaks on the call.

### Link a number

An admin can [link a Twilio number](services/twilio.md#link-a-number) directly
to an agent for **Everyone**. The agent needs no app or Bot. Druks links the
number when you save. If you change the number, Druks frees the old one.
Druks also frees the number when you remove the channel or delete the agent.

An app with a public Bot can have its own phone numbers. A phone number has
no admin. No chat turn runs on a call. If a Bot starts a run that asks a
question, an account that can use the app can answer it. The question belongs
to the number's account and does not appear in the Inbox.

### What happens on a call

1. Twilio sends the call to Druks. Druks checks Twilio's signature and starts a
   new conversation for the caller.
2. Druks tells Twilio to stream the call's audio to the calls server.
3. The voice model answers. It first says that it is an automated assistant
   and that Druks transcribes the call. It hears the caller only after these
   first words.

Druks rejects a call if no agent or app answers the number or if the Voice
card is disconnected.

On an agent's number, the voice model first reads the rules for guests and the
[apps a guest can use](#apps-a-guest-can-use). It then reads the agent's
instructions, the instructions for **Phone**, and the rules for calls.
It gets no lessons.

On an app's number, the voice model uses the Bot's prompt and the tools in
the Bot's `user_tools`. It offers only what those tools can do.

For each call, Druks gives the voice model these facts.

- The caller's number and the number they called.
- The local time.
- The last 20 lines of the caller's earlier calls to that number.
- What Druks reported after those calls ended.

A caller who hides their number is a new person on each call. The voice model
gets no number and no history for them.

Druks saves each line of the call in the conversation as it is said. If a tool
starts a run, the run reports back to the conversation. Nothing reads the
report during the call. The caller hears the outcome on their next call.

A call ends when the caller or the voice model ends it, after 15 seconds of
silence, or after 5 minutes.

### Read a call

An operator who can see the number's agent can read its calls and transcripts
while the channel belongs to that agent. Use the channel's `connectionId` for
`number_id` in `GET /api/chat/services/twilio/numbers/{number_id}/calls`.
Append `/{call_id}` to read one transcript.

An operator who can use the number's app can read its calls on the app page.

1. Open the app's settings and select **Channels**.
2. Find the number. Its calls are below it, newest first. Each one shows the
   caller's number, the start time, and the length.
3. Select a call to read its transcript.

The app keeps the calls of a removed number. An access token cannot read
calls. The Chat page does not show them.

## MCP

Turn on **MCP** for an app to open its public Bot to people who use their own
assistant. They call the tools in the Bot's `user_tools` at the installation's
`/mcp`, one address for all apps. Each app with MCP on has its own connection
and bot account. A person is a conversation on that connection, not an
account. Druks runs no agent turn on these conversations.

An admin can read what each person's runs cost at
`GET /api/chat/services/mcp/costs`.
The route returns one row per person and app:

```json
[{"app": "field_notes", "userId": "0193...", "costUsd": "1.2400"}]
```

`userId` is the conversation's user ID from the sign-in service. `costUsd` is
the total cost in USD of agent calls in runs that this person's MCP
conversations started on that app's connections. The decimal string has four decimal
places. The total covers all time, including revoked connections. Calls without a
cost add nothing. A person who started no run has no row.

The sign-in service can read these totals again to track use. Each read returns
the full totals, not changes since the last read. A new agent call with a cost
increases the next total. Conversations on phone numbers do not count.

The route accepts only the signed-in identity of an admin. It refuses a member.
It also refuses every request with an `Authorization` header, such as a
person's token from sign-in. Druks keeps no credit and makes no credit check.

### Turn on MCP

1. Set the sign-in endpoints of `[manager]`. See
   [Configuration](configuration.md#managed-services). Without them, no app
   shows **MCP**, because a person cannot sign in at `/mcp`.
2. As an admin, open the app's settings and select **Channels**. Only an app
   with a public Bot shows **MCP**.
3. Turn on **Open to people**.

Each instruction of the app must use API key billing. The installation must
have the API key of each instruction's model provider. A subscription belongs
to one person and must not serve strangers. If an instruction fails a check,
the switch stays off, and Druks names the instruction and the provider. Druks
does not check the Bot's own model, because MCP does not use it.

When you turn off MCP for the app, Druks revokes its connection. Its
conversations stay. When you turn it on again, the app gets a new connection
and a new bot account.
