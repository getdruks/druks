---
title: "Manifest files"
description: "Declare an agent in Markdown or an app, workflow, step, service or watcher in YAML. Check the file, then install it."
sidebarTitle: "Manifest files"
icon: "file-code"
---

## Check a manifest file

An [Agent file](#an-agent-file) is a Markdown file. An App, Workflow, Step,
Service or Watcher file is a YAML file. `druks check manifest` checks the shape
of each file you give it. For YAML files it then checks the names and scripts.
It needs no database
and no configured install. Only `--step`, which runs one step, needs one. See
[Try one step](#try-one-step).

```bash
druks check manifest site-builder.yaml wrangler-deploy-repo.yaml
```

The check reads the files as one installation. `--installation <dir>` adds
every `*.yaml` file of that folder, which holds the files that are installed.
A file that you give replaces the file of the folder with the same file name.
The check also reads the [watchers that services ship](#a-watcher-file),
even when you omit `--installation`.

```bash
druks check manifest site-builder.yaml --installation manifests/
```

A file can name each service of Druks, such as `gmail`, and a service of each
enabled Python app. A file turns on the services of Druks that it names, so
they need no table in `druks.toml`. A service that `druks.toml` turns off stays
off, and the check refuses a file that names it. The check reads the same
`druks.toml` as the start: the file in the current folder, or the file that
`DRUKS_CONFIG` names. See
[Services of Druks](configuration.md#services-of-druks).

When the check refuses nothing, the command prints `ok` for each file.
Otherwise it prints every refusal of every file and exits non-zero. A refusal
names the file, the key when the refusal has one, and the reason:

```text
druks check manifest:
site-builder.yaml: records.0.fields.1.name: A field cannot take the name 'status'. Druks keeps the names id, key, status, created_at and updated_at for its own values of a record. Give the field another name.
```

First the check decides what one file can decide by itself:

- `apiVersion` is `druks/v1`. In a Markdown file, `kind` is `Agent`.
  In a YAML file, it is `App`, `Workflow`, `Step`, `Service` or `Watcher`.
- A file is UTF-8 text. Keys are camelCase. The check refuses a key that the
  format does not have, and a key that one part of the file has twice.
- The check converts no value. It refuses `key: "yes"`, because `key` takes
  `true` or `false`.
- A type is `text`, `markdown`, `number`, `boolean`, `time`, `slug`,
  `repository`, `agent`, `user`, `guest`, `file`, `approval` or a name. A field of a
  record needs a `type` unless it has `choices` or `title: true`. Both default
  to text. Each choice is text. A `number`, a `boolean`, a `time`, a `user`,
  a `guest`, a `file` and an `approval` have no `choices`.
- A `user` holds one user of Druks, so it has no `many`, and it is not the
  `key` of a record. See
  [A step that acts as a user](#a-step-that-acts-as-a-user).
- A record can have one [guest field](#a-guest-in-a-row). Only a field of a
  record can have the type `guest`. It takes no `key`, `many`, `choices` or `editable`.
- A `file` holds one file, so it has no `many`, and it is not the `key` of a
  record. See [A file in a row](#a-file-in-a-row).
- Only a field of a record in an App file can have the type `approval`.
  It has no `key`, `editable` or `many`. See [An approval in a row](#an-approval-in-a-row).
- No field of a record is named `id`, `key`, `status`, `created_at` or
  `updated_at`, because Druks keeps these names for its own values of a
  record. No field is named `started_at`, `since` or `answers`, because Druks
  gives each run a value of that name, and no input and no output can then
  fill the field. A record has at most one `repository` field. A field of a
  record has no `optional`.
- A workflow has at most one repository: the `repository` field of its
  record, and each input typed `repository`. An input named like the field is
  that field. A workflow works in one repository, so give each other value the type
  `text`. A Step file can have more than one `repository` input, because it
  runs in the checkout of the workflow that uses it. See
  [A run in its repository](#a-run-in-its-repository).
- A record has at most one field with `key: true`. A `key` field has no
  `many`, because a key holds one value.
- Give each field, path or `status` only once in `columns`. No
  column is a `markdown` field or a path that ends at one. If the rows have a
  page, and the record has a key and no title field, `columns` must include
  the key field. With a title field, the entry of the key takes no `label` and
  no `description`, because the list shows the title in its place. See
  [The home page of an App file](#the-home-page-of-an-app-file).
- The `name` of a record is letters, digits and underscores, and it starts
  with a letter, such as `PeerRepo`. A record does not take the name of a
  type, such as `text`, or the name `User`.
- `maxLength` is 1 or more, and `maxItems` is 0 or more. Neither is above
  2,147,483,647. `minimum` and `maximum` are numbers, and never `.nan` or
  `.inf`.
- A name is in its list once. No two fields of a record have one name, and no
  two inputs, no two outputs and no two `fields` of an input or an output.
- A step has exactly one of `run`, `instruction`, `ask`, `uses`, `call`, `fail`
  and `remove`, or none of them when each of its outputs has a `value`.
  `shell` needs `run`, and `with` needs `call`. A step with `ask`, `uses`,
  `fail` or `remove` has no `outputs`.
  Only a step of a workflow and an event in `onEvent` take `when`. Only a step
  with `call` or `run` takes [`repeat`](#repeat-a-step). It needs `until`,
  `every` and `times`.
- A step of an App file takes `announce`, a sentence for the Activity tab of
  the row, such as `announce: "Sent to the printer."`. A `fail` step takes
  none, and a step of a workflow with no record takes none, because no row
  shows the sentence. The sentence is Markdown and a template. It reads
  `record`, `workflow` and `now`, as `fail` does, and the outputs of its own
  step under `workflow`. The step says the sentence after it wrote its values,
  and again when it runs again after Request changes. A step with `repeat` says
  it after the try that met the condition. A skipped step says nothing, and a
  replay does not say the sentence again. When the template cannot give a text,
  such as after a division by zero, the workflow goes on. The line is then the
  name of the step in words, such as "Send mail", and the log holds the error.
- A step with `remove` has a `where`, and only that step takes `where`.
  `remove` names a `many` field of the record of the workflow that lists a
  record with a key.
- Each output of a step with `instruction` has a `value`. The agent answers
  only the outputs of the instruction.
- An instruction has a `prompt`, or `skills` and no `prompt`.
- A Step file with `browser` has a `prompt`.
- The `agent` of a workflow is the slug of a saved agent: lowercase letters
  and digits with hyphens between them, such as `release-manager`. Or it is one
  read of a value of the type `agent`: `"{{ workflow.<input> }}"` or
  `"{{ record.<field> }}"`, with no filter and no other text.
- The `sandbox` of a workflow takes only the value `shared`. See
  [A run in its repository](#a-run-in-its-repository).
- `onRecordAdd` needs a workflow with a `record`.
- A Workflow file has no record, so it has no `onRecordAdd`. Give the App file
  that owns the record a workflow with that start, and name the Workflow file
  in a `uses` step of it.
- A step with `actor` has `access`, and `run`, `instruction` or `call`. An
  `ask` step, a `uses` step and a Step file have no `actor`. The workflow has a
  `record`, so a Workflow file has no step with `actor`.
- The `name` of a Step, Workflow or Watcher file is at least two lowercase
  words with hyphens between them, such as `wrangler-deploy-repo`. The `name`
  of a Service file is a slug, such as `mailgun`. The `name` of an App file is
  a slug too, such as `peer_tracker`.
- The `host` of a Service file is the name of one host with no scheme, no
  port and no path, such as `api.mailgun.net`.
- A Service file has at least one secret. The `name` of a secret is a slug,
  such as `api_key`, and is in the file once. The check refuses a name that a
  pydantic model cannot take as a field, such as `model_dump`.
- The `header` of a secret is the name of an HTTP header, such as `X-Api-Key`,
  with no space and no colon. Two secrets of a Service file do not name the same
  `header`. The case of the letters does not count, so `X-Api-Key` and
  `x-api-key` are one header. A fact has no `header`.
- The `name` of an instruction, of a workflow of an App file, of a step, of a
  field of a record, of an input and of an output is a slug, such as
  `compare_peer`. A run keeps its checkpoints by the name of each step.

When each file has the right shape, the check resolves the names. A name that
points to nothing is a refusal. A name can refer to a service of an enabled
app, a service of Druks that `druks.toml` does not turn off or a Service file.

- A name is taken once in an installation, by one App, Workflow, Step, Service
  or Watcher. A Service file cannot take the slug of a service of Druks.
- The actions of an App file are `add_`, `edit_`, `remove_` and `list_` with
  the name of each record, and `start_` with the name of each workflow. None
  of them starts with the name of the app and an underscore, so an app with a
  workflow is not named `start`.
- A record makes the table `<app>_<record>`. The check refuses a table that
  Druks or a Python app has. It also refuses a table and a field whose name
  is above 63 characters, because Postgres cuts a longer name.
- No two `many` fields of one record list the same record. A listed row names
  only the row that lists it, so the two fields would hold the same rows.
- A type that is a name is a record of the app or a service. A service can
  supply [a sign-in](#a-row-that-holds-a-sign-in) or
  [an account of the install](#a-service-that-lists-accounts).
  A Service file supplies neither.
- The `record` of a workflow and each record in `onRecordChange` belong to the app.
- The `instruction` of a step is an instruction of the file. The `uses` of a
  step is a Step file or a Workflow file. The `call` of a step is a step call
  of the client of a service, and `with` fits it. See
  [A step that calls a client](#a-step-that-calls-a-client).
- A workflow with `agent` uses no instruction with `skills` and no Step file
  with `skills`, because the agent brings the skills. The check does not look
  for the agent. It has no database, so it also does not look for a skill. See
  [A workflow that a saved agent does](#a-workflow-that-a-saved-agent-does).
- `services` is a list of slugs. Only a step that an agent answers takes
  it, in a workflow with `agent`: an `instruction` step, or a `uses` step on a
  Step file with a `prompt`.
- No input and no output of a Step file has only a name. Each workflow that
  uses the file has its own record, so no field gives the type. The `default`
  of an input fits its type. A Step file with a `prompt` has at most one
  `markdown` output.
- Each required input of the Step file or the Workflow file of a `uses` step
  has the name of an input of the workflow, a field of its record or an output
  of an earlier step. An input is required when it has no `optional` and no
  `default`.
- Each entry of `onWorkflowFinished` is a Workflow file or a workflow of the
  same file. A workflow on a record names only workflows on the same record,
  because Druks starts it on the row of the finished run.
- A workflow that runs `onWorkflowFinished` requires no input that is no field
  of its record, because a finished run can leave any value empty. Make the
  input optional, and name it in `needs` when the workflow cannot run without
  it.
- A Watcher has `run` or `call`, never both. `with` goes with either. The
  service in `watches` has a client that Druks can make. The `call` of a Watcher
  names a call of that client, and the `run` of a Watcher is Python that defines
  `poll`. See [A watcher that calls a client](#a-watcher-that-calls-a-client).
- The `emits.name` of a Watcher is no event that a webhook of Druks publishes,
  and no event of another Watcher file. Each name in `emits.fields` is a slug,
  and none is `sign_in`. The check refuses a name that a pydantic model cannot
  take as a field, such as `model_dump`.
- Only a workflow with no record, of an App file or a Workflow file, and the
  `saves` of a record of an App file, take the event of a Watcher on a service
  that people sign in to. The workflow has one input typed with that service,
  and it runs on nothing else: no `onDemand`, no `onSchedule`, no
  `onWorkflowFinished` and no other event. The record has exactly one field typed `user`, which takes the
  person who signed in. The check refuses `saves` on that event in a record
  with no field typed `user` or with two or more, and `onEvent` on it in a
  workflow with a record. No `uses` step names such a Workflow file.
  It also refuses `onEvent` in a workflow with no record and an input typed
  with a service, when no event is the event of a watcher on that service. See
  [A workflow on a sign-in](#a-workflow-on-a-sign-in).
- A secret with a dot, such as `cloudflare.api_token`, is a secret field of
  that service. `access_token` is the token of the app that the service
  installed, such as `slack.access_token`. The check refuses a secret with no
  dot.
- Each entry in the `access` of a step or of a Step file is a service that
  people sign in to, a dot, and a name that the service gives, such as
  `gmail.read`. A service that gives no names is written alone, such as
  `zoom`. The `access` of a Watcher file takes the same entries, only of the
  service that it watches, and only when people sign in to that service. The
  `access` of a step with `call` takes them only of the service that it calls,
  and a call of a service that people sign in to has `access`.
- `needs` and `ask` name an input, a field of the record, an output of an
  earlier step, `started_at` or `since`. In a workflow with `requestChanges`,
  `needs` on a step can also name `note`. `needs` on a workflow names no
  output. A name can go through a field that is typed with a record:
  `product.profile`.
- On a step, `actor` names a `user` field of the record or a `user` input of the
  workflow. The check refuses `actor` in a workflow on a record whose rows
  hold a sign-in, because a run on such a row acts as the person who signed
  in.
- Each value that `ask` names is a text, a markdown, a file, rows, a `many` text
  or a field that the step approves.
  The check refuses each other type, `started_at` and `since`, and a name
  through a `many` field.
- A prompt, each text in `value` or `with`, the `when` of a step, `where`,
  `until` and `fail` are templates. They read only `record`, `workflow`,
  `workspace` and `now`, and can call `duration` and `time`. Each
  `workflow.<name>` in one is an input, an output of an earlier step,
  `started_at` or `since`. In `until` it can also be an output of the step
  itself. After an `ask` step it can also be `answers`. In a workflow with
  `requestChanges` it can also be `note`. The `value` of an
  output of an instruction can also read each output that its agent answers.
  Each `record.<name>` is a field of the record. Only `where` can also read
  `row`. Each `row.<name>` is a field of the listed record.
  A field, an input and an output can have the name of a method of a dict,
  such as `copy`: `{{ record.copy }}` reads the field. The check also
  refuses a template that does not parse, that names a filter or a test that
  does not exist, or that reads another template with `include`, `import` or
  `extends`. The prompt of an instruction can read a value that only some of
  the steps that use it have. The check refuses only a name that no such step
  gives, and a step that does not have the value reads it as empty.
- All templates, including those under an event, can use two filters
  with Python regular expressions. The filters read an empty value as empty
  text. The check refuses a literal pattern that Python cannot compile.
  If a step builds such a pattern, the step fails. The failure gives the
  pattern and the reason.
  - `regex_search(pattern)` gives the first match. If the pattern has
    groups, it gives the first group that matched. If nothing matches,
    it gives `none`. For example, `{{ workflow.link | regex_search('/d/([^/]+)') }}`
    gives `abc` for `/d/abc/view`.
  - `regex_escape` makes each character literal in a pattern. For example,
    `{{ record.text | regex_search('tag=' ~ (record.tag | regex_escape)) }}`
    looks for the exact text of the tag after `tag=`.
- No step has the name of a value of its workflow: an input, an output or a
  field of the record.
- No `needs` and no `ask` of a step reads through more than one link:
  `product.profile` and never `product.owner.name`.
- No output of a workflow has a `value`. A step gives the value, and the
  output of the workflow names it.
- An output with only a name has the name of a field of the record, or of a
  typed output that a step, its instruction, its Step file or its Workflow
  file gives. An output is typed when it has a `type`, `choices`, `fields` or
  a text `value`. An output with a name and a list of maps in `value` takes
  its type as an output with only a name does.
- A `value` with a list of maps is on an output that is `many` and has the
  type of a record. Each key of a map names a field of that record.
- An output with a `type`, `choices` or `fields` that has the name of a field
  of the record has the `type` and the `many` of the field, because a run
  writes the output to the field.
- An output of an instruction with only a name gets one type from all the
  workflows that use the instruction. The check refuses the output when two
  of them give it another `type`, `choices`, `many`, limit or `fields`. Give
  such an output a `type`.
- `onSchedule` is a cron of five fields, or the name of a `time` field of the
  record with no `many`. On a Watcher and in a Workflow file it is a cron of five fields.
- `skipUnchanged` needs a cron in `onSchedule`, and a record with a field that
  tells whether a row changed: a `repository` field with no `many`.
- Two workflows that run `onRecordAdd` on one record give an input of one name
  the same type. An input with the name of a field takes the type of the
  field.
- A workflow that runs `onRecordAdd` does not require an input that holds rows
  of a record, unless the input has the name of a field. The add takes no
  rows, so no add can start that workflow. Make the input `optional`.
- A workflow that runs `onRecordChange` has a `record`. Each entry of
  `onRecordChange` names that record, or a record that it links to: it has a
  field typed with the entry, or a `many` field that lists it. No change of
  another record reaches a row of the workflow. An entry can name a field of
  either record as `<Record>.<field>`. See [A change of a row](#a-change-of-a-row).
- A workflow that runs `onRecordChange` or `onSchedule` does not require an
  input that is no field of its record. A change, a tick and a start at a time
  give no inputs, so none of them can start that workflow. Make the input
  `optional`. The rule holds also for an input with a `default`, because a
  `default` fills only the start action.
- A workflow that runs `onRecordChange` or `onSchedule` has no name in `needs`
  that reads an input that is no field of its record. A change, a tick and a
  start at a time give no inputs, so the need is always empty, and none of them
  starts the workflow. The rule holds also when the workflow runs `onDemand`. A
  need on `started_at` or `since` stays.
- A workflow on a record whose rows hold a sign-in has no `onEvent`. An event
  starts its runs as the person of the delivery or the default account, and a
  run on a sign-in must belong to the person who signed in.
- A workflow with no record does not run `onWorkflowFinished` after a workflow
  on a record whose rows hold a sign-in, or after a
  [workflow on a sign-in](#a-workflow-on-a-sign-in). Its run would get the values of the
  run of the person who signed in, and a run with no record shows to each
  person who can use the app.
- An input with only a name has the name of a field of the record. An input
  or an output does not take the name `started_at`, `since` or `answers`,
  because Druks gives each run a value of that name. No input and output of a
  workflow have one name.
- No two instructions of an App file have one name, and no two of its
  workflows. An instruction has at most one `markdown` output, because one
  call keeps one document.
- An instruction that no step uses gives each of its outputs a `type` or a
  text `value`, because no workflow gives the type. This holds in an App file and
  in a Workflow file.
- Only an output of an instruction of an App file takes `writes`. The output
  is `many`, has the type of a record with a key, and has no `value`. `writes`
  names one or more fields of that record. It cannot name the key, a guest
  field or an approval.
- No workflows start each other with no end. A workflow starts each other
  workflow that names its record in `onRecordChange`, each workflow that
  names it in `onWorkflowFinished`, and each Workflow file that one of its
  `uses` steps names. The check refuses a circle of any length in the
  installation, and names its workflows: a workflow of an App file as
  `<app>.<name>`. So it refuses a workflow that calls itself, directly or
  through other workflows. It
  shows one circle at a time. A workflow that names its own record in
  `onRecordChange` is not a circle. Two workflows of one record that each
  name that record are a circle, because each one starts the other. The check
  does not see a start through `onEvent`.
  For `onRecordChange`, the check also counts changes to records that a
  workflow can write through a `many` field.
- Each `onEvent`, on a workflow or in the `saves` of a record, names an event
  that exists. An event is one that a webhook of Druks declares as a
  `WebhookEvent` class, or the `emits` of a Watcher file of the installation. A file follows a workflow
  with `onWorkflowFinished`, not with an event.
  `druks check manifest` loads the apps that the installation enables, as the
  start does, so it knows the events of their webhooks.
- Each event in `runs.onEvent` takes only `when`, `actor`, `subject`, `inputs` and
  `includeBots`. Only an event from a webhook takes `actor`. Each event in
  `saves.onEvent` takes only `when`, `lookup`, `fields` and `includeBots`.
  The check refuses a template that does not parse or reads another template.
  Druks gives each template only `event`, `now`, `duration` and `time`.
  In `event.<name>`, the event has a field named
  `<name>`. The check stops at the first name. A field of the event of a
  Watcher file takes any value.
- Only a workflow with a record, and a workflow on the event of a watcher on a
  sign-in, take `subject`. For a workflow with a record, it gives the key of the
  row. Without `subject`, the event has a field with the name of that key. Each
  line of `inputs` names an input of the workflow that is
  no field of its record. See [A start by an event](#a-start-by-an-event).
- A record with `saves` has a `key` field, and the key is not `editable`. Its
  rows hold no sign-in. Only a listed record takes `saves.in`, and it must
  name the `many` field that lists it.
- In `saves.onEvent`, each line of `fields` names a field that can take a value
  from the event. The key of the record needs a line in `fields` or an event
  field with its name. Only a record with `saves.in` takes `lookup`. It has one
  entry for a field of the owner record: its key, or a `text` field without
  `many`. Without `lookup`, the event has a field with the name of that key. See
  [A row that an event saves](#a-row-that-an-event-saves).
- For each event of the `saves` of its record, a workflow that runs
  `onRecordAdd` does not require an input that is no field of the record and
  that the event does not have, and it has no name in `needs` that reads such
  an input. That event can never start the workflow, and the record has no add
  action that could give the input. When the workflow also runs
  `onRecordChange`, `onSchedule` or `onWorkflowFinished`, the rule of that start
  refuses the input instead.
- For each event of its `onEvent`, a workflow gets each required input and
  each input that `needs` reads from the row, the sign-in, a field of the
  event with its name or a line of `inputs` under that event. An input of the
  type `agent` gets its value only from a line.
  When the workflow also runs `onRecordChange`, `onSchedule` or
  `onWorkflowFinished`, the rule of that start refuses the input instead.
- A `many` field that lists a record with no `key` field loses no rows. An
  output of a step with the name of the field replaces all rows of that
  record. The check then refuses a workflow that works on the listed record,
  a field without `many` that has the listed record as its type, and an
  `editable` field of the listed record. With no such output, the check
  refuses a listed record that no workflow works on, because nothing writes
  it. A listed record with a `key` field passes each
  of these.
- Two records can list one record. A listed row belongs to one row of one of
  them. The check refuses a `many` field that lists the record that holds it.
  It also refuses records that list each other in a circle of any length,
  and names them.
- A `key` field is not typed with a record, because a key is a value of the
  row itself. A field that holds a sign-in is the `key` of its record, so a
  record holds at most one sign-in. No field, input or output is typed with a
  record whose key is a sign-in, and no `many` field lists it. Such a record
  lists no record, and a workflow on it names only its own record in
  `onRecordChange`.
- No output holds a sign-in, and no output of a step has the name of
  a key that is a sign-in. An input that holds a sign-in has no `default` and
  no `many`. Only the person who signed in names a sign-in.
- A service in the `access` of a step declares a `host`, and the key of the
  record of the workflow is typed with it, or the input of a
  [workflow on a sign-in](#a-workflow-on-a-sign-in) is. A Step file has an
  input typed with the service, and a workflow uses the Step file only when
  the key of its record, or its own input, has that name and that type. Each
  other workflow with no record gives no sign-in to a box. `github` is the one
  exception: a step of a workflow that works in a repository can name it with
  no sign-in, and then acts as the App. See
  [The sign-in in a box](#the-sign-in-in-a-box).
- A field, an input or an output that links to one row of a record holds the
  key of that row. The check refuses it when the record has no `key` field.
- The `default` of an input fits the type, the choices and the limits of the
  input. For an input named like a field, they are those of the field. A
  number is not a text, such as `"3"`. A time is a text, such as
  `"2026-12-02T10:00:00Z"`.
- An app does not take the name `workflows` or `transcripts`. Druks keeps
  those names for its own routes.
- A record does not take a reserved name: `pages`, `uploads` or `actions`,
  in any case. Druks keeps these names for its own routes of
  each app. A record also does not take the name of a service.
- A field does not take the name `id`, `key`, `status`, `created_at` or
  `updated_at`. Druks keeps these names for its own values of a record. `key`
  identifies a row. Its [title](#the-page-of-a-row) names it on screen.
  `status` shows where the work on the row stands. A field takes each other
  name, such as `session` or `peer_id`.
- No two records of the installation have one name, in one App file or in
  two. The check compares the names in snake case, so `PeerRepo` and
  `peer_repo` are one name.
- `python` names one installed top-level package, with no dot. The check
  looks at the package and runs none of its code. It refuses a package with a
  `services` module, because each service is its own package or a Service
  file. It refuses a `models` module and a `migrations/` folder, because the
  file makes the tables of the app. It refuses a `manifest` module, because
  Druks makes that module.

A `run` step and a Step file each hold a script in `run`. `shell` says whether
it is `python` or `bash`. A script with no `shell` is bash. The `run` of a
Watcher holds Python and has no `shell`. The check parses and lints it as a
Python script. Ruff counts an import of `poll` as used, because Druks calls
`poll`.

- The check refuses a script that does not parse. It parses Python with
  `compile()` and bash with `bash -n`, on the machine that runs the check. The
  refusal names the line of the script.
- `druks check manifest` also lints each script that parses: Python with
  `ruff check` and bash with `shellcheck`. A finding is a refusal, with the
  line, the tool and the code of the finding. Both tools run with their
  defaults. They read no configuration file.
- The lint needs ruff for a Python script and shellcheck for a bash script.
  When the tool is not installed, the command stops and names the tool to
  install. The import of `poll` in a Watcher needs ruff 0.7.0 or newer. When
  the tool stops with an error, the command stops and gives the error.
  `--no-lint` skips the lint. The check still parses each script.

```bash
druks check manifest site-builder.yaml --no-lint
```

```text
druks check manifest:
wrangler-deploy-repo.yaml: run: Line 3 is not bash: syntax error: unexpected end of file. Correct it.
peer-tracker.yaml: workflows.0.steps.1.run: Line 1: ruff F401: `os` imported but unused
```

### Try one step

`--step <workflow>.<step>` runs one step of a workflow of the files on a
sample, and prints what the step answers. It saves no row of a record, makes
no run, and writes no feed line.

```bash
druks check manifest peer-tracker.yaml --step compare_peer.tabulate --input sample.json --account ana
```

The files are checked first, as without `--step`, together with the manifest
files of the install. A file that the check refuses runs no step.
`--installation` does not go with `--step`.

`--step` needs a configured install, because a step runs in a box of the
install: run the command where `druks.toml` is, or set `DRUKS_CONFIG`.
`--account` names a person of the install by username, and it is required with
`--step`. The step runs as that person, as in a run that the person starts. A
sign-in that the step uses must be theirs, and the box is theirs. Card secrets
are those of the install, as in a run.

`--input` is a JSON file with what the step reads:

```json
{"record": {"repo": "getdruks/druks", "stars": 12}, "workflow": {"title": "Q3"}}
```

The step reads `record` from the sample, not from a table, and `workflow` as
the values of a run: the inputs of the workflow and the outputs of the steps
above it. With no `--input`, both are empty. `started_at` is the time of the
command, in the time zone of the person, and `since` is empty, unless
`workflow` gives them. An input named like a field takes the field of `record`
that the sample gives, as a run takes it from its row. Druks refuses a name in
`record` that is no field of the record, a name in `workflow` that is no input
and no output above the step, and a `record` for a workflow with no record.

The step does what it does in a run, from the same code. Its `needs` or `when`
can skip it, a `uses` step checks the inputs of its Step file, and `value` outputs
are filled. The command prints the reason for a skipped step. A `fail` step
ends the command with its error message. With `repeat`, the command runs the
step once and reads `until` with its answer. It does not wait.

- A step with `run`, a `uses` step on a Step file with `run`, and a step with
  only `value` outputs, print the answer as JSON. A script runs in a box of
  its own and reads the sample on stdin, as in a run. A workflow with a
  repository takes the repository from the sample, at the head commit of its
  default branch. An output named like a field is printed, not saved.
- A step with `call` calls the client, as in a run, and prints the answer as
  JSON. A call that changes something in the service changes it.
- A step with `remove` reads `where` for each row of the list in the sample,
  and prints the rows for which it is true as `removed`. It removes no row.
- A step with `instruction`, and a `uses` step on a Step file with a `prompt`,
  print the prompt that the agent would get, and the JSON schema of the answer
  that the step expects. The command calls no agent. A read of `workspace`,
  such as `{{ workspace.repo_path }}`, prints as `<workspace.repo_path>`,
  because only a box has it.
- An answer that fits no output, a `value` that does not fit, a script that
  fails, a missing required input of a Step file, or a sign-in of another
  person, prints the reason of a run, and the command exits non-zero.

Druks refuses an `ask` step, because nobody answers it at a command line, a
step with `actor`, because the command holds the sign-in of no other person, a
`uses` step on a Workflow file, because the command starts no workflow, and
a name that is no step of the files, with the steps that are there. A Step
file runs only through the `uses` step of a workflow: give both files and name
the workflow step, such as `--step deploy_site.deploy`.

## Install an App file

Put the App file in `<DRUKS_DATA_DIR>/manifests/`, run `druks init-db`, and
restart Druks. Druks reads
every `*.yaml` file of the folder when it starts, and makes one app for each
App file. The app has the `name`, the `icon` and the `description` of the file.
A Step file runs only through a `uses` step. A Watcher file runs on its cron; see
[A Watcher file](#a-watcher-file).

Each run keeps a fingerprint of its workflow and of each Step file that the
workflow uses, as the files declared them when the run started. When Druks
starts, it cancels each live run whose workflow or Step file changed or went
away, before the run can go on. The failure of the run says that the file
changed. A change to a record alone changes no fingerprint.

A Workflow file belongs to the installation, not to an app. Druks makes its
workflow with the kind of the file name, such as `osv-scan-dependencies`, and
each of its instructions with the id `<file name>.<name>`. Every operator can
use the workflow and open its runs, agent calls and artifacts. No team rule of
an app applies to it. Settings does not list it. The page Workflows lists it
for every account when it runs `onDemand`, and for an admin always.

A Workflow file that runs `onDemand` has one start action, and a Workflow file
with no `onDemand` has none. The action is the route
`POST /api/workflows/<file name>/start`. The tool is `start_<file name>`, with
each hyphen as an underscore, such as `start_osv_scan_dependencies`. The text
of the tool is the `description` of the file, or else "Start
osv-scan-dependencies.", and then the names of the inputs. Only an operator
can start it. A [guest](#a-guest-in-a-row) needs a row, and a Workflow file
has no record. The workflow runs as the calling account. The body, the
`default` of an input, the `needs` and the answer are the same as for a
workflow of an App file with no record.

The page Workflows, a link in the column of Studio at `/workflows`, lists
each Workflow file that runs `onDemand`, by name, for every account. Each row
shows its `description`, its inputs and its latest run that you may see. The
name of the file is its title, with each hyphen as a space: "Osv scan
dependencies". The [Inbox](concepts.md#inbox) lists your open questions
and failures.

The page of a workflow, at `/workflows/<name>`, has the form that starts it,
as [the home page of an App file](#the-home-page-of-an-app-file) shows a
workflow with no record. It also shows when the workflow runs, its next three
runs on a schedule, its steps, and its recent runs with their cost. **Show more**
under the runs shows older runs, ten at a time, down to the oldest. A member
reads the steps of each workflow that the member can start. Open **Studio → Workflows**
to start a workflow. **Use my last inputs** fills the form with the values
you used the last time you started it. An option that is no longer available
stays empty. If you have no sign-in, the field has a link to connect one.

A running run shows the step that an agent or another workflow works on. A
finished run shows the first line of its first text output. If your last run failed and
Druks knows that the sign-in it used is revoked, you can sign in again
from the failure panel or from **Updates** in the Inbox.

An admin installs a Workflow file on the page Workflows. The page shows an
admin every workflow of the folder `<DRUKS_DATA_DIR>/manifests/`, with when it
runs and its agent. It also shows a workflow that runs on a schedule, on an
event, or only through a `uses` step. The page of that workflow has no form.

An admin has the page **Map** in the column of Studio, at `/map`. The map shows how apps,
workflows, agents, shared steps, watchers and services connect. The links
above the map show how many files are not valid and how many watchers do
not run. Use **Search the map** to find a part by name or description.
Select a part to see who uses it, also through other parts. **Open** goes
to the part.
**Close** or Escape clears the selection. **Updates** in the Inbox lists
local watchers whose events nothing takes. The map omits a watcher that comes
with a service while nothing takes its event. To see all watchers, open
[Studio → Watchers](#a-watcher-file).

A shared step at `/workflows/steps/<name>` shows its inputs, outputs, services,
file and the workflows that use it. After you edit a Step file, the next start
of Druks cancels the live runs of each workflow whose fingerprint changed.

For an App file, an admin can select the gear beside the app name to open
**Details**. It shows the workflows, records, setup and file. If the app has
other settings, their tabs come after **Details**. **Edit the file** opens
the file for reading only. Change the file on the server. Run `druks init-db`
to apply the table changes before you restart Druks.

**New workflow** opens an empty workflow. Select an example to replace it.
**Duplicate** copies a workflow and adds `-copy` to its name. **Edit** opens
the workflow or shared step. Use **Steps** to change the start and the steps
of a workflow. **YAML** shows the same file with all its keys. Use it to
edit a shared step or fix a YAML error.

Druks checks the text with the installed files as you write, as
`druks check manifest --no-lint` does. Select a problem to open its step.
**YAML** shows each problem at its line or below the file. **Save** stays
off until the check passes. Druks checks again before it writes the file. It
refuses the save when the file changed after you opened it.

The page saves Workflow and Step files, and a new Watcher file with `call`, not
one with `run`. Local App, Service and Watcher files open for reading only: the
page does not change or delete them. Druks gives a new file the name `<name>.yaml`. Druks
makes the folder when it starts. An edit keeps the `kind` and the `name`, because each
run has the name as its kind. A workflow with another name is a new workflow.
Druks replaces the file in one step, so the folder never holds a part of a file.

**Delete** on the page of a workflow deletes the file of that workflow. Druks
refuses when another file of the folder names it, in a `uses` step or in
`onWorkflowFinished`. The refusal names that file and the key.

Druks loads a file when it starts. So a new workflow, an edit and a delete
take effect at the next start of Druks. Until then, the workflow shows that it
is new, changed or removed. The next start cancels the live runs
of a changed workflow and of a removed workflow, as the fingerprint above
decides. A change that changes no key, such as a comment, changes no
fingerprint.

A YAML file that someone copied to the folder by hand can have the wrong shape.
In the Inbox, **Updates** lists the problems of each file that is not valid.
Select **Open the file** to edit a Workflow or Step file. An App, Service or
Watcher file opens for reading only: correct that file on the server.

Only an admin signed in through the browser can read, check or save a file, or
delete a Workflow file. A member sees only the workflows that run on demand.

You can also copy a Workflow file to `<DRUKS_DATA_DIR>/manifests/` by hand,
and restart Druks. The page shows that workflow too.

A Workflow file that runs `onSchedule` starts once at each tick of its cron, as
the default account and with no inputs, as
[a workflow with no record](#a-start-by-a-schedule) does. The Schedules page
lists it. Each account can press Run now; an admin pauses it or changes its cron
there.

A Service file belongs to the installation too. Druks makes a service with the
slug of its `name`, and with its `host` and its `description`:

```yaml
apiVersion: druks/v1
kind: Service
name: mailgun
description: Sends the email of an app.
host: api.mailgun.net
secrets:
  - name: api_key
    label: API key
    help: Create a key in the Mailgun dashboard.
```

The service has a card on the Connections page, with one secret field for each
entry of `secrets`. The `label` is the title of the field, and the `help` is
its help text. A file can also list `facts`, with the same three words. A fact
is a text field of the card that is not a secret, such as the id of an
account. A name is in one of the two lists only. An admin pastes the secrets
on the card and saves them. Like a
service of Druks, `[services.<slug>]` in druks.toml can turn it off. Until an
admin connects it, `druks doctor` shows it as pending. A Service file has no
sign-in and lists no accounts, so no field can be typed with it.

A secret can name `header`, the HTTP header that carries it:

```yaml
apiVersion: druks/v1
kind: Service
name: acme_orders
host: orders.acme.example
secrets:
  - name: api_key
    label: API key
    header: X-Api-Key
```

The value of the secret goes alone in that header, with no word before it. It
goes there from the client of the service, and from the secrets proxy of a box
whose step lists the secret. A secret with no `header` is in no header of the
client, but the secrets proxy puts it in `Authorization`, after `Bearer`. An
API that wants `Authorization: Bearer <key>` takes `header: Authorization`.
The admin then pastes `Bearer`, a space and the key, so say that in the `help`
of the secret.

The service has a client, which `get_client()` makes from the card. The client
sends its requests to `https://<host>`, with each secret that names a header in
that header. When the card lacks such a secret, `get_client()` raises an error
that says what to paste. A card lacks a secret that the file got after an admin
connected the card.

`request` gives the JSON of the answer, `send` gives the answer, and `stream`
keeps the answer open for the caller. When the API refuses a request, the
client raises an error that names the request, the HTTP status and what the API
answered. The error hides each secret that the client sends where the answer
quotes it as the client sent it. When the client does not reach the API, the
error names the request and only the kind of the failure. An error inside the
block of `stream` stays as it is. The client has no other call. A watcher of
the service polls with
it: see [A watcher that calls a client](#a-watcher-that-calls-a-client).

Druks makes one instruction for each instruction of the file, with the id
`<app>.<name>`, the `prompt` and the `description`. A prompt reads a value
that the call does not give as empty. An instruction with `skills` and no
`prompt` gets one fixed prompt: follow the skills. Settings lists it with each
other instruction. Its agent gets no plugins. It gets MCP servers only in a
workflow with `agent`: see
[A workflow that a saved agent does](#a-workflow-that-a-saved-agent-does).
Its box holds exactly the skills that it lists, and no skill when it lists
none. A skill that
an admin enables later does not change it. If a listed skill is not added, or is
disabled, the step fails before its box starts, and the failure names the
skill. Installing a file adds no skill. The agent
answers with one value for each output of the instruction that has no
`value`, and Druks keeps the answer as plain JSON:

| Output | Answer |
| --- | --- |
| `text`, `markdown`, `slug` | Text, at most `maxLength` characters. With no `maxLength`, `text` holds 2,000 characters and `markdown` 64,000. |
| `repository` | A repository of GitHub as `owner/name`, such as `acme/site`: one owner, one slash and one name, with the characters that GitHub allows. At most `maxLength` characters, or 140 with no `maxLength`. A run works in a checkout of it: see [A run in its repository](#a-run-in-its-repository). |
| `number` | A number from `minimum` to `maximum`. |
| `boolean` | True or false. |
| `time` | A time. A time with no offset is UTC. |
| `agent` | Text: the slug of a public agent. |
| `user` | Text: the username of one user who can use the app. |
| `file` | Text: the path of a file that the agent wrote in its box. Or the file that the step read, which keeps that file. See [A file in a row](#a-file-in-a-row). |
| `choices` | One of the choices. |
| A record | Text: the key of one row. |
| `many` with a plain type | A list of at most `maxItems` values. |
| `many` with a record | A list of rows. A row has each field of the record except a guest field or an approval. Each field but its `key` field can be empty. With `writes`, a row has only its key and the fields that `writes` names. |
| `fields` | One row with these fields. A field of the row can be empty only when it is `optional`. |

When the answer of the agent does not fit, Druks asks the agent once more and
gives it the reason. When the second answer does not fit either, the workflow fails.
The failure names the step, the workflow, and each output that does not fit
with the value that the agent gave. It says to start the workflow again, or to
make the prompt ask for the outputs.

An output with only a name takes the type, the `choices`, `many` and the
limits of the field of the record with that name, or else of the output with
that name. When more than one workflow uses the instruction, the first of
them in the file gives the type. A guest field gives no type to an input or
output. An `optional` output can be empty. A name of
the file never becomes a name of Python, so an output and an instruction can
take any name, such as `copy` or `settings`.

Druks makes one workflow for each workflow of the file, with the kind
`<app>.<name>`. A workflow with a `record` is about that record, and the app
lists the record as a subject. The inputs of a start are the `inputs` of the
workflow, with the types and the limits of the table above. An input that is
not `optional` is required, except an input named like a field of the record:
the row has that field. An optional input that a
start leaves out is empty: a `default` fills only the start action.

A run first reads its values, in one checkpoint, so a replay reads the same
values. An input named like a field that the start leaves out takes the value
of the field. Its `default` fills it only when the field is empty too: null, an
empty text or an empty list. An input named like a field that the start gives
goes to the field, when the row holds another value, and the feed of the row
shows a line with the name of the field. `false`, `0` and an empty text are
values that a start gives. A link input holds the key of the linked row. An
input named like a field takes no other `type` and no other `many` than the
field: the check refuses it.

Druks gives each run two times, as texts in the time zone of the account of the
run. `started_at` is when the workflow first started. A replay and a retry keep it.
`since` is the `started_at` of the last run of the workflow on the row that
finished. A run that failed or that a person cancelled does not count. `since`
is empty on the first run, and for a workflow with no record. A prompt, a
`value` and the JSON of a script read them as `workflow.started_at` and
`workflow.since`.

In each template, `now` is the time in UTC when Druks reads the template. The
`when`, the `where`, the `with` and each `value` of one try read the same time.
`until` reads the time after Druks writes the outputs. A replay keeps the time
when Druks reuses the checkpoint that read it. Compare a `time` field, input
or output directly with `now` on either side. To compare two fields, put one
in `time(...)`, as in `{{ time(record.starts_at) < record.ends_at }}`. The
function `time(text)` reads ISO 8601 text. A time with no offset is UTC.

Add or subtract a `duration` in `days`, `hours`, `minutes` or `seconds`.
Use `min` for the earlier time and `max` for the later one. For example,
`{{ [record.planned_at, now + duration(minutes=2)] | max }}` gives a time
at least two minutes after the step starts.

`Workflow.start()` takes the inputs as one mapping, so an input can take any
name, such as `subject`.

A run goes through the steps of its workflow from the top. Druks runs a `run`
step, an `instruction` step, an `ask` step, a `uses` step, a `call` step, a `fail`
step, a `remove` step and a step with only `value` outputs.

A step with `secrets` gives its box the secrets that it lists. Only a step
with `run` or `instruction` takes `secrets`. A `uses` step on a Step file gives
its box the `secrets` of that file. A `uses` step on a Workflow file has no
box: each step of that file lists its own `secrets`. A name such as
`cloudflare.api_token` is a secret field of the card of a service. The box
holds a placeholder in `CLOUDFLARE_API_TOKEN`: the slug and the field, in upper
case. The secrets proxy puts in the key only on requests to the host of the
service, so the key never enters the box. The box also gets each fact of that
card as a variable, such as `CLOUDFLARE_ACCOUNT_ID`. A script that needs another
name copies the variable: `STRIPE_API_KEY=$STRIPE_SECRET_KEY stripe ...`. If
the card does not hold the secret, the step fails before its box starts, and
the failure names the service. The check refuses a secret of a service with no
host, and of a service whose key issues tokens.

`slack.access_token` is the token of the app that Druks installed in Slack,
which is no field of its card. The box holds a placeholder in
`SLACK_ACCESS_TOKEN`, and the secrets proxy puts in the token only on requests
to `slack.com`:

```yaml
- name: post
  run: |
    curl -s https://slack.com/api/chat.postMessage \
      -H "Authorization: Bearer $SLACK_ACCESS_TOKEN" \
      -d channel=C0123456789 -d text="The site is down."
  secrets: [slack.access_token]
```

The step posts as the Druks bot, so add the bot to the channel first. The
token permits all that the bot can do in Slack, such as to read the messages
of each channel that the bot is in. If Slack has no installed app, the step
fails before its box starts. Each service that installs an app and declares a
`host` gives its token this way.

A step with `access` gives its box the sign-in of a person to each service
that it names: see [The sign-in in a box](#the-sign-in-in-a-box).

A step with `needs` runs only when each value that it names has a value. Druks
reads each name as a value of the workflow, or else as a field of the record, also
through one link, such as `product.profile`. When the workflow and the record both
have a value for the name, the value of the workflow counts. A need through a link
reads the record, because a link input holds only the key of its row. A need is empty when it has no
value, or holds an empty text, an empty list or `false`. The number 0 is a
value, and a need that names `started_at` or `since` is never empty, because
Druks gives them to each run. Druks skips a step with one empty need: the step starts no box and
writes nothing, and the feed of the row shows a "Step skipped" line with the
name of the step. The steps below still run, and the workflow has no answer of the
skipped step: a template reads such an output as empty, and the JSON of a
script does not hold its name.

**A condition and a failure**

Druks reads `when` as a `boolean` value. Druks checks `needs` first. If a need
is empty, Druks skips the step without reading `when`. If `when` gives `false`,
Druks skips the step in the same way. Use `druks check manifest --step` to
try the condition with your sample.

Use `fail` to end the run as failed. The text of the template gives the reason.

```yaml
steps:
  - name: check_expiry
    needs: [expires_at]
    when: "{{ record.expires_at < now }}"
    fail: "The file '{{ record.title }}' expired. Upload it again."
```

Druks fills an output that has a `value` itself, before the box of the step
starts. Each template reads `record` and `workflow`, as the JSON below holds
them, so it reads the answers of the steps above and not those of its own
step. No box exists then, so a `value` reads `workspace` as empty.

A `value` is a text or a list of maps. A text is one template.
An output with only a name and a text `value` has the type `text`.

```yaml
steps:
  - name: total
    outputs:
      - {name: price, type: text, value: "{{ workflow.amount }} {{ workflow.currency | upper }}"}
      - {name: stars, type: number, value: "{{ workflow.amount }}"}
      - {name: labels, type: text, many: true, value: "{{ workflow.tags }}"}
```

- An output of the type `number`, `boolean` or `time`, a `many` output and an
  output with `fields` keep the type of the expression. `stars` is a number and
  `labels` is a list. A text that reads as a number or a list becomes one
  there: the text `12` is the number 12.
- An output of each other type takes the text that the template gives. A null
  and a missing value read as an empty text there.

A list of maps gives the rows of a `many` output that has the type of a
record. Here the field `plans` of the record lists rows of the record `Plan`.
The output has only a name, so it takes its type and its `many` from that
field.

```yaml
outputs:
  - name: plans
    value:
      - code: "{{ workflow.code }}"
        summary: "{{ workflow.summary }}"
```

Each map gives one row. Each key names a field of the record `Plan`. Druks
fills each text as a template of the type of that field, by the rules above.
A number or a boolean keeps its value. Use one template for a list inside
a row. The check refuses an empty map, an empty list and a key that names no
field.

Druks checks a filled value as it checks an answer of a script. A value that
does not fit fails the workflow, and the failure names the step and the output.
A value that is null, missing or an empty text fills nothing. The workflow
fails when the output is not `optional`. In a map, Druks leaves out the field
that the template does not fill. A plan with a known `code` then keeps its
`summary` if the template gives no summary. A new plan has an empty summary.
A filled value goes where an answer goes.

A `run` step runs its script in a box of its own: with `bash`, or with
`python3` when `shell` is `python`. Nothing on disk passes from one step to the
next. The script reads one JSON object on stdin:

```json
{
  "record": {"name": "acme", "plans": [{"code": "team", "summary": null, "tier": "team"}]},
  "workflow": {"subject": "Plans"}
}
```

- `record` holds the fields of the row by name. It is `null` when the workflow
  has no record. A link holds the fields of the linked row. A `many` field that
  lists a record holds its rows. A link inside a linked or a listed row holds
  the id of that row. A `file` field holds what the file is, as
  [A file in a row](#a-file-in-a-row) says.
- `workflow` holds the inputs of the workflow and the answers of the steps above it,
  by name.

The script prints one JSON object with the `outputs` of the step that have no
`value`, and writes
each other line to stderr. Druks checks the answer: each name, each type and
each limit. An output that the script leaves out fails the workflow, unless the
output is `optional`. A step with no `outputs` can print nothing. Each answer
stays in the workflow, and a later step reads it as `workflow.<name>`. After
Request changes, the new answer of the step takes its place.

Druks reads the row before the step starts. When the step ends, Druks writes
an answer to the field of the same name only if the answer differs from what
the step read. A null empties a field that held a value. With `repeat`, each
try compares its answer with what it read. Each try counts as one step for
writes, feed lines and [starts by a change](#a-change-of-a-row). A link field
takes the key of a row. A `file` field takes the path of a file in the box, as
[A file in a row](#a-file-in-a-row) says. The feed of the row shows one
"Fields written" line for each step that wrote fields, with the step and the
names of the fields, such as `score: stars`.

An answer named like a `many` field that lists a record saves its rows by the
key of the listed record. A row holds its key, and it can leave out each other
field. Leave out the guest field. A script can give back an approval as the
step read it or give null to empty it. A step cannot write an approval, even
on a new row. An agent leaves out each approval. For a key that the step
read, Druks writes only the fields that the step changed. A field that the
answer leaves out keeps its value. A row
with a new key is added, and each field that it leaves out is empty. Each other
row stays, so no answer removes one row. A key names a row only among the rows
of one owner row: the plan `team` of one Vendor and the plan `team` of another
Vendor are two rows. A key twice in one answer fails the workflow. When the
listed record has no key, the answer replaces the rows of the owner row, and a
field that a row leaves out is empty. A row that lists rows itself saves them
by the same rule, and a list that is null or left out changes no row. The step
saves its fields and its rows together, or none of them. The feed line gives
the count of each change, such as `research: plans (1 added, 1 updated)`.

To remove rows, name the list in `remove` and give a condition in `where`.
Here `tier` is a workflow input. The step removes each plan of that tier that
has no summary.

```yaml
steps:
  - name: drop_plans
    remove: plans
    where: "{{ not row.summary and row.tier == workflow.tier }}"
```

Druks reads `where` as a boolean, once for each row in `record.plans`.
It reads the same values as `when`, and `row` holds the fields of that plan.
Druks removes each row for which `where` gives true. If another run already
removed the row, the step does nothing for that key.

As with **Remove**, Druks stops the live runs of each row and of the rows it
lists. Postgres deletes all these rows together or none of them. The feed line
gives the count, such as `drop_plans: plans (1 removed)`. If no row goes, the
step writes no feed line.
Each removal changes the list on the owner row. In
[`onRecordChange`](#a-change-of-a-row), name `Vendor` or `Vendor.plans`
to start a workflow when a plan leaves this list.

A script can print a whole row or only its key and the fields that it changes.
In the example on stdin, the plan has a null `summary` and the tier `team`.
The script can print this row to change only the tier.

```json
{"plans": [{"code": "team", "summary": null, "tier": "enterprise"}]}
```

If another run wrote a summary after the step read the plan, that summary
stays. Only the change of `tier` counts as an update of the plan. Druks starts
no workflow for `summary`. The same rule applies to an instruction, a `call`
and a step with only `value` outputs. A step with `uses` reads only its
inputs, so Druks writes each answer of that step.

The workflow fails, and the failure names the step, when the script exits with an
error, or when a step with `outputs` prints no JSON or an answer that does not
fit them. The failure holds the end of stderr, and the step writes no field. The timeout of
a step is 10 minutes for each try.

An `instruction` step calls the instruction of the file that it names, once.
The prompt reads `record` and `workflow` with the values that the JSON above
holds. The agent answers in a box of its own, and Druks checks the answer
against the outputs of the instruction. An answer goes where the answer of a
script goes: to the field with its name, or else it stays in the workflow. An
optional output that the agent leaves empty changes nothing, unless the step
answers again after Request changes. Druks fills each output of the instruction
that has a `value` after the answer, so its template also reads the answer of
the agent as `workflow.<name>`:

```yaml
instructions:
  - name: discover
    prompt: "Find the plans of {{ record.repo }}."
    outputs:
      - {name: questions, type: text, many: true}
      - {name: asked, type: number, value: "{{ workflow.questions | length }}"}
      - {name: report, type: markdown, label: Vendor report}
workflows:
  - name: research_vendor
    record: Vendor
    steps:
      - {name: scout, instruction: discover}
      - {name: enrich, needs: [questions], instruction: discover}
```

For an output that lists a record, an agent gives each field of each row
except a guest field or an approval. To let the agent give only some fields,
name them in `writes` of the output of its instruction. Each row of the
answer holds its key and those fields. Each other field keeps its value. A row
with a new key is added, and each other field of it is empty. A later step
reads in `workflow.plans` only what the agent gave. Here the agent gives only
the `code` and the `tier` of each plan:

```yaml
instructions:
  - name: tier_plans
    prompt: "Give each plan of {{ record.name }} its tier."
    outputs:
      - {name: plans, writes: [tier]}
```

Druks keeps the `markdown` output of an instruction as the document of the
call, under the `label` of the output, or else under its name. The page of a run
with no record shows the document of each call of the run, and the `text` answer of
each of its steps. It also shows the `markdown` answer of a step that runs a script. When two steps
of a run call one instruction, the second call goes on in the agent session of
the first, so `enrich` knows what `scout` found. A step that must start fresh
names another instruction. The call waits for quota as each instruction call
does.

The page of a run with no record also shows the steps of the workflow, in the
order of the file. Each step has one state:

| State | When |
| --- | --- |
| Finished | The step saved its answer, or a person answered its `ask`. |
| Skipped | Its `needs`, its `when` or its `actor` skipped the step. The step where a workflow finished early is also skipped: an `ask` with nothing to ask, or a wait for a sign-in that a person stopped. |
| Running | The workflow runs and is at this step. |
| Waiting | The workflow waits at this step for a person. |
| Failed | The workflow failed in this step. The step shows why. |
| Cancelled | The workflow was cancelled at this step. |
| Not reached | The workflow did not get to this step. |

A step shows each value that it gave, and each try of a step with `repeat`. A
text of more than one line opens under its label, and so does a list of such
texts. A `text` answer that the page shows in full is not shown again in its
step. A `uses` step on a Workflow file shows each workflow that it started, with
a link to its page and, with `forEach`, its item. It also shows each start of
`forEach` that Druks refused, with the reason. A step that an agent answers shows the transcript of each of its calls.
After a request for changes, the steps that the workflow does again show only
what they do now. A workflow that failed outside a step shows why above the
steps.

Druks reads the steps from the file as it is now, and matches each step by its
name. So, after a change of the file, a workflow that ended before the change
shows a step with a new name as not reached.

A `uses` step runs a Step file inside the run, as one step. A Step file holds
a step that two or more workflows use: a script in `run`, or a `prompt` with
its `skills`. It brings its own `secrets` and outputs:

```yaml
# wrangler-deploy-repo.yaml
apiVersion: druks/v1
kind: Step
name: wrangler-deploy-repo
inputs:
  - {name: repo, type: repository}
  - {name: branch, type: text, default: main}
outputs:
  - {name: url, type: text}
secrets: [mailgun.api_key]
run: |
  ...

# in an App file
steps:
  - name: publish
    uses: wrangler-deploy-repo
```

A Step file reads only its inputs, so it runs the same in each workflow that
uses it. Each input takes the value with its name: a value of the run, or
else a field of the record. An input with no value takes its `default`. A
required input with no value fails the run, and so does a value that does not
fit the input. The failure names the input. To skip the step instead, put
`needs` or `when` on the `uses` step. The
script reads `{"record": null, "workflow": {...}}` on stdin, and a prompt
reads `workflow.<name>`. `workflow` holds the inputs, `started_at` and
`since`. A `repository` input holds the name of the repository as a text: a
Step file runs in the checkout of the run, as
[A run in its repository](#a-run-in-its-repository) says.

Druks checks the answer against the outputs of the Step file. An answer goes
where the answer of a script goes: to the field with its name, or else it
stays in the run. A Step file with a `prompt` is one instruction call, as an
`instruction` step is, and its instruction has the name of the file. When two
`uses` steps of a run name one such file, the second call goes on in the agent
session of the first.

A `uses` step can also name a Workflow file, as a job in GitHub Actions calls
a reusable workflow:

```yaml
# osv-scan-dependencies.yaml
apiVersion: druks/v1
kind: Workflow
name: osv-scan-dependencies
runs:
  onDemand: true
inputs:
  - {name: repo, type: repository}
outputs:
  - name: findings
steps:
  - name: scan
    run: |
      ...
    outputs:
      - {name: findings, type: markdown}

# in an App file, on a record with the field `repo`
workflows:
  - name: review_peer
    record: Peer
    runs:
      onSchedule: "0 6 * * 1"
    steps:
      - {name: scan, uses: osv-scan-dependencies}
      - {name: report, instruction: report}
```

The step starts that workflow as a run of its own, for the same person, and
waits for it. The inputs of the Workflow file come from the record and the
run, by name, and its outputs go back by name, as for a Step file. Here
`report` reads `workflow.findings`. An output that the called workflow did
not give fails the step, unless the output is `optional`. So an app names a
workflow of the installation and never copies it: the workflow keeps its name,
its runs and its schedules.

When the called workflow fails, or a person stops it, the step fails its
workflow, and the failure names the called workflow and its run. A retry
starts the called workflow again.

A stop of the caller also stops the called workflow, when it has not ended, and
each workflow that this one called in the same way. Each of them stops as a
workflow that a person stops: its question closes, its agent call ends, and it
records the reason of the stop. A called workflow that finished keeps its
result. The stop goes down only. A stop of the called workflow alone leaves
its caller to fail, as above. The stop also leaves each workflow that the
caller started with no wait for its result, such as a workflow that
`onWorkflowFinished` or a change of a row starts. Druks offers no **Retry** for
a stopped workflow. Start the caller again, and its step starts the called
workflow again.

A `uses` step on a Workflow file takes `forEach`. It names one input of the
Workflow file, and gives a template that gives a list. The step starts the
workflow of the file one time for each item of the list:

```yaml
steps:
  - name: review
    uses: review-a-change
    forEach:
      reviewer: "{{ record.reviewers }}"
  - name: report
    instruction: write_report
```

The step starts all the workflows at the same time, each with one item as the
input `reviewer`. Each other input comes by name, as without `forEach`. The step
has no key that limits how many workflows work at the same time. An empty list
starts no workflow. A template that gives no value, such as an output of a step
that Druks skipped, gives no list, and the step fails its workflow. Name such a
value in the `needs` of the step.

Each output of the Workflow file gives one list under its name: the value of
that output from each called workflow, in the order of the list, and not in the
order in which the workflows finish. So `workflow.findings` holds one value for
each reviewer, and the value at a place belongs to the item at the same place. A
workflow that gave no value for an optional output has a null at its place. With
an empty list, each output is an empty list.

An output that has `many` itself gives one list too: the step joins the lists
of the called workflows, in the order of the list. So two reviewers that give
`["typo", "no test"]` and `["slow query"]` give
`["typo", "no test", "slow query"]`. That list does not say which workflow gave
an item, and it has no null. When the caller needs the owner of each item, give
the Workflow file one more output with no `many`.

A template reads a list with a null, and the questions of an `ask` step leave
the null out. The check refuses each other reader of such a list, because it
takes no empty item: a `many` input of a later `uses` step, the table of an
`ask` step, the edit form of an `editable` field with the name of the output,
and an output of a Workflow file. Remove `optional` from the output of the
called Workflow file when one of them must read the list.

The list is a value of the workflow as each other value, and its type is the
type of the output with `many`. Druks saves it to a field of the record with the
same name, which must be a `many` field of the type of the output. The Workflow
file can give an output with the name of the input that `forEach` names, so
that the caller gets the items as a list.

When a called workflow fails, a person stops it, or Druks refuses its start, the
step waits until each other called workflow has ended. Then the step fails its
workflow, and the next step does not run. The failure names the step, the
Workflow file, and each item whose workflow did not finish, with its reason.
**Retry** of the calling workflow starts again only the called workflows that
did not finish. It keeps the result of each one that finished.

A stop of the calling workflow stops each called workflow that has not ended,
as without `forEach`. A called workflow that finished keeps its result.

When the `requestChanges` of an `ask` step runs the step again, the step reads
the list as the list is then. It starts one workflow for each item, also for an
item whose workflow finished before the request. The new list of each output
takes the place of the earlier list, in the workflow and in the row.

An `ask` step asks a person and waits:

```yaml
steps:
  - {name: scout, instruction: discover}
  - {name: clarify, ask: [profile, questions]}
  - {name: enrich, instruction: discover}
```

Each item of a `many` text that `ask` names is one question with a text box.
Each other value is context above the questions: Druks shows a `markdown` as
`ui.Markdown`, a `text` as `ui.Text`, a `file` as the page of a row shows it,
and rows as a `ui.Table` with one column for each plain field. The title
replaces the key. An empty value
shows nothing. Druks reads each name as a
`needs` name: a value of the workflow, or else a field of the record. The workflow waits
on the page of the record, and Druks tells the account of the workflow, as for each
run that waits. A workflow with no record, in an App file or a Workflow file, waits
on the page of its run. Druks asks the account of the workflow in the chat of the
workflow, with its buttons where the chat shows them, or else with a notice. Only that person or an admin answers, also in a
chat. A
[workflow on a sign-in](#a-workflow-on-a-sign-in) runs as the person who signed in,
so that person gets the question, and only that person sees it. The person sees
the context and one question at a time, on the page and in Slack. Next shows the next question, and Back shows the question
before with its answer. In Slack, Next and Back change the same message. Stop
is on each question, and the last question has Continue in place of Next.
Continue sends every answer together, and the workflow sees none before it. A step with context and no question
shows the context with the controls.

After Continue, each later step reads `workflow.answers`: one text for each
question, in the order of the questions. A question that the person left empty
gives an empty text. A later `ask` step replaces `workflow.answers`. After
Stop, the workflow ends there as finished, and the feed of the row shows a "Run
stopped" line with the name of the step and of the person. The steps below do
not run, and the workflow returns the outputs that it wrote so far. When each value
that `ask` names is empty, Druks asks nobody, and the workflow ends there as
finished too, with no line on the feed. To go on with the steps below
instead, put `needs` on the `ask` step: a skipped step does not end the workflow.

Only an `ask` step takes `approves`. It names an
[approval field](#an-approval-in-a-row) of the record. Include each field
that the approval covers in `ask`. Druks groups consecutive plain values
in a list of facts with the field labels. For a single `time`, the page
shows the day and the hour in your time zone. A question that names a field
with [`preview`](#a-preview-of-each-account) shows each account of the field
as its service shows it.
The question reads Approve in place of Continue, and Reject in place of Stop.

The person who answers can change a text of the question before Approve. Such
a text is a `text` or a `markdown` field of the record with `editable: true`
that the approval covers, with one value and no `choices`. The page shows the
text with the label of the field and Edit. Edit opens a box with the text, and
Cancel shows the text of the question again. In Slack and in Teams, the
message shows the text, and its last question has a box with the text before
the note. Slack takes at most 3,000 characters in a box. For a longer text,
its message has no box, and the person approves on the page. Druks refuses
Approve with an empty box and with a text that is longer than the field takes.
A changed text is not an item of `workflow.answers`. It does not pass the
steps above the question again, so put a check that must hold for the final
text below the question.

Only an `ask` step takes `requestChanges`. It names a step above it in the
same workflow:

```yaml
steps:
  - {name: research, instruction: vet}
  - {name: draft, instruction: write_mail}
  - {name: review, ask: [message], approves: approval, requestChanges: draft}
```

The question then has Request changes too, for a person who wants another
draft. The person writes a note with it. On the page, Request changes opens
a box for the note, with Send request and Cancel. In Slack and Teams the
message has a Note input, on the last question. Druks refuses Request changes
with no note. After it, Druks saves no approval, and the feed of the row shows
a line with the name of the step, the person and the note. The workflow then
does each step again from `draft` down to `review`, reads the `needs` and the
`when` of each again, and asks the person again. A person can request changes
any number of times.

When a step runs again, its new answer takes the place of its earlier answer
in full. An output that it leaves out or gives as null this time becomes empty,
in the workflow and in the row. If the workflow has an input with the name of
the output, the workflow has the value of that input again. A step that is
skipped this time loses what it gave the time before. Druks empties a value
only after the step answered or was skipped, so the step still reads the note
and the earlier text, as `record.<field>`. Druks never empties the key field of
the row, and a listed record with a key keeps its rows, as after each answer.

Each step of a workflow with `requestChanges` reads the note as
`workflow.note`, so the prompt of `write_mail` can hold `{{ workflow.note }}`.
The note is null until the first request, and each request replaces it. A
prompt shows a null as an empty text. A step that is only for a later draft
takes `needs: [note]`, or `when: "{{ workflow.note is not none }}"`. The check
refuses `once: true` on a step from the named step down to the `ask` step, and
an input, an output or a field of the record named `note` in such a workflow.

A step with a script, or with only `value` outputs, is two checkpoints of the
run: `<kind>.step.<name>` holds what the script printed, and
`<kind>.step.<name>.write` holds what the step wrote. A `call` step is two
checkpoints too, and `<kind>.step.<name>` holds the answer of the call. For a
`remove` step, the first checkpoint holds the keys of the rows to remove. The
write uses these keys without reading `where` again. An `ask` step is the
checkpoint `<kind>.step.<name>.read`, and the workflow then waits on the gate
`ask`. With `approves`, the checkpoint `<kind>.step.<name>.write` saves the
approval after Approve. A step with `actor` starts with one more checkpoint,
`<kind>.step.<name>.actor`, which holds the sign-ins that the step acts with.
An `instruction` step, and a `uses` step on a Step file with a `prompt`, is
three: `<kind>.step.<name>.read` holds what the step read and whether its
`needs` or `when` skipped it, `<kind>.step.<name>` holds the answer of the
agent, and `<kind>.step.<name>.write` holds what the step wrote. A `uses` step
on a Workflow file is two: `<kind>.step.<name>.read` holds the start of the
called workflow, and `<kind>.step.<name>.write` holds what the step wrote.
With `forEach`, the read holds one start for each item, and
`<kind>.step.<name>.for_each` holds the starts that Druks checked. In a
workflow with no repository, a step with a GitHub sign-in whose answer is from
an agent has one more checkpoint, `<kind>.step.<name>.github`, which holds the
entry that gives its box the GitHub token.
A step with `announce` ends with one more checkpoint,
`<kind>.step.<name>.announce`, which holds the sentence. After Request changes,
a skipped step that takes back what it gave before is one checkpoint more:
`<kind>.step.<name>.left_out` holds the names of those values and empties them
in the row. A recovered run does not run a finished step again, and a step that
the workflow skipped stays skipped, also when its need has a value by then. So a
run that stopped after the agent answered does not call the agent again. A
step that was running when Druks stopped runs again, in a new box, so write a
script that can run twice. A `call` step that was running calls the service
again unless it has [`once: true`](#a-step-that-calls-a-client). When the last
step ends, the workflow returns the `outputs` that it wrote. When a chat
started the workflow, Druks gives that result to the agent of the chat.

With `repeat`, each try has its own checkpoints for the answer and the write.
The write also keeps the result of `until`. Each wait has its own checkpoint.
On replay, Druks skips each finished try and each finished wait.

Druks makes one table class for each record of the file, as a Python app
writes in `models.py`. The table is `<app>_<record>`, with the record name in
snake case. A record with [a page for each row](#the-page-of-a-row) is a
`StoredSubject`, and each other record is a `Model`. Each field is one column
with the name of the field. A field is not an attribute of the class, so code
of the `python` package writes and reads a row by the field names through the
table of the class, such as `insert(Peer.__table__).values(repo=...)`:

| Field | Column |
| --- | --- |
| `text`, `markdown`, `slug`, `repository` | Text. `choices` add no constraint. |
| `number` | A number. 12 stays 12, and 1.5 stays 1.5. A [counted field](#a-number-that-druks-counts) has no column. |
| `boolean` | True or false. |
| `time` | A time in UTC. |
| `agent` | Text: the slug of a public agent. A save refuses each other value. |
| `user` | The id of one account, which links the account. An action and a step read and write the username. |
| `guest` | Text or null. See [A guest in a row](#a-guest-in-a-row). |
| `file` | The id of one stored file, which links the file. See [A file in a row](#a-file-in-a-row). |
| `approval` | One JSON column holds the username, the time and the values that the person saw. See [An approval in a row](#an-approval-in-a-row). |
| A record | The id of one row of that record. |
| A service that people sign in to | The id of one sign-in to that service, which links the sign-in. See [A row that holds a sign-in](#a-row-that-holds-a-sign-in). |
| [A service that lists accounts](#a-service-that-lists-accounts) | Text that holds the ID of one account. With `many`, a list of IDs. |
| `many` with a plain type | One JSON column that holds the list. A field with no items holds an empty list, never null. A list of times holds each time as its text in UTC, and Python reads each one back as a time. |
| `many` with a record | No column. The listed record has one column `_<record>_id` for each record that lists it, and each row names the row that holds it in one of them. |

The `key` field must have a value, and no two rows have the same key. The key
of a listed record is unique only among the rows of one owner row. Each other
column can be empty. See [The page of a row](#the-page-of-a-row) for the name of a row.

Druks makes one add action for each record that a workflow of the file works
on. The action is the route `POST /api/<app>/actions/records/<record>/add`,
with the record name in snake case, and the tool `<app>_add_<record>` for
agents. The text of the tool is "Add a Vendor.", then the `description` of
the record, and then the workflows that the add starts: "The add starts:
research_vendor." Each operator who can use the app can add a row. A record with
`saves` has no add action, because only its events add rows.
With `saves.in`, an event can add a row to a list, as a step can. The actions on a
row whose key is a sign-in are only for the person who signed in: see
[A row that holds a sign-in](#a-row-that-holds-a-sign-in).
All generated actions limit [a guest](#a-guest-in-a-row) to their own rows.
No action takes the guest field as an argument.

The add takes the title field if the record has one. Otherwise it takes the
key field if present. It also takes the inputs of each workflow that
runs `onRecordAdd` on the record, with the types and the limits of the table
above. An input that one of these workflows requires is required. An input
that the call leaves out takes its `default`, a required one too, or else stays
empty. An input
that is not required and holds an empty text stays empty. An input
named like a field gives the value of that field. Druks checks each other
input and gives it to the runs that the add starts, and does not keep it in
the row. An input that holds rows of a record is not in the
add. The `help` of the title or key field, of an input, or of the field that
gives the type of the input, is the description of its argument in the tool.

The value of a field that links to a record is the key of one row of that
record. When the record lists this record in a `many` field, the new row also
joins the list of that row. A value outside the choices or the limits, or a
key that names no row or more than one row, is a 422 that names the field, and
Druks makes no row. A duplicate key gives a 409. If Druks made the key from
the title, it marks the title field. The key of a listed record is taken only
among the rows of its owner row.

Druks asks GitHub about each `repository` value of the body: the title or key field,
and each input of the type `repository`. A `many` value is read name by name.
When the GitHub App of the installation covers the repository, Druks reads it
through the App. Else Druks reads it with no token, which works for a public
repository, also when GitHub is not connected. The row keeps the name as
GitHub spells it, so `ACME/Site` becomes `acme/site`, and a renamed repository
takes its new name. So one repository is one key, and the row gets the events
of GitHub, which carry that name. When GitHub finds the repository through
neither read, the add is a 422 that names the repository: it does not exist,
or it is private and the GitHub App of the installation is not installed on
it. The message names the App, or says to connect one when the installation
has none. Each other answer of GitHub is a 502 that names its status, and so is no
answer.
Druks reads before it writes, so a refused add makes no row and starts no run.
Druks does not ask GitHub about a repository that an event saves, that an
agent or a script answers, that an event or a finished workflow gives to a
start, or that a person answers to an `ask` step. Nor does it ask about a
repository inside the `fields` of an input, in a row of a record, or in the
key that a link gives. Such a value only has the form `owner/name`. A run reads
its repository again when it starts, as
[A run in its repository](#a-run-in-its-repository) says.

After the add saves the row, it starts one run of each workflow that runs
`onRecordAdd` on the record, in the order of the file. Each run starts as the
account that added the row, and gets the inputs that its workflow declares.
The row and the runs are one transaction: when the add fails, Druks makes no
row and starts no run.

Druks reads the `needs` of each of these workflows as the start action does.
When one is empty, the add starts no run of that workflow. This is no failure:
the row stays, the other workflows start, and the add answers 201. Druks makes
no failed run for that workflow, and nothing starts it later by itself. A
person starts it when it also runs `onDemand`, or another start of the
workflow does.

The add, edit, remove and start actions return a `message` for the
[bar on the page](druks-ui.md#actions-and-links). The add, edit and remove
name the row as its page does. They say "added", "saved" and "removed".

The add answers 201 with the `id` and the key of the new row. `started` holds
each workflow that started, with the id of its run. `not_started` holds each
workflow that did not start, with its empty needs. Both lists are always in
the answer:

```json
{
  "id": 12,
  "key": "getdruks/druks",
  "message": "**getdruks/druks** added.",
  "started": [{"workflow": "research_vendor", "run": "0197c2f4-6f0e-7c3a-9d53-2f1f5a1f0b11"}],
  "not_started": []
}
```

A workflow `compare_peer` with `needs: [product.profile]` does not start on a
Peer whose product has no profile. The answer of that add holds
`"not_started": [{"workflow": "compare_peer", "row": 12, "needs": ["product.profile"]}]`,
with the id of the row in `row`.

A new row that joins the list of a row changes that row. The add then starts
the workflows that the change starts, as [a change of a row](#a-change-of-a-row)
says, but none on the new row: `onRecordAdd` is the start for the new row. The
answer names these runs in the same `started` and `not_started`.

Druks makes one edit action for each record with an `editable` field. A `many`
field that lists a record is not in the edit. The action is the route
`PATCH /api/<app>/actions/records/<record>/<row_id>/edit` and the tool
`<app>_edit_<record>`, with the text "Edit a Vendor." and then the
`description` of the record. The `row_id` is the id of the row. The body holds
only the `editable` fields, and each one is optional. A field that the call
leaves out keeps its value. A field given as null or as an empty text becomes
empty, except a key. Druks writes only the columns of the fields that the call
gives. A link field takes a key, as in the add, and the row moves to the list
of the row that the key names. A key that a row of that list has is a 409. A
field that is not `editable`, or a value that the add would refuse, is a 422.
Druks asks GitHub about a `repository` value that the edit gives, as the add
does. An `id` that names no row is a 404. A step can write the same field
later, and the last write wins.

The edit writes only the fields whose value differs. A link that names the row
that it names already, and a time that is the same instant in another offset,
are no change. The edit then starts the workflows that its change starts, as
[a change of a row](#a-change-of-a-row) says. When it moves the row to the list
of another row, it also changes the row that listed it before and the row that
lists it now. The edit and its runs are one transaction. The edit answers 200
with `id`, `message`, `started` and `not_started` as in the add. An edit that
changes nothing answers both lists empty.

Druks makes one remove action for each record that a workflow of the file
works on, a record with `saves` included. The action is the route
`DELETE /api/<app>/actions/records/<record>/<row_id>` and the tool
`<app>_remove_<record>`, with the text "Remove a Vendor." and then the
`description` of the record. The remove first cancels the live runs of the row
for each workflow of the record, the going run and the runs that wait. It also
cancels the live runs of each row that Postgres deletes with it: the rows that
the row lists, and the rows that they list. Then it deletes the row, and
Postgres empties each link to it. DBOS cancels a run at once, outside the
transaction of the delete, so a run stays cancelled when the delete fails.

A removed row that a row lists changes that row, and the remove starts the
workflows that the change starts, as [a change of a row](#a-change-of-a-row)
says. A row that Postgres deletes with the row, and a link that Postgres
empties, change nothing. The remove answers 200 with `message`, `started` and
`not_started`, as in the add.

Druks makes one list action for each record of the file. The action is the
route `GET /api/<app>/actions/records/<record>` and the tool
`<app>_list_<record>`, with the text "List the rows of Vendor." and then the
`description` of the record. An agent reads the id of a row there, and gives
it to the edit, the remove and the start. The list reads only. It answers
`rows`, newest first by id, and `next_cursor`:

```json
{
  "rows": [
    {
      "id": 7,
      "key": "acme/billing",
      "owner": null,
      "fields": {"repo": "acme/billing", "stage": "watched"}
    }
  ],
  "next_cursor": null
}
```

`key` is the stored key of the row, and null for a record with
no key field. `fields` holds each field by its name. A link holds the `id`
and the `key` of the linked row, or null. A `many` field that lists a record
is not in `fields`: the list of that record gives its rows, and `owner` gives
the `record`, the `id` and the `key` of the row that lists each one. A
`markdown` field is in `fields` only when the call gives `key`, so a list of
many rows stays short. For a guest, a link or an `owner` that names a row
the guest cannot see is null.

The call takes these arguments, each optional:

- `limit`: at most this many rows, from 1 to 200. With no `limit`, the list
  answers 50 rows at most.
- `before`: only the rows older than this id. Give the `next_cursor` of the
  last answer to read the next part. `next_cursor` is null when no older row
  is left.
- `key`: only the rows with this key. The key of a listed record is unique
  only among the rows of one owner row, so a key can give more than one row.
- `search`: only the rows whose key holds this text, in small or capital
  letters.

A record with no key field takes no `key` and no `search`, and an argument
that the list does not take is a 422.

Druks makes one start action for each workflow that runs `onDemand`. A
workflow with no `onDemand` has no start. For a workflow on a record, the
action is the route
`POST /api/<app>/actions/records/<record>/<row_id>/workflows/<workflow>/start`,
and the workflow works on that row. For a workflow with no record, it is
`POST /api/<app>/actions/workflows/<workflow>/start`. The tool is
`<app>_start_<workflow>`, with the text "Start research_vendor on a Vendor."
and then the names of the inputs: "Inputs: subject, from, count, brief." Each
operator who can use the app can start the workflow. A guest can start it
only on their own row. The workflow runs as the calling account.

The body holds the inputs of the workflow, as in the add. An input that the
call leaves out takes its `default`, a required one too, or else stays empty.
An input that is not required and holds an empty text stays empty. A start that requires
no input takes no body. An input named like a field of the record is never
required and takes no `default`: the row has that field. The start does not
write an input to the row: the workflow does, in its first checkpoint. A link input takes a key, and a key that names no
row or more than one row is a 422. Druks asks GitHub about each `repository`
value that the start gives, as the add does, and the workflow gets the name as
GitHub spells it.

Before the start, Druks reads each name of `needs`: the input of the call, or
else the field of the row. A name with a dot, such as `product.profile`, goes
through the link that the call gives, or else through the link of the row. A
value is empty when it is null, an empty text, an empty list or `false`; `0` is
a value. A `many` field that lists a record is empty when it lists no row.
When a name is empty, the start is a 422 that names each empty one, and no run
starts. Druks gives `started_at` and `since` to the workflow, so the start does not
read them. An `id` that names no row is a 404.

A row has one going run of a workflow at a time. A start on a row with a going
run makes a run that waits, and the feed shows it as scheduled. A run that waits
has not read its row yet: it reads the row when it begins. So a start with no
inputs, such as a change, a tick or a time, gives the run that already waits on
the row and starts no new run. A start with inputs makes a run of its own, and the
runs wait in the order of their starts
([A start by an event](#a-start-by-an-event)). A retry has read its row, so no
start joins it. When the going run ends, the next waiting run goes. While a run
goes, it gives the status of its workflow on the row,
and an answer to its question goes to it. A start on another row, or of another
workflow on this row, does not wait. The start answers 202 with the `id` of the
run and a `message`, also when the run waits. The message names the workflow
by its label and gives the row when the workflow has one.

```json
{
  "id": "0193f1d2-7c4e-7a10-9b5e-3f2a1c8d9e01",
  "message": "**Research vendor** started for getdruks/druks."
}
```

`druks init-db` makes and changes these tables. An App file has no migration
files: the command compares the tables in the database with each enabled App
file, after the migrations of Druks and of each Python app. The changes of one
run are one transaction, so a refusal changes no table:

| Change of the file | What `druks init-db` does |
| --- | --- |
| A new record | Makes its table. |
| A new field | Adds its column. |
| A `many` field with a plain type | Adds its column, or makes its old column required, such as a kept one. Each row with no list takes an empty list. |
| A removed field | Keeps the column and its data. The column can be empty and is not unique. Each run logs the column. |
| A removed record | Keeps the table and its data. Each run logs the table. |
| Another type, such as `number` to `text`, or a plain type to `many` | Refuses the change. Put the old type back, or give the field a new name. |
| A field that links another record | Refuses the change. Put the old record back, or give the field a new name. |
| A record field that changes between one value and `many` | Keeps the old column, as for a removed field, and adds the new one. |
| `choices`, or a change between `text`, `markdown`, `slug` and `repository` | Changes nothing, because each is a text column. |
| Another `key` field | Moves the unique rule to the new key. |
| The rows of a record get [a page](#the-page-of-a-row) | Adds `created_at` and `updated_at`, or makes the kept ones required again. Each row with no time takes the time of the change. |
| A [counted field](#a-number-that-druks-counts) with `days` ends at a record with no page | Adds `created_at`, or makes the kept one required again. Each row with no time takes the time of the change. |

When the rows do not fit a change, such as a new `key` field on a table with
rows, `druks init-db` changes nothing. The error names the app, the record and
the column. Change the rows, or put the file back.

A record cannot take the name of a subject of an installed Python app. Druks
then does not start, and the error names the file and the record.

Druks first runs the check of `druks check manifest` on the YAML files of the folder,
as one installation and without the lint. When the check refuses a YAML file, Druks does not
start, and the error holds every refusal with its file. Correct the file or
remove it.

An App file cannot take the name of an installed Python app. To turn an App
file off, set `[apps.<name>] enabled = false` in `druks.toml`. See
[Disabled apps and services](configuration.md#disabled-apps-and-services).
Druks loads an App file when it starts. After you change an App file, run
`druks init-db` and restart Druks. When the tables do not match a file, Druks
does not start. See
[The tables of an App file do not match the file](troubleshooting.md#the-tables-of-an-app-file-do-not-match-the-file).

### A guest in a row

A guest is a person outside the team who writes to a number or calls it.
An admin chooses [the apps a guest can use](chat.md#apps-a-guest-can-use) on each number.
Give the record one field of type `guest` to identify the person who owns a row.

```yaml
records:
  - name: Request
    fields:
      - {name: reference, type: text, key: true}
      - {name: sender, type: guest}
workflows:
  - name: review_request
    record: Request
    runs: {onDemand: true}
    steps:
      - {name: review, ask: [reference]}
```

A guest adds a row only to a record that a workflow works on and that has no
`saves`. The check refuses a guest field on each other record, because nothing
fills it.

When an account other than an operator calls a generated action, Druks gets
the guest from the account's conversation. Without a conversation that
identifies the person, Druks refuses the action.

1. On add, Druks fills the field with the guest's phone number. A call and a
   WhatsApp message from the same number identify one guest. Without a number,
   Druks uses the person's id on the source. Each call from a hidden number
   has a new id. A row that an operator adds has no guest.
2. A guest can list, edit and remove only their own rows. A start needs one
   of those rows. A link or an input that names a row by key finds only
   those rows. For each other row id, Druks answers 404.
3. Druks refuses all guest actions on a record without a guest field.
   It also refuses a guest's start of a workflow without a record.

A guest's change starts the workflows that listen for it, and a guest's
remove also removes the rows that the row lists, as for an operator.
The answer to a guest names only the runs and the rows of that guest's rows.
Workflow steps can read and write rows for any guest. A step reads the guest
field as text. No step or event can write it. A step cannot name it in `actor`.

### A number that Druks counts

A field with `count`, `sum`, `max` or `median` is a counted field. Druks
counts its number each time it shows a page, over the rows that the person
sees. No table holds it. Give the field `type: number` and one of the four
keys:

| Key | The number |
| --- | --- |
| `count` | How many rows the path gives. When the path ends at a field, how many different values that field has. |
| `sum` | The total of a `number` field. |
| `max` | The largest value of a `number` field. |
| `median` | The middle value of a `number` field, or the mean of the two middle values. |

```yaml
records:
  - name: Lead
    columns: [company, calls, minutes]
    fields:
      - {name: company, type: text, key: true, editable: true}
      - {name: stage, choices: [new, answered]}
      - {name: contacts, type: Contact, many: true}
      - {name: calls, type: number, count: contacts, where: {kind: call}}
      - {name: minutes, type: number, sum: contacts.minutes, days: 7}
  - name: Contact
    fields:
      - {name: code, type: text, key: true}
      - {name: kind, choices: [call, mail]}
      - {name: minutes, type: number}
```

The key holds a path. In a record, a path that starts at a `many` field of the
record that lists a record counts, for each row, over the rows that the row
lists. A path that starts at the name of a record counts over each row of that
record. A dot follows a `many` field of the last record, and the last name
can be a field of the last record. `sum`, `max` and `median` end at a `number`
field. That field can be a counted field too, but two counted fields cannot
count each other. A `count` ends at a field that holds one value, not at a
field with `many`. With no rows, a `count` is 0 and each other number is empty.

`where` keeps the rows of the last record of the path whose fields match. It
maps a field of that record to a text, a number, true or false. For a link, it
gives the key of the linked row. A value can also be one read of a field of
the row that holds the counted field, written as `"{{ record.<field> }}"`. To
match a link, read a link to the same record, or a `many` field that lists
it: the link then matches each row of the list. `days` keeps the rows that
Druks added in the last days of that number. When the last record is in a
list and has no key, the check refuses `days`: an answer replaces all the
rows of such a list, so each of them is new. The same is true when a record
above it in the lists is in a list and has no key, because its rows go with
the rows that list them. Give that record a key.

A list shows a counted field as a column. The page of a row shows it in
**Details**, or on top of the page when the `metrics` of the record name it. A
counted field takes no `editable`, `key`, `title`, `many`, `choices`, `minimum`
and `maximum`. A workflow and an event read and write only what a table holds,
so the check refuses a counted field in an input, an output, `needs`, `ask`,
`onRecordChange`, `saves` and each template of a step. The add, the edit and
the list action leave it out.

The app has `fields` too. Each is a counted field, and its path starts at the
name of a record, because the app has no row. `metrics` names the fields of
the app whose numbers Druks shows on top of Overview and of each list page:

```yaml
fields:
  - {name: leads, type: number, count: Lead}
  - {name: new_leads, type: number, count: Lead, where: {stage: new}, days: 7}
metrics:
  - {field: leads, description: "{{ app.new_leads }} new in the last 7 days"}
  - {field: new_leads, label: New this week}
```

An entry of `metrics` is the name of a field of the app, or a map with
`field`, `label` and `description`. Name each field once. With no `label`, the
number takes the label of the field. `description` is the small text beside
the number: a template that reads each field of the app as `app.<name>`. When
the template cannot give a text, such as a division by a number that is empty,
the text is empty.

A record whose rows have a page takes `metrics` too. The numbers then show on
top of [the page of each row](#the-page-of-a-row), above the question or the
failure. An entry names a field of the record that a list can show as a
column, counted or not, and shows its value for the row. **Details** leaves
that field out, unless a person can edit it there. A `description` reads the
row as `record.<name>`: each counted field, and each field that holds one text,
number, true or false, or time.

```yaml
records:
  - name: Lead
    metrics:
      - calls
      - {field: minutes, label: Minutes this week, description: "in {{ record.calls }} calls"}
```

### The home page of an App file

The `navigation` of an App file names records and app views in the order
of the column. Here each `Call` has a field `lead` of type `Lead` and a
number field `minutes`.

```yaml
navigation: [Lead, calls_by_lead]
views:
  - name: calls_by_lead
    label: Calls
    description: Each call, under its lead.
    table: {rows: Call, group: lead, sort: [-minutes]}
```

Name each entry once. A record in `navigation` has a list page.
Its rows must have [a page](#the-page-of-a-row).
A row has a page if a workflow works on the record or the record has an
`editable` field. When `navigation` is absent or empty, Druks uses the records
with a page that no record lists in a `many` field. The lists follow the order
of the file.

Each entry of `views` on the app gives a page. Give it a unique slug in
`name`. It gives the path, such as `/calls_by_lead`. Do not use a record name
or the path of its pages. The column shows a view only when `navigation` names
it. The column and the page title use `label`. With no `label`, Druks makes
one from the name, here "Calls by lead". The page shows `description` under
the title, if you give one, then the numbers of the app and the `table`. In
`rows`, name the record that gives the rows and columns. The table takes the
same `group` and `sort` as a record table. When `group` names a field, the
table has a title such as **By lead**. The page has no add button. A row opens
its page if it has one.

The app opens on **Overview** when `navigation` gives more than one page
or a workflow with no `record` runs `onDemand`. The column shows Overview
first. In this example, the next two links are **Leads** and **Calls**.

With one page and no such workflow, the app has no column. It opens on that
page. For a record list, if the person who opens the app sees exactly one
row, Druks opens that row instead. The list name in the path always opens
the list.

On Overview, **Needs you** lists the rows with a question for the
person who opens the app. It also lists each question for that person
that has no row page. The longest wait comes first. The table shows the
workflow label and the age of the question. **Review** opens the row.
If the question has no row page, **Review** opens the question.
Only the page of the row with the question shows the question card.
If another row lists that row, Druks does not add the other row to
**Needs you** for the same question.

**Failed** lists the rows whose [state](druks-ui.md#where-the-work-stands) is
**Failed**. It shows the state of each row and how long ago work stopped.
**Open** opens the row. A row that waits for someone else appears in neither
table.

Both tables show only rows the person can open, and each row as its list
shows it: its picture, its title as a link to its page and its small line.
The text of a failure replaces the small line. Druks hides an empty table.
When both tables are empty, Overview says "Nothing waits for you."

Below these tables, each record in the column with a `calendar` view gets
a table of what comes next, in column order. Its title is the label of the
time field and "next", for example **Follow up next**. It shows the next
five times from now, soonest first, under their day: the hour, the row as
its list shows it, and the state of a row that a workflow works on. With a
path, a row with two times from now is there two times. **Calendar** in
the head opens the calendar view of the list. A record with no time from
now gets no table.

Druks updates these pages with the dock, every 30 seconds while the window is
active:

- Overview.
- A list or an app view with the numbers of the app above it, or with more
  than 100 rows.
- A list or a tab in its calendar, chart or timeline view.
- A row page with a question card.
- Each list, app view, tab and row page whose rows can [name a row that they
  list](#the-page-of-a-row).
- Each list, app view, tab and row page of a record with a [counted
  field](#a-number-that-druks-counts).

The number on the app tile in the dock is the sum of the page counts.
Each visible row with a question for the person who opens the app counts
once, even if two workflows ask about it. It counts on the list page of
its record. If the record has no list page, Druks follows the rows that
list it and uses the first list page it finds. If no such page exists, the
row counts on the home page of the app.
Each question without a row page also counts on the home page of the app.
The column shows the number beside Overview and each record list. Druks
hides zero counts. The [Inbox](concepts.md#inbox) counts and lists each
question for the person, even on a row the person cannot see.

Each table shows the rows of its record, at most 100. By default, rows that
need an answer from the person who reads the list come first, then rows that
failed, then the other rows. Each group shows the newest movement first. The
higher row id comes first when two rows changed at the same time. A list of a
record whose key is a sign-in shows only the rows of the person who reads it.
A list updates while workflows work on its rows. When a `many` field of
another record lists the record, its rows are on [the page of the
row](#the-page-of-a-row) that lists them and on the list page of their record
if it has one.

`views` on a record gives the ways to show its list, on the list page and
on each tab that lists its rows. Give each kind once, with one key per entry.
For a plain table, write `table: {}`. With no `views`, Druks shows the default
table. With two or more views, a switch shows **List** (`table`), **Calendar**
(`calendar`), **Chart** (`chart`) or **Timeline** (`timeline`) in the order you
give them. The first view opens by default. Use `?view=<kind>` to open a view,
for example `?view=timeline`.

```yaml
records:
  - name: Lead
    views:
      - table: {group: stage, sort: [-follow_up_at]}
      - calendar: {time: follow_up_at}
    columns:
      - {field: company, description: "{{ record.note }}"}
      - calls
      - {field: calls.called_at, label: Call times}
    fields:
      - {name: code, type: slug, key: true}
      - {name: company, title: true}
      - {name: note, type: text, editable: true}
      - {name: logo, type: file, image: true}
      - {name: stage, choices: [new, answered]}
      - {name: follow_up_at, type: time}
      - {name: calls, type: Call, many: true}
  - name: Call
    fields:
      - {name: name, type: text, key: true}
      - {name: called_at, type: time}
```

For `calendar`, name a single `time` field in `time`. A path such as
`calls.called_at` gives the lead one entry for each different time
on the calls the person can see. The calendar shows all entries in
the weeks of the month, in that person's time zone. An entry of a row with a
question for that person says "Needs you", and an entry of a failed row says
"Failed".

For `chart`, give a `kind` of `line`, `bar`, `area` or `pie`. In `categories`,
name one field that holds a text, number or time. A `markdown` field gives no
category. In `series`, list one or more number fields, stored or counted, each
one time. A pie takes one series.

```yaml
records:
  - name: Product
    fields:
      - {name: name, type: text, key: true, editable: true}
      - {name: readings, type: Reading, many: true}
  - name: Reading
    views:
      - chart: {kind: line, categories: read_at, series: [stars, forks]}
      - table: {sort: [read_at]}
    fields:
      - {name: code, type: text, key: true}
      - {name: read_at, type: time}
      - {name: stars, type: number}
      - {name: forks, type: number}
```

A chart shows its rows in category order, smallest or oldest first. With
more than 100 rows, it shows the last 100.
Each row gives one point per series, even when two rows have the same category.
A time shows the day and time in the reader's time zone. Druks skips a row
if a series has no number for it. A pie skips values of zero or less. With no
point, the page shows the line of an empty table, such as "No Reading yet.",
in place of the chart.

For `timeline`, name one `time` field of the record in `time`. Druks skips
rows with no time and shows the rows oldest first. Each entry shows the day
and the hour, the full title and the small line of the row. The title opens
the page of the row if it has one. The list shows its last 100 rows, and a tab
each row that the row lists. With no entry, the page shows the line of an
empty table in place of the timeline.

```yaml
records:
  - name: LeadNote
    views:
      - timeline: {time: written_at}
    columns:
      - {field: text, description: "{{ record.author }}"}
    fields:
      - {name: code, type: text, key: true}
      - {name: text, title: true, editable: true}
      - {name: author, type: text}
      - {name: written_at, type: time}
```

`group` names one field or `status`. With `choices`, each value heads a group
in the order of the choices. A `time` field gives one group per day in the
time zone of the person who reads the list. The oldest day comes first. Put
that field first in `sort` with a minus sign to show the newest day first. A
group heading reads "Wed 30 Dec". Druks adds "Today · ", "Tomorrow · " or
"Yesterday · " for those days.

A field that links to one row of another record gives one group per linked
row. Druks orders the groups by the titles of those rows and uses the key when
a row has no title. The group heading opens the linked row if it has a page.
Rows with no value or no visible link come last in a group such as "No value
for Lead".

`sort` lists the fields that order the rows in each group or in the whole
list. Druks uses the next field when two values are equal. A minus sign
puts the largest value first. Give a counted field or a field that holds
one text, number, true or false, or time, each one time. A `markdown` field
cannot order rows. With no `sort`, each group keeps the default order.

On a record with a workflow, use `group: status` to group rows by the state
that they show. A row stands under its own state, also when it lists a row
that needs you. **Needs you** comes first, then **Failed**, then **Working**.
In **Needs you**, the questions for the person who reads the list come first,
the longest wait first, and `sort` orders the rest. The words of the field
with `status: true` follow in the order of its `choices`. Druks puts all other
words in alphabetical order after the choices. Rows with no word come last.

`columns` gives the columns of the list and their order. Each entry takes
one of three forms.

- Name a field or give `status` to show where the work on the row stands.
- Give a path such as `calls.called_at`. Start with a `many` field that
  lists rows. End at a field of those rows that holds one text, number,
  true or false, or time. The column takes the label of the last field.
  Druks shows each different value once, in order, as in "a, b and c".
- Give a map with `field` and an optional `label` and `description`. Give
  the name, `status` or path in `field`. The label replaces the title of the
  column. The description reads the row as `record.<name>` with the
  [same rules as a metric](#a-number-that-druks-counts). Druks shows one
  line under the value and cuts it to fit. If the template cannot give
  text, the line stays empty. `status` and a `many` field that lists rows
  take no `description`.

The description of the title field is the small line of the row. A record with
no title field takes it from its key. It also appears under the title on the
page of the row, and under a link to that row in **Details** when nobody edits
the link. When the row itself fails, each list and tab shows the reason in
place of the small line. When a row that it lists needs you or failed, the
line can [name that row](#the-page-of-a-row) instead.

Put `image: true` on at most one `file` field per record. Druks shows a small
copy before the title in lists, tabs and chips. If the file has no small copy,
Druks shows a mark for its kind. An empty square keeps titles in line when
only some rows have pictures.

A title field replaces the key. It keeps its place in `columns`, and comes
first when `columns` leaves it out. With no `columns`, the list shows the
title or key, then each other field in the order of the file, then `status`.
Only a record that a workflow works on has `status`. These default columns
leave out the field with `image: true`, because the picture before the title
shows it, and the field with `status: true`, because `status` shows it. To
show the name of the picture file, name its field in `columns`. A `markdown`
field has no column, because a cell holds one line. A record with no title or
key gets a first column that shows the record name and the id of the row, such
as "peer 3". Each cell shows its field:

| Field | Cell |
| --- | --- |
| `text`, `slug`, `repository`, `agent`, `choices` | The text. A text field with one HTTP or HTTPS address shows the address as a link here and in **Details**. |
| `number` | The number. |
| `boolean` | "Yes" or "No". |
| `time` | The day and the hour in the time zone of the reader, such as "Thu 17 Dec, 09:00". In a group for its day, only the hour, such as "09:00". In **Details**, a time less than 24 hours away also says how far away it was when the page opened, such as "in 14h" or "6h ago". A time with `editable: true` shows there as in [an in-place form](druks-ui.md#form). |
| `user` | The username. |
| `guest` | The phone number or id as text. The row also shows it as a fact. |
| `file` | The name of the file, which opens it. "The file is gone." when someone deleted the file. |
| `approval` | The username and the time while the approved values match the row. |
| The title or key | The name of the row, which opens [the page of the row](#the-page-of-a-row). |
| A record | The title or key of the linked row. It opens the page of that row if it has one. |
| `many` with a record | One chip for each row the reader can see. Each chip shows the title or key and links to the page of the row if it has one. A count such as `+2` opens the other chips. To show only a count, use a [counted field](#a-number-that-druks-counts) with `count: contacts`. |
| `many` with a plain type | The values, joined by commas. |

An empty value is an empty cell. The title of a column is the `label` of its
field. With no `label`, Druks makes one from the name: it turns each
underscore into a space and capitalizes the first letter, so `compared_at` is
"Compared at". Druks adds "s" to the record label for the list title. The table of an
`ask` step titles its columns the same way.

If the record has an add form, the list header has a button such as
**Add peer**. Druks opens a dialog on the list for short inputs, including
groups of checkboxes. Druks opens a separate page if the form asks for a file,
Markdown, a list with one value per line, rows or a sign-in.
A form of a record that has a field with
[`preview`](#a-preview-of-each-account) always opens on a separate page.

On a separate page, Druks shows the fields in body order in
[one card](druks-ui.md#form). Short fields can share a line.
**Cancel** closes the form without saving. After **Add peer**, the list
shows a message and the new row. If Druks refuses the add, the form keeps
your inputs.

If the add takes a link to the row that lists the record, the form also
goes on the page of that row. The form sends the add action of
the record, with one field for each value of the body of the add, in the
order of the body, as [Install an App file](#install-an-app-file) says. The
label and the `help` of each field are those of the body. A required value is
a required field, except a checkbox, which always sends true or false. A
`default` is the starting value. Each value takes the
field of its type:

| Value | Field |
| --- | --- |
| `text` or `slug` | A text box. |
| `repository` | A text box that shows `owner/name`. |
| `markdown` | A text editor that formats markdown. |
| `number` | A number box with the limits of the value. |
| `boolean` | A checkbox. |
| `time` | A date and a time, in the time zone of the person. |
| `choices` | A select of the choices. |
| `agent` | A select that shows the name of each public agent and sends its slug. With `many`, a list that takes more than one. |
| `user` | A select of the usernames of the users who can use the app. |
| `guest` | No input in the add or edit form. Druks fills the field. |
| `file` | [One file](druks-ui.md#uploadfield) of at most 25 MB. The field shows its name, size and a small picture for an image. You can replace or remove the file. |
| A record | A select that shows the title of each row and sends its key. |
| `many` with a plain type or `choices` | A text box with one value on each line. |
| A service that people sign in to | A select of your own sign-ins to the service. |
| A service that lists accounts | A select that shows account names and sends IDs. With `many`, you can select more than one account. |
| An input with `fields` | A table of rows, with a column for each field. With `many`, "Add row" adds a row up to `maxItems`. With no `many`, the table holds one row at most. An empty cell is null. |

An option of a sign-in shows and sends its login. When you have
no sign-in to the service, the select is empty and its help says so. Under the
form, a link such as "Connect a Gmail sign-in" opens the sign-in at the
service, and the service sends you back to the home page. The next time you
open the form, the new sign-in is an option. Anything you typed in the
form before is lost.

When a field of an input with `fields` has `fields` of its own, the list has
no form, because a form cannot hold rows inside a row, and a form that leaves
out a value would make an add that fails. A record with `saves` has no add, so
its list has no form either.

The header of Overview has a button for each workflow of the file with no
`record` that runs `onDemand`, in the order of the file. For one workflow, the
button shows its `label`, or "Start" and its name. For two, each button shows
the `label` or the name in words. For more, **Start** opens a menu. A workflow
with no inputs starts at once. For a workflow with inputs, a window opens with
one field for each input, as the add form has. Each field starts with the
`default` of its input. A link on the page lets you connect each sign-in that a
window asks for. A workflow whose inputs hold rows inside a row has no button,
and Overview says to start it from Chat.

**Recent** lists the five newest starts of these workflows that the person can
see. It shows the state and the time of each start. **Open** shows what the
workflow did, also after it ended.

When the `python` package of the file declares a page at `/`, that page is the
home page instead. A page of the package at the path of a list, such as
`/post` for `Post`, replaces that list page. When the home page shows the
list, Druks still builds it from the App file. Druks keeps the navigation
that the package gives the app.

### The page of a row

A row has a page at `/<app>/<record>/<id>` if a workflow works on its record
or the record has an `editable` field. A link to the row opens Overview.
The link to the row in the Inbox opens the same page. Only the person who owns a
sign-in can open the page of its row. For anyone else it says that no such
row exists.

```yaml
records:
  - name: Article
    label: Post
    fields:
      - {name: code, type: slug, key: true}
      - {name: name, title: true}
```

The `label` names one row. Here Druks shows "Add post", "Remove post" and
"Posts". With no label, Druks makes one from the record name.

Give at most one field `title: true`. It holds one text, slug or repository.
The default type for a title is text. Druks uses the title in lists, links and
messages, and as the title of the page. An empty or missing title shows the
key. With neither value, Druks shows the record name and the row id.

When a record has a title field, its add form asks for the title. Druks
keeps that text. Give the key a separate text or slug field without choices.
Druks makes its value from the title. It keeps letters and digits, uses
lower case and puts one hyphen between groups. "Pricing page" gives `pricing-page`. Druks marks the
title if the key exists, if the key is too long, or if the title has no letter or digit.

The path above the title links to the list page of the record, even when
another row lists this row. If the record has no list page, the path follows
the row that lists it. For example, "Posts / Launch video"
opens the list and the post. In an app with no column, the app name comes
first, as in "Peer Tracker / Products".

When no workflow works on the record, the page shows the fields on Overview
and the listed rows on their tabs. It has no state and no question.

On a record with a workflow, give one text field `status: true` to show its
value while no workflow gives the row a state. The field can have `choices`.
It cannot be a key, a title, a list or a counted field. The default columns
and **Details** leave the field out, because the state shows it. A field with
`editable: true` stays in **Details**, where **Edit** has its input.

```yaml
records:
  - name: Lead
    url: "{{ record.address }}"
    fields:
      - {name: company, type: text, key: true}
      - {name: stage, choices: [New, Won], status: true}
      - {name: address, type: text}
workflows:
  - name: review_lead
    record: Lead
    runs: {onDemand: true}
    steps:
      - {name: review, ask: [company, stage]}
```

`url` adds the link **Open on example.com** to the header of Overview for an
address such as `https://www.example.com/leads/3`. Druks writes the host
without a leading `www.`. The template reads the fields that the description
of a [record metric](#a-number-that-druks-counts) reads. If the result is not
one HTTP or HTTPS address, the page has no link. Put `urlencode` after a value
that can hold a space or a `#`, as in
`"https://example.com/search?q={{ record.name | urlencode }}"`. When the
template starts with a fixed text, that text starts with `http://` or
`https://`. Only a record whose rows have a page takes `url`.

The page updates when the [state](druks-ui.md#where-the-work-stands) of the
row changes. The state stands beside the title. An open question shows "Needs
you", and a failure shows "Failed". Neither has a workflow line. While a
workflow works on the row, the state is "Working", and the line names the
workflow and shows how long ago it started. After success, the line names the
last workflow to finish and shows when it finished. When the row has none of
these states, it shows the value of the field with `status: true`, if the
record has one.

A row can name a row that it lists. For example, a lead lists a reply named
Quote. When the reply needs you or failed, the line under the title of the
lead says "Quote needs you" or "Quote failed" and opens the reply. These words
stand in place of the small line, on the page of the lead and in each list and
tab. The state of the lead stays its own. The line names no reply while the
lead itself has a question, a failure or work in progress.

The line names one row: a question for you comes first, then a failure, in the
order of the tabs. Only the rows that the lead lists itself count, and only
the ones that you can see. Work in progress on a reply shows only on the
reply, and so does its question or failure card.

If the row is in **Needs you** for the person, Overview starts with a
[question card](druks-ui.md#gates) above the facts. The card has a warning
border. It shows the question, the material to review, the answer buttons
and when Druks asked. The counter shows the position of the row, for example
"1 of 2". **Previous** and **Next** open rows in the order of **Needs you**.
For a question that waits for someone else, Overview shows the usual
controls without the counter.

When Druks accepts an answer on the card, it opens the next row that waits.
After the last row, it opens the first other row that still waits. When no
other row waits, it opens the app home. The message names the row the
person answered. After an answer to an approval it says "**Launch video**
approved." or "**Launch video** rejected." After Request changes it says
"Changes requested for **Launch video**." After each other answer it says
"Answer sent for **Launch video**." For a question with no row, the message
names the workflow. If someone else answered first or the question changed,
the person stays on the page. Druks says that the question has an answer
already, or that it changed. It removes the question or shows the new one.

If work failed, Overview starts with the failure. On the left, Overview shows a
card for each nonempty `markdown` or `file` field. **Details** shows the facts
on the right. A link opens the page of the linked row.
A `markdown` field shows as formatted text under its label. A `file` field
shows under its label: an image, an MP4 video that plays in the page, or
else a link that opens the file. A file that someone deleted shows "The
file is gone."

Each `many` field that lists a record adds a tab in file order. The tab shows
the field label and the number of rows the reader can see in this list. The
tab uses the `views` of the listed record, with the same switch, and shows
only the rows that the row lists. The field label is the table title. Druks
shows the row count beside each table title. The table uses the `columns` of
that record and shows the same cells as its list: the picture, the small line,
the chips, and the reason when a row failed. Only a record that a workflow
works on has `status`. The table follows work on its rows. Select a row to
read its other fields at the side of the table. If the add form takes a link
to the owner, it appears below the view. The form has no field for the link to
this row, because it always sends this row.

If a workflow of this record has a step with `ask` or a step with `announce`,
**Activity** is the last tab. No key turns it on, and it has no count. It
shows what happened to the row, the newest line first, at most 200 lines. With
no line, it says "Nothing happened yet." Each line is one sentence with its
time:

- Druks asked a person, and what the person answered: approved, rejected,
  or requested changes, with the note under the line.
- A person started a workflow.
- The work failed, with the text of the failure.
- Each sentence that a step gave with `announce`, with the label of its
  workflow after the time.

The tab also shows the lines of the row that lists this row, of the row
that lists that one, and so on, and of each row that this row lists, at any
depth. It does not show the lines of a row in the same list. A line of
another row names that row after the time, and a person reads it only when
they can see that row. A step with no `announce` gives no line, and the
values that a step wrote are not lines.

While Druks works on the row, and after the work stopped, Overview shows
the newest three lines in **What happened**, under the question or the
failure.

The Overview header has one button for the workflows of the record that
start `onDemand`. For one workflow, the button shows its `label`, or "Start"
and its name. For more than one, **Start** opens a menu. Each item shows
the `label` or the name in words. Select a workflow with no inputs to start
it at once. For a workflow with inputs, fill in the dialog and select the
button with the same label. Each input starts with its `default`. An input
named like a field starts empty, and a start that leaves it empty takes the
value of the row. A workflow whose inputs hold rows inside a row has no form.

When the record has an `editable` field, the header has **Edit**. Each
value keeps its place when you select it: a value of **Details** becomes an
input in **Details**, with its label above it, and a long text or a file
becomes an input in its card. A fact that nobody edits stays as it is. The
open question or failure stays in place. Each field has the input that the
add form gives it and starts with the value of the row. The address then has
`?edit=1`, so reloading the page opens the inputs with the stored values.

The input of a file shows the name of the file that the row holds, with
**Remove**. An edit that leaves the input as it is keeps the file. A sign-in
starts with the name of the row.

During an edit, the header has **Cancel** and **Save**. It has no **Start**.
**Cancel** returns to Overview without saving. **Save** returns to Overview
with a message such as "**Launch video** saved." **Save** sends only the
fields that you changed. A field that a workflow or another person wrote
during your edit keeps its new value. If Druks refuses the change,
the inputs keep what you typed.

Only a record that a workflow works on has a Remove button. It appears in the
header during an edit. If the row has no fields to edit, it appears in the
header of Overview. Remove asks first, cancels the workflows that still work
on the row, and opens the home page. When the app has an Overview page and the
record has a list page, Remove opens that list instead.

When the `python` package of the file declares a page with `subject=` for a
record, that page is the page of its rows instead.

### An approval in a row

Use an approval to act only on values that a person saw.

```yaml
records:
  - name: Placement
    fields:
      - {name: body, type: markdown, editable: true}
      - {name: cover, type: file, editable: true}
      - {name: approval, type: approval, of: [body, cover]}
workflows:
  - name: review_post
    record: Placement
    runs: {onDemand: true}
    steps:
      - {name: review, ask: [body, cover], approves: approval}
  - name: prepare_post
    record: Placement
    runs: {onRecordChange: [Placement.approval]}
    needs: [approval]
    outputs:
      - {name: credit, type: text}
    steps:
      - name: sign
        needs: [approval]
        outputs:
          - {name: credit, value: "Approved by {{ record.approval.by }}"}
```

`of` names one or more plain fields or files of the same record.
It cannot name a `user` or `guest` field, a link, a list of rows, a sign-in or another approval.
Approve saves each text that the person changed in the question and the
approval in one write. The approval covers the values that Druks showed, with
those texts. Druks writes only a text that differs from the text of the
question. So a text that another person changed in the row while the question
was open stays, unless the person who approves changed it too. The feed names
the person and each field that the person changed. Reject and Request changes
save no text and no approval. Druks compares files by id.

While the values match, a template reads `record.approval.by` as the username
and `record.approval.at` as the time in UTC. A script reads the same two
values. If any value differs, the approval reads as empty, even if the change
came while the person read the question. If a value of the row changed while
the question was open, and the person did not change that text in the question,
Approve tells the person that the approval is not valid and names each field
that changed. Activity and **Done** in the Inbox say the same. A change to or
from an empty approval counts as a change of `Placement.approval`. Put `needs`
on the step too so that Druks checks the approval again when the step starts.

Only the answer can give the field an approval. A script can empty it with
an output named `approval` and the answer `{"approval": null}`.

### A file in a row

A field of the type `file` holds one file, such as an image, a video or a PDF:

```yaml
records:
  - name: Creative
    fields:
      - {name: title, type: text, key: true}
      - {name: asset, type: file, editable: true}
workflows:
  - name: stamp_creative
    record: Creative
    runs:
      onRecordAdd: true
    inputs:
      - {name: asset, optional: true}
    steps:
      - name: stamp
        needs: [asset]
        shell: python
        run: |
          import json
          import shutil
          import sys

          asset = json.load(sys.stdin)["record"]["asset"]
          shutil.copy(asset["path"], "approved-" + asset["name"])
          print(json.dumps({"asset": "approved-" + asset["name"]}))
        outputs:
          - {name: asset}
```

The add form and the edit form of the row have an upload for `asset`, because
the input of the `onRecordAdd` workflow is named like the field, and the field
is `editable`. The browser uploads at most 25 MB. A larger file comes from a
step. The add and the edit take the id of a file that a person uploaded to the
app, or that a step of the app saved. A file of another app, a file that someone
deleted, or an id that names no file, is a 422 that names the field. A start gives an input named like the
field, and an input of the type `file`, the id of such a file too, and refuses
any other id.

A prompt, a `value` and the JSON of a script read `record.asset`, and
`workflow.asset` of such an input, as what the file is: its `id`, `name`,
`size` and `content_type`. A `run` step that names the field in `needs`, also
through one link, such as `creative.asset`, gets the file in its box. `path`
then says where the file is. Each other step gets no file in its box, an
`instruction` step too.

An output named like the field takes the path of a file that the script or the
agent wrote in its box, and so does a `file` field of a row that an answer
saves in a `many` field. A script gives the path from the directory that it
runs in, or the whole path. Druks stores the file before the box goes, as it
stores a file of an agent: see
[Receive a file from an agent](files.md#receive-a-file-from-an-agent). The
browser limit does not apply. An answer can also give back a file as the step
read it, which keeps that file. A null empties the field. A script that prints
a path that names no file of its box fails its step, and the run says why.

A [step that calls a client](#a-step-that-calls-a-client) can give the client
the file of a row. When the client gives a file, Druks stores it for the app
and a `file` output can save it on the row. The check refuses a `file` output
with a `value`. Druks stores each file for an app, so the check refuses the type
`file` in a Workflow file and in a Step file, which belong to no app.

A stored file never changes. Another file has another id, so a new file changes
the field. An answer that gives back the same file leaves the field unchanged.
A replay stores no second file, because the checkpoint of the step holds the
id of the file.

The address of the file is `/api/files/<id>`. Each person who can use the app
opens the file there, and nobody else. A cell and the page of a row whose file
someone deleted say "The file is gone."

### A service that lists accounts

An admin installs some services one time for everyone, and at the install the
admin grants Druks one or more accounts at the provider. The page of a service in
[Services](services.md) says when a field can hold one of its accounts. A
field, an input or an output typed with the slug of the service holds the ID
of one of these accounts, and with `many` a list of IDs.

The service gives the accounts, so the field has no `choices`. The field
gives the row no owner, and each person who can use the app selects from the
same accounts. A form shows a select with the name of each account. When the
select is empty, an admin installs the service in **Settings → Connections**.

A template reads the ID. A list, the page of a row, a chart, an approval and a
question show the name, or the ID when the install no longer has the account.
A question keeps the names that it read when the workflow asked.

A save and a start take the ID of an account or its name, with no case, and
keep the ID. So a step can give the name that a person wrote in another tool.
They refuse each other value, and a name that two accounts have.

#### A preview of each account

Druks can draw an account of some services as the service shows it, such as a
post. The page of the service in [Services](services.md) names the inputs of
its drawing. Put `preview` on the field that holds the accounts. For each
input, list the fields of the same record that can fill it. The first field
with a value fills the input.

```yaml
- name: profiles
  type: instagram
  many: true
  preview: {text: [caption, text], file: [file]}
```

The add form of the record then shows one tab for each account that you
select. The tab changes while you fill the form. A question of an `ask` step
that names the field shows the same tabs, with the values of the row. The
other values of the question stay beside the tabs. When the person who answers
can change the text that a tab shows, **Edit the text** is under that tab.

The browser draws the tabs from these fields. Druks does not read the steps
of your workflows for them. Give the step that sends the values to the service
the same fields in `with`. To refuse a value that the service does not take,
write a step with `fail` before the question, as
[Install an App file](#install-an-app-file) shows under "A condition and a
failure".

### A row that holds a sign-in

A field typed with a service that people sign in to holds one person's
sign-in to that service. The field is the `key` of its record, so each row
holds one sign-in and belongs to the person who signed in.

```yaml
records:
  - name: Mailbox
    fields:
      - {name: account, type: gmail, key: true}
      - {name: label, type: text, editable: true}
```

The check refuses each other shape: a field that holds a sign-in and is no
key, a field, an input or an output typed with such a record, also in a `many`
field, and a `many` field of such a record that lists another record. A row
with a sign-in is shared with nobody, so no other row names it, and it lists no
rows that another person could reach.

A person gives a sign-in by its login at the service, or by its email when
the service gives no login, such as `ana@example.com`, in the add, in an edit
of the key and in an input of a start. Druks compares it with the sign-ins of the caller, with no case, and
keeps the id of the one that matches. The value is never the sign-in of
another person. The add form lists only the caller's
sign-ins, and links the page that connects a new one, as
[The home page of an App file](#the-home-page-of-an-app-file) says. When no
sign-in matches, the action is a 422 that lists the sign-ins of the caller:

```text
You have no sign-in to gmail as 'bo@example.com'. Connect it in Settings, or give one of your sign-ins: ana@example.com.
```

The column links the sign-in. The row shows itself by the login of the sign-in,
or else by its email: in the answer of the add, on the board and in a 409.
When the sign-in is deleted, Druks deletes the row. A revoked sign-in keeps its
row, so its owner can remove it. A new consent of the same sign-in keeps its
id, so the row shows the login that the sign-in has after it.

Only the owner of the row sees it on the board of its record and on its page,
and only the owner can edit it, remove it and start a workflow on it. For each
other account, the row does not exist: each of these reads and actions is a
404 that names the id. The list action of such a record gives only the rows
of the caller, with the login in place of the sign-in, and takes no `key` and
no `search`. An agent acts as the account that it runs for.

The runs on the row are the owner's too. Each one starts as the owner, so the
account of the workflow names the owner, also after the row is removed. For each
other account, admins too, the workflow, its stop, retry and answer, its agent
calls, its documents and its notifications are a 404. An answer to its
question from another account, also from an approver that the question names,
is refused: "Only the person who owns … can answer this run." The lists show
them only to the owner too: the open work of `list_open_subjects`, the
Inbox, the runs of an agent and the Activity feed. The Activity of a
removed row shows to nobody. The Schedules page, which each person who can use
the app sees, names such a row as `row <id>`, not by the login of its sign-in. A link in a
message names nobody, so its answer is refused too, and the line gives the
run page, where the owner answers. A workflow with no record does not
run after a workflow on such a record, because its run would show the values
of the owner to each person who can use the app.

Only a person names a sign-in, so no output holds a sign-in, and no
output of a step has the name of the key. An input that holds a sign-in has no
`default` and no `many`. A workflow on such a record has no `onEvent`, its
`onRecordChange` names only its own record, and the record has no `saves`,
because these starts do not run as the owner. A change of the row, a time and
`onWorkflowFinished` start as the owner, because only the owner and the runs of
the owner write the row. A tick of a cron starts each row as its owner. When
Druks refuses the owner, because no team of the owner lists the app, the row
gets no run and one feed line `workflow.not_started` with the reason.

The App file asks for the access that its steps name for the sign-in, as
[The access of a step](#the-access-of-a-step) says. A sign-in that Druks
connected before the file asks for it does not have it. Connect it again in
Settings.

#### The sign-in in a box

A step gives its box the sign-in of the row when its `access` names the
service of the key:

```yaml
records:
  - name: Mailbox
    fields:
      - {name: account, type: gmail, key: true}
workflows:
  - name: list_labels
    record: Mailbox
    runs:
      onDemand: true
    steps:
      - name: fetch
        run: 'curl -s -H "Authorization: Bearer $GMAIL" https://gmail.googleapis.com/gmail/v1/users/me/labels'
        access: [gmail.read]
```

The box holds a placeholder in `GMAIL`, the slug of the service in upper
case, as a chat sandbox holds a sign-in. The secrets proxy puts in a fresh
access token of the sign-in only on requests to the `host` of the service.
The box never holds the refresh token. A `run` step, an `instruction` step
and a Step file each get the sign-in this way. A Step file has an input typed
with the service, such as `{name: account, type: gmail}`, and the key of the
row gives it. A [workflow on a sign-in](#a-workflow-on-a-sign-in) gives the
sign-in of its own input the same way.

Only a service that declares a `host` gives a sign-in to a box.
[Services](services.md) names the host of each service of Druks. The host of
`github` is `github.com`, so the box holds the sign-in in `GH_TOKEN`, and git
and `gh` use it, as for
[an entry for `github.com`](writing-an-app.md#customize-the-workspace). Linear
and Jira declare no `host`, so the check refuses them in `access`. A service of
your app that declares a `host` and a sign-in works the same way.

Before the box of each step starts, Druks reads the sign-in again. The step
fails the workflow, with no box and no other sign-in, when the sign-in is
revoked, belongs to another person, or does not grant what the step names in
`access`.
[A step fails at its sign-in](troubleshooting.md#a-step-fails-at-its-sign-in)
lists each message and what to do.

So a sign-in revoked while a run waits at an `ask` fails the next step. A
sign-in revoked after its step read it and before the box asks for the token
gets no token: the box finds no value, and the secrets list of the workflow names the
reason.

#### The access of a step

A step names in `access` each service whose sign-in its box gets, with what
the token can do there. Write the service, a dot, and a name that the service
gives, as a secret is a service, a dot, and a field:

```yaml
steps:
  - name: fetch
    run: ...
    access: [gmail.read]
  - name: draft
    run: ...
    access: [gmail.read, gmail.compose]
    secrets: [slack.access_token]
```

Gmail gives three names:

- `gmail.read` reads the mail and the settings of the mailbox.
- `gmail.compose` makes a draft and sends mail.
- `gmail.modify` reads, labels, makes a draft and sends. It does not delete
  mail for good.

Gmail has no name that makes a draft and does not send. The check refuses each
other name, also a scope as Google writes it, and lists the names of the
service. It refuses `gmail` alone, because that token would permit each thing
that the sign-in grants. A service that gives no names is written alone:
`access: [zoom]`.

GitHub gives two names. `github.read` only reads. `github.write` permits each
action that the installation grants. Neither name adds a scope to the consent.
In [a run in its repository](#a-run-in-its-repository), both names apply to
that repository alone. Without a repository, `github.write` gives the box the
token of the sign-in. For `github.read`, GitHub needs one owner. Druks stops
the step if the App is installed on no account or on more than one.

The page of each other service lists the names that it gives: see
[Services](services.md). A name can ask for more than one scope of the
provider. The step that writes the name gets a token with each of them, and a
sign-in that lacks one of them does not grant the name.

The App file or the Workflow file asks for what each of its steps names, also in
a Step file that a step uses, and for the `access` of each
[Watcher file](#a-watcher-file) whose event it takes. The consent screen of the service shows it
all. The box of a step gets a token for only the access of that step: the box
of `fetch` reads mail and makes no draft. When the service does not give such a
token, the box gets no token. A sign-in whose token does not expire, such as a
sign-in to Slack, has one token, and the box gets that token.

A service whose provider cannot give a token with less than the sign-in holds
is the exception. For such a service, Druks checks that the sign-in grants the
access of the step, and the box gets the token of the whole sign-in. The names
of a step then choose what the consent asks for and which sign-ins the step
accepts, not what its token can do. The page of the service says when: see
[Services](services.md).

An agent that reads the mail of a person can read text that tells it what to
do. The host of the service and the access of the step are the only limits on
what it does with the token. For a service that cannot give less, the limit is
each permission of the sign-in. So give a sign-in only to a step that needs it,
with only the access that the step needs. The secrets list of a run (`GET
/api/runs/<run>/secrets`) names the vault row that each box got, never a
value, and only the owner of the row reads it. Druks does not remove a token
from the output of a script, so a script must not print the request headers
that a service sends back.

### A step that acts as a user

A step in a repository can act on GitHub as the user. Give the step an
`actor` and name `github.read` or `github.write` in its `access`.

A workflow is team work: each person who can use the app sees its rows and its
runs. One step of it can act as one user of Druks, with the sign-in of that
user. A field of the type `user` names the user, and the `actor` of the step
names the field:

```yaml
apiVersion: druks/v1
kind: App
name: lead_desk
instructions:
  - name: draft_reply
    prompt: Draft a reply to {{ record.company }} for {{ record.owner }}.
    outputs:
      - {name: reply, type: markdown}
records:
  - name: Lead
    fields:
      - {name: company, type: text, key: true}
      - {name: owner, type: user, editable: true}
      - {name: reply, type: markdown}
workflows:
  - name: answer_lead
    record: Lead
    runs:
      onRecordAdd: true
    inputs:
      - {name: owner, optional: true}
    steps:
      - {name: draft, instruction: draft_reply}
      - {name: review, ask: [reply]}
      - name: send
        actor: owner
        access: [gmail.compose]
        run: ./send-reply.sh
```

A person adds a lead with its owner. `draft` and `review` run as team work,
and their boxes hold no sign-in. The box of `send` holds the Gmail sign-in of
the owner in `GMAIL`, with a token for `gmail.compose`, as
[The sign-in in a box](#the-sign-in-in-a-box) says. The run stays the run of
the person who added the lead.

A `user` field, input or output holds one user of Druks. A person, an agent and
a script give the username, with no case. Druks keeps the id of the account,
and each read gives the username as the account spells it: an action, a prompt,
the stdin of a script, a cell and a form. The form of an add, an edit and a
start shows a select of the users who can use the app. A username of no user,
or of a user who cannot use the app, is a 422 in an action, and fails the step
that writes it to a field:

```text
'owner' gives the user 'bo@example.com', who cannot use the app 'lead_desk'. Ask an admin to add the account to a team that lists the app, or give another user.
```

A `user` value can be empty. Druks does not delete an account that a row
names.

`actor` names a field of the record or an input of the workflow, of the type
`user`. Only that step acts as the user: write `actor` on each step that
does. The step has `access`, and its box gets the sign-in of the user to each
service that `access` names.

#### The user allows the app

Druks never uses the sign-in of a user for an app that the user did not allow
on that sign-in. In **Settings → Connections**, the page of a service shows each
of the user's sign-ins to it. A sign-in has one checkbox for each app with a step
that acts as a user with that service, such as "Let Lead desk use it". A new
sign-in lists no app. The
step takes the one sign-in of the user to the service that lists the app, and
no other sign-in.

Before its box starts, the step looks for that sign-in:

| The user | The step |
| --- | --- |
| The value that `actor` names is empty. | Is skipped, as a step with an empty `needs`. The steps below run. |
| Has no sign-in to a service of `access`, or allows the app on none. | Waits. |
| Allows the app on more than one sign-in to the service. | Fails. The reason names each sign-in. Allow the app on one. |
| Cannot use the app any more, or the username names no account. | Fails. The reason says so. |
| Revoked the sign-in that allows the app after the run started. | Fails, as a step on a revoked sign-in fails. |
| Allows the app on a sign-in that does not grant the `access` of the step. | Fails. Connect the sign-in again in Settings. |

A step that waits asks that user, not the person who started the run. The
user gets one notification that says which service to connect or which app to
allow, with a link to the sign-ins in Settings. The run waits on the gate
`ask`, as an `ask` step waits, and only that user can answer. When the user
allows the app on a sign-in to the service, the run goes on. Continue reads the
sign-ins again, and Stop ends the run as finished, with a "stopped" line on the
feed. The run is parked while it waits, and its steps above are done.

Before the box starts, Druks reads the sign-in again, as for a sign-in of a
row. A user who revoked the sign-in, or who cleared the checkbox of the app,
while the run was between two steps fails the step.
[A step fails at its sign-in](troubleshooting.md#a-step-fails-at-its-sign-in)
lists each message.

Know these limits:

- A step acts as one user. No step holds the sign-ins of two users, and a
  `user` value has no `many`.
- Only the event of a watcher on a sign-in fills a `user` field, with the
  person who signed in; see [A row that an event saves](#a-row-that-an-event-saves).
  The `saves` of each other event leaves the field as it is.
- `druks check manifest --step` does not run a step with `actor`.

### A step that calls a client

A step can call the client of a service of Druks, with no box. `call` names the
call, and `with` gives its arguments by name:

```yaml
steps:
  - name: <step>
    call: <service>.<call>
    with:
      <argument>: "{{ workflow.<name> }}"
    outputs:
      - {name: <output>, type: text}
```

`call` is the slug of the service, a dot, and the name of a step call of its
client. A client names in `calls` each call that a file can make, and a file
calls no other method. A call whose first argument is `position` is a
[watcher call](#a-watcher-that-calls-a-client), and each other call is a step
call. The page of the provider of each service lists them: see
[Services](services.md).

Each text in `with` is a template. The type that the client declares for the
argument decides what the template gives. The same rules apply to an optional
argument.

- For a text, the ID `0042` stays a text.
- For a list, an object, a number or a boolean, use one expression, as for the
  `value` of an output of that type. For example, `labels: "{{ record.labels }}"`
  gives a list when the field `labels` has `many: true`.
- For a `druks.files.File`, use one expression that reads a `file` field, a
  `file` input or an earlier `file` output. For example, use `file: "{{ record.asset }}"`,
  `file: "{{ record.creative.asset }}"` through one link, or
  `file: "{{ workflow.asset }}"` for an input. The client gets the name and
  content type of the file. It can read the content in parts with `file.stream()`.

A template inside an object or a list in `with` always gives text. To put a
list in an object, write the whole object as one expression, for example
`query: "{{ {'labels': record.labels} }}"`. A number, `false` or `[]` that you
write directly in YAML keeps its type.

Druks checks each argument against the type that the client declares. If a
value does not fit, the step fails before the call. The failure names the
argument, its value and the type that the call takes. The
[check of one step](#try-one-step) does the same with the sample.

When the call gives an object, each output without a `value` takes the key
with its own name. Use `from` to take another key. This example saves
`message_id` from the answer as `workflow.private_receipt`.

```yaml
outputs:
  - {name: private_receipt, type: text, from: message_id}
```

Druks first looks for the full key in `from`. If it finds no such key, the
first dot separates the name of an object from the key inside it.

```yaml
  - {name: sender_email, type: text, from: sender.email}
```

Two outputs can take the same key. Druks checks and saves the values as it
does for a script. A step with no `outputs` keeps nothing of the answer.

When the client declares `-> File`, it gives one file. Use a `file` output
without `from`. In this example, `asset` is a [file in a row](#a-file-in-a-row).
The first call saves the file on the row. The second call reads it.

```yaml
steps:
  - name: fetch
    call: <service>.<download>
    with:
      file_id: "{{ record.remote_id }}"
    outputs:
      - {name: asset}
  - name: upload
    call: <service>.<upload>
    with:
      file: "{{ record.asset }}"
```

The client returns `File(name=name, content_type=content_type, content=chunks)`.
For a large file, give `content` an async iterable of bytes. Druks stores the
file in parts before the call checkpoint ends.

When the client declares `-> None`, the call gives no answer. Omit `outputs`.
The step writes nothing and succeeds when the method finishes without an error.

The call runs in `web`, on the app server. For a service that people do not
sign in to, Druks makes the client with `get_client()` from the card. For a
service that people sign in to, Druks makes it with `get_client(connection)`
from one sign-in:

- the sign-in of the user that `actor` names, as
  [A step that acts as a user](#a-step-that-acts-as-a-user) says,
- the sign-in that the key of the record holds, as
  [A row that holds a sign-in](#a-row-that-holds-a-sign-in) says,
- or the sign-in that started a
  [workflow on a sign-in](#a-workflow-on-a-sign-in), with no `actor`.

A service that takes either an API key or a sign-in client on the card
declares `get_client(connection=None)`. Write the file for one method.
A call without `access` uses the key. A call with `access` uses one of the
three sign-ins above. Include `access` if the record key or the workflow
input holds a sign-in to that service. Druks checks the file without reading
the card. The call stops if the card holds the other method. The same Watcher
file polls once with the key or once for each sign-in that allows the app or
workflow. For these services, `saves` needs no `user` field. An event with a
sign-in fills that field only if the record has exactly one and it is empty.

For a service that people sign in to, `access` names what the call needs of
the sign-in, only of that service, as for a box. The page of the provider says
what each call needs. The App file or the Workflow file asks for that access,
and Druks reads the sign-in again before the call, as for a box. See
[The sign-in in a box](#the-sign-in-in-a-box). The client has the token that
`get_client(connection)` gets, and that token can permit each thing that the
sign-in grants.

A person can remove the access of Druks at the provider, for example in the
settings of a Google account. The provider then refuses the token of the next
call. Druks asks for a new token and sends the call again. When the provider
refuses that too, Druks ends the sign-in and tells the person to sign in again.

The run fails, and the step writes nothing, when:

- The service refuses the call. The failure holds the reason of the service.
- The provider ended the sign-in. The failure says to connect it again.
- Druks gets no answer of the service that it can read, for example because
  the connection broke. The failure says that the service may have done what
  the step asked.
- The call must give an answer but gives nothing, for example for an item
  that a person deleted. The failure names the arguments of the call.
- The answer does not fit the outputs of the step.

Druks does not try a failed call again. After each of these failures, a retry
of the run calls the service again, so look in the service before you retry a
call that writes there. A call that was running when Druks stopped runs again
when Druks starts, unless the step has `once: true`.

Use `once: true` for a call that must not run twice after a stop.

```yaml
steps:
  - name: send_reply
    once: true
    call: <service>.<call>
    with:
      text: "{{ workflow.reply }}"
```

Druks records the start of the call before it calls the client. If Druks
finds that start but no saved answer on restart, it fails the run. The service
may have done what the step asked. Check the service before you use **Retry**.
Retry calls the service again.

Druks calls the client at most once for this step in each run and at most
once in each retry. If Druks stops just after it records the start, the
service can get no call.
Only a step with `call` takes `once`. The check refuses `once: true` with
[`repeat`](#repeat-a-step).

The check reads the client from the return annotation of `get_client`, as for
[a watcher that calls a client](#a-watcher-that-calls-a-client), and it makes
no client. The check refuses the step when:

- The service has no client, or the client has no step call with the name in
  `call`. The refusal lists the step calls of the client.
- Druks cannot make the client with `get_client`, or cannot read its
  annotations, as for a watcher.
- `with` does not give an argument that the call requires, or it gives an
  argument that the call does not take.
- A text in `with` is a template that the check refuses.
- A file argument does not read one file field, file input or earlier file
  output in one expression.
- A `file` output takes the answer of a method that does not give a file.
- An output that takes a file from the client has `from` or has another type.
- An output has `from` and the step has no `call`, or the output also has `value`.
- The client declares `-> None` and the step lists one or more outputs.
- People sign in to the service, and the step has no `access`, or its
  `access` names another service.
- People sign in to the service, and the step has no sign-in: no `actor`, no
  key of the record typed with the service, and no input of a workflow on a
  sign-in.
- People do not sign in to the service, and the step has `access`.

### Repeat a step

Use `repeat` on a `call` or `run` step to check whether an answer is ready.
Here the script in the repository prints the state of a build as JSON.

```yaml
steps:
  - name: check_build
    run: ./build-state
    outputs:
      - {name: state, type: text}
    repeat:
      until: "{{ workflow.state != 'QUEUE' }}"
      every: 30
      times: 16
```

Druks checks `needs` and `when` before the first try. After each try, Druks
writes the outputs and reads `until` as a boolean. If it is true, the workflow
goes on. If it is false and another try remains, Druks waits `every` seconds
with no box. The run shows the step and the number of the next try.
The next try reads the outputs of the last try in `workflow` and gets a new `now`.

Set `every` to at least 1 second. Set `times` to at least 2 tries, including
the first. If `until` is still false after the last try, the run fails.
If the call or the script fails, the run fails at once.

### An Agent file

Put a Markdown file such as `release-manager.md` in
`<DRUKS_DATA_DIR>/manifests/`. The file name can differ from the slug.

```markdown
---
apiVersion: druks/v1
kind: Agent
name: release-manager
label: Release manager
description: Ships our releases and answers questions about them.
skills: [release-notes]
services: [github]
parent: release-lead
---

You ship the releases of this team.

Before you tag a release, check that CI is green on the default branch.
```

The first line and the next line that holds only `---` enclose the YAML keys.
Everything below them is the instructions, including any later line of three
hyphens. Druks ignores other Markdown files in the folder.

| Key | What to give |
| --- | --- |
| `apiVersion` | `druks/v1`. Required. |
| `kind` | `Agent`. Required. |
| `name` | The slug that a [workflow](#a-workflow-that-a-saved-agent-does) uses. Give lowercase letters and digits with single hyphens between words. Required. |
| `label` | The name that people see. Required. Change this to rename the agent. Its slug stays the same. |
| `description` | What the agent does. Required. |
| `skills` | A list of enabled skills. Omit it for no skills. |
| `services` | Services with a host and a sign-in, and enabled MCP servers. Omit it for none. |
| `parent` | The slug of another agent to show this agent under. Omit it for no parent. |
| `channels` | A map of [channels](#channels-in-an-agent-file). Omit it to keep all channels as they are. |

Run `druks check manifest release-manager.md` to check the shape. Give each
Agent file by path. `--installation` adds only YAML files. The check refuses
extra keys, a parent that is the agent itself, and two given files with the
same slug. It does not look up agents, skills, services or guest apps. An Agent file
turns on no service.

Druks loads Agent files at startup, even before the first account exists.
Restart Druks after you add or change a file on the server. A new agent is
for **Everyone** and has no owner. It uses the installation's default
harness and model, and it has no effort of its own. Only admins can change it
until an admin assigns an owner.

If a public agent has the slug, Druks sets its name, description,
instructions, skills, services and parent. It also sets the instructions
and guest apps of each channel the file names. It keeps the agent's id,
owner, harness, model, effort, channel addresses, picture, chats, schedules and
costs.
Druks sets the parents after it loads all the agents. If it cannot find a
parent, it saves the agent without one. The [Agents page](chat.md#save-or-delete-an-agent)
decides when to show it under its parent.

Druks refuses a file with the wrong shape, the slug of a private agent, a
`label` that another agent has, a disabled skill or a service that the agent
cannot use. Druks also refuses a file that names an app a guest cannot use.
If two files give the same slug, Druks refuses both. A new agent
also needs a default harness and model that can run Chat. Druks still starts.
Each refused agent keeps its last settings and its file. So does an agent
whose file Druks can no longer read as an Agent file. An admin sees the
reasons and any missing parents in **Inbox → Updates**. That list also holds
each valid file that Druks has not loaded, until the next start.

When the owner or an admin saves the agent on the page, Druks writes the
file and the change takes effect at once. Druks writes the keys again, so a
comment in the keys does not stay. A `parent` that no agent has stays in the
file. Moving a lesson to the instructions also writes the file. If someone
changed or removed the file on the server, restart Druks before you save
again. If Druks refused the file, correct it first.

**Delete** on the page removes the file and marks the agent as deleted.
Druks keeps its last text. If you remove only the file on the server or
change its `name`, the original agent stays on the page after the next start.
You can then edit it like an agent you made on the page. Druks creates no
file for an agent you make on the page.

#### Channels in an Agent file

```yaml
channels:
  phone:
    instructions: Ask one question at a time.
    apps: [bookings]
  whatsapp:
    apps: [bookings]
  slack:
    instructions: Answer in the thread.
```

Give each channel once. All three take `instructions`. Only `phone` and
`whatsapp` take `apps`, a list of [apps a guest can use](chat.md#apps-a-guest-can-use).
Slack answers the team. Both keys are optional. Use `phone: {}` for a phone
channel with no instructions or guest apps.

At startup, Druks adds any missing channels that the file names. It keeps
each address and leaves other channels unchanged. To remove a channel,
use the **Channels** tab as an admin.

Never put an address in the file. An admin selects a number or a Slack channel
on the same tab. Until then, **Inbox → Updates** lists the file.

When you save the agent on the page, Druks writes all its channels to the
file with their instructions and guest apps. It writes no addresses. If the
agent has no channels, Druks omits `channels`.

### A workflow that a saved agent does

A workflow with `agent` is the work of one saved agent. `agent` holds the slug
of the agent, which the page of the agent shows:

```yaml
workflows:
  - name: cut_release
    record: Release
    agent: release-manager
    steps:
      - {name: draft, instruction: draft_notes}
      - {name: publish, uses: publish-release-notes}
```

`agent` can also read the slug from one value of the type `agent`, so one
workflow does the work of each agent that a caller or a row names:

- `agent: "{{ workflow.reviewer }}"` reads the input `reviewer` of the
  workflow, in a Workflow file and in an App file.
- `agent: "{{ record.coordinator }}"` reads the field `coordinator` of the row
  of the workflow. A Workflow file has no record, so it reads an input.

The check refuses each other template: a filter, a second read, text around the
braces, a name that is no input and no field, a value of another type, and a
`many` value. Each place that shows the agent of such a workflow says that the
agent comes from the input or the field. The page of an agent counts each
workflow that worked as that agent. A workflow that a chat with an agent
started counts for the agent of that chat.

Each step that an agent answers then works as that agent: an `instruction`
step, and a `uses` step on a Step file with a `prompt`. The agent reads its
name, its description, its instructions and its [lessons](chat.md#lessons)
before the prompt of the step. The
call uses the harness, the model and the effort of the agent, and not those
that Settings gives the instruction. An agent with no effort of its own uses
the default effort of the installation. Its box holds only the skills of the
agent, so no instruction and no Step file of the workflow has `skills`. The
box also holds the sign-ins of the account that the workflow runs for, only at
the services that the agent lists. The call gets the MCP servers of these
services too. A step of a workflow with no `agent` gets no MCP server.
[Talk to an agent](chat.md#talk-to-an-agent) says who pays for a public agent.
`druks check manifest --step` prints the prompt of the step without the name,
the description, the instructions and the lessons of the agent.

A step that the agent answers takes `services`, which keeps fewer of the
services of the agent. Use it on a step that reads untrusted content, such as
a web page or an email, because that content can try to control the agent. The
step keeps only the services that the list names, each by the slug of the
service or the name of the MCP server. Its box holds the sign-in and gets the
MCP server of only these services. An empty list keeps none:

```yaml
    steps:
      - {name: read, instruction: read_feedback, services: []}
      - {name: draft, instruction: draft_notes, services: [github]}
```

List only services that the agent lists. When the list names another one, the
step fails before its box starts, and the failure names that service. Each
agent step keeps its `browser` server. A step keeps each sign-in
and each secret that its own `access` and `secrets` name.

A Workflow file takes `agent` too. A `uses` step on a Workflow file starts a
workflow of its own, and the steps of that workflow work as the agent of that
file. They work as no saved agent when that file has no `agent`.

When the workflow has outputs and no chat started it, Druks makes a
[conversation with the agent](chat.md#start-a-workflow-from-a-chat) for the
account of the workflow. The agent tells the outputs to the person there, and
the person answers the agent there. A workflow with no outputs gets no
conversation. A workflow that a `uses` step started gets none either, because
its caller takes its outputs.

The workflow finds the agent one time, after it starts and before its first
box. A retry keeps that agent. The workflow fails there in these cases, and the
failure names the slug, the input or the field that gave it, and the case:

- The input or the field that `agent` reads is empty.
- No agent has the slug. Correct `agent`, the input or the field, or create
  the agent. A row can hold such a slug, because an agent can be deleted after
  the row was saved.
- The agent is private. A schedule or an event starts a workflow for no
  person, and a private agent works only for its owner. So a workflow never
  works as a private agent, also when its owner starts it. Make the agent
  public, or name another agent.

A rename of the agent keeps its slug, so the file needs no change.

### An instruction that drives a browser

Each instruction of an App file and of a Workflow file gets the `browser`
tools. So does a Step file with a `prompt`. The file names no site. The agent
gives only the address of a page, as the agent of a
[chat](chat.md#browser) does:

```yaml
instructions:
  - name: write_comment
    prompt: "Find a post of {{ record.name }} and draft a comment."
```

The browser of a step starts at the first page that the agent opens, and it
closes when the step ends. A step whose agent opens no page starts no browser.
A browser holds the logins of one owner. So in a workflow that a person
started, a page of a site whose profile is a shared one opens in a second
browser, as it does in a [chat](chat.md#browser). A browser opens each public
address. Druks starts PinchTab beside
Chrome, and the agent drives the browser with the `browser` tools. The call
also gets the MCP servers of the agent of the workflow. A page can try to
control the agent, so give a step that reads pages `services: []`, or only the
services that it needs: see
[A workflow that a saved agent does](#a-workflow-that-a-saved-agent-does).

When a browser starts, Druks puts in it each login of its owner that the
workflow can use. They are the Ready [browser profiles](configuration.md#browser-profiles)
of the account of the workflow that allow the workflow, and each Ready shared
profile for a site where that person has no profile of their own. A person who
starts the workflow, also with the tool `start_<file name>`, is the account of
the workflow.

A workflow that no person stands behind uses only the shared profiles. When
nothing names an account for the start of a workflow, the workflow starts as
the default account, and Druks marks it. These workflows get the mark:

- A workflow that an event of a webhook starts, when the event names no person
  or a person with no account. The event of a watcher on a card is such an
  event.
- A workflow that a cron of `onSchedule` starts with no row, as the cron of a
  Workflow file does, and a start with **Run now** on that cron.

Each other workflow has a person behind it: the person of the account that it
starts as. Its agent asks that person to allow the workflow, and it then uses
the profiles of that person. A workflow that a [schedule](chat.md#schedules)
starts has the person who made the schedule in a chat with `create_schedule`.
A workflow that an event of a watcher on a sign-in starts has the person who
signed in. A workflow that an event of a webhook starts has the person that the
event names. A start on a row by a cron of `onSchedule`, or by the time of a
`time` field, has the account that it starts as, so it uses the profiles of
that account, after that person allows the workflow.
[A start by a schedule](#a-start-by-a-schedule) says which account that is.
The account of a bot is no person, so its workflow uses only the shared
profiles.

A workflow that another workflow starts, with `uses`, `forEach`,
`onWorkflowFinished` or `onEvent`, gets what the workflow that started it
gets. So each workflow that a run of a cron with no row starts also uses only
the shared profiles. A **Retry** gets what the first try got.

A person allows a workflow on a profile one time. When the agent opens a page
of a site where the person has a Ready profile that does not allow the
workflow, the tool tells the agent to end its turn. The workflow then waits
with a question that has an **Allow** button. When a page asks for a sign-in
that the task needs, or a site signed a login out, the agent calls
`browser_sign_in`. The workflow then waits with a link to the sign-in window.
After the answer, the step runs again from its start. For a shared profile
that a site signed out, the admins get a notification, and the workflow does
not wait. When the agent asks for a sign-in to a site whose shared profile is
not Ready, Druks asks the person who started the workflow to sign in to a
profile of their own.

**Read only** holds for each login by itself: the browser drops each request
that is not a GET to a domain of a login with **Read only** on.
[Browser](chat.md#browser) says which domains a login has. A new profile
has **Read only** on. Turn it off in **Browsers** before an instruction sends.
For a site that loads its data with POST, such as LinkedIn, turn it off before
an instruction reads too. When the step ends, Druks saves the state of each
login back to its profile, but not to a profile with **Read only** on. A
profile keeps only the state that its own site uses: a step saves nothing of
another site, such as a sign-in service. Two workflows can use one login at the same
time. The step that ends later saves last. A profile that a person signed in
to while the step worked keeps the state of that sign-in. So does another
profile of the same owner: when two profiles use one cookie, as
`mail.hub.example` and `docs.hub.example` use a cookie of `.hub.example`, the
step does not replace the cookie that a newer sign-in to the other profile
wrote. When Druks cannot save a login, the step still gives its outputs, and
the profile keeps the state that it had.

An instruction can have a `browser` key, and so can a Step file with a
`prompt`. `browser` has these keys:

| Key | What it does |
| --- | --- |
| `headless` | The browser runs with no screen. Use it only for a site that accepts a headless browser. |
| `readOnly` | The browser drops each request that is not a GET, to each site. A site that loads its data with POST, such as LinkedIn, then shows an error page, so keep it off there and say "only read" in the prompt. |

### A run in its repository

A run works in a checkout of its repository, at the commit that it reads when
it starts. Take this workflow:

```yaml
records:
  - name: Site
    fields:
      - {name: repo, type: repository, key: true}
      - {name: summary, type: markdown}
workflows:
  - name: sum_up
    record: Site
    runs:
      onDemand: true
    steps:
      - {name: count, run: 'echo "{\"lines\": $(git rev-list --count HEAD)}"', outputs: [{name: lines, type: number}]}
      - {name: write, instruction: write}
instructions:
  - name: write
    prompt: "Read the code in {{ workspace.repo_path }} and write a summary."
    outputs: [{name: summary}]
```

**The repository of a run.** It is the `repository` field of the record of the
workflow, as the row holds it after the workflow reads its values. A workflow with
no such field takes its input typed `repository`, as a Workflow file does.
These give no checkout: an empty value, a `many` input, the `repository` field
of a linked row, and a `repository` input of a Step file. A run with no
repository works in an empty work folder.

**The pin.** When the workflow starts, after it reads its values, Druks reads the
head commit of the default branch of the repository at GitHub, in a checkpoint
of its own. It reads through the GitHub App when the App covers the
repository, and else with no token, which works for a public repository. The
run keeps the repository and the commit: a replay, a retry and a wait at an
`ask` step keep them, and so does a step that writes another repository to the
field. The next run reads the field again. Each run with a repository reads
once at GitHub, also a run whose steps open no box. GitHub answers 60 reads an
hour with no token. A cron tick with `skipUnchanged` compares the pin of
the last finished run with the head of the repository, and starts no run when
nothing new was pushed, as [A start by a schedule](#a-start-by-a-schedule) says.

**The checkout.** Before each instruction step and each `run` step, Druks
clones the repository into a new box, with all its history, and moves the
default branch to the pinned commit. Each step gets its own box and its own
clone, so a later step sees no file or commit of an earlier step: a step gives
its work to a later step through its outputs. A step of a Step file that a
`uses` step runs works in the same checkout. A `run` step runs its script in
the checkout, and a prompt reads its path as `{{ workspace.repo_path }}`,
which is empty in a run with no repository. A step with only `value` outputs,
and an `ask` step, open no box.

**A shared sandbox.** With no `sandbox` key, each agent step works in a box of
its own, as above. A workflow with `sandbox: shared` gives one box to its
agent steps and to the agent steps of each workflow that it calls with `uses`,
with or without `forEach`:

```yaml
kind: Workflow
name: review-all-changes
sandbox: shared
inputs:
  - {name: repo, type: repository}
  - {name: reviewers, type: agent, many: true}
steps:
  - name: review
    uses: review-a-change
    forEach:
      reviewer: "{{ workflow.reviewers }}"
  - {name: report, instruction: write_report}
```

The first agent step opens the box and clones the repository into it one time.
Each agent step then gets a work folder of its own in that box. The folder holds
a checkout of its own, which Git makes from the one clone, at the commit that the
workflow of the step pinned. The checkout is on no branch, because Git gives a
branch to one checkout only. `{{ workspace.repo_path }}` is the checkout of the
step. Druks empties the folder before each step, so a step finds no file of an
earlier step there. Two steps on one instruction in one run get the same path.
A `run` step works in a box of its own, as with no key.

The outermost workflow that has the key owns the box. A called workflow works in
the box of that workflow, also when the called workflow has the key itself. When
no workflow that calls it has the key, a called workflow follows its own file.

The owner releases the box when it ends, and before it waits at an `ask` step.
The first agent step after the wait opens a new box. An agent step of a called
workflow that still works when the owner ends keeps the box, and the last such
step releases it. So after a **Stop**, each agent step still saves its transcript
from the box. A **Retry** of the owner goes on in the box when a step still works
in it. After a **Retry** of a called workflow alone, each of its agent steps
opens a box and releases it. When the box is lost, each agent step that worked in
it starts again, and all of them start in one new box.

An agent that the box of the first agent does not fit works in a box of its own,
as with no key, and the shared box stays for the other steps. The box fits an
agent with the same sign-ins and secrets, the same skills, the same repository
and the same harness.

The agents of one box are not kept apart. Each agent can read and change the
files of the other agents, and all of them use the home folder and the sign-ins
of the box. Druks writes the settings and the skills of the harness to the home
folder one time, when the box opens. A change that an agent makes to them stays
for each later agent of the box. Worktrees do not protect a secret. An agent step
of these workflows
gets no [`browser` server](#an-instruction-that-drives-a-browser), because each
step has a browser key of its own and a box holds one.

**The token.** A box holds one GitHub token for this repository only. It
reads unless the step names `github.write` in `access`. A push needs
`github.write`. A step that names GitHub in `access` and gets a GitHub sign-in
from the key of the row, an input or `actor` acts as that person. Each other
step acts as the App. A Step file without a `github` input uses the App token
of the calling workflow. Git in an instruction step commits as the bot of the
App and credits the person of a sign-in as co-author. When the repository is
empty and the step has no sign-in, the box holds no GitHub token. Put the
repository in `needs` of a step that names `github.write`.

In a workflow with `agent`, the agent can bring one more GitHub token. When the
workflow gives the box of a step no GitHub token and the agent lists `github`
in its services, the box holds the GitHub sign-in of the account of the
workflow, with all that the sign-in permits, as in a chat. The GitHub MCP
server of the agent acts with that whole sign-in in each case, also when the
workflow gives the box its token. `services: []` on the step keeps both out.

When the App does not cover the repository, a step that acts as the App
clones a public repository without a token. Druks stops such a step before
the box starts if it names `github.write`.

**When it fails.** The failure of the workflow names the cause.
[A run fails at its repository](troubleshooting.md#a-run-fails-at-its-repository)
lists each message and what to do.

### A change of a row

A change of a row of the record R starts each workflow of the file that names
R, or a field of R that changed, in `onRecordChange`. A workflow on R starts
on the changed row. A workflow on another record starts on each of its rows
that link to the changed row: through a field typed with R, or through a
`many` field that lists the changed row. A link goes one level: a change of a
Product does not reach a row that links to a Peer of that Product. A workflow
on R does not start on the rows of R that link to the changed row through a
field of R.

A field changes when its new value differs from the old one. A `many` field
that lists a record changes when a row joins the list, leaves it, or takes
another value in one of its fields. The add, the edit and the remove change
rows as their sections say. A step of a run changes its row when it writes a
field with another value: an approval, an output, or an input named like a field. A step
that saves rows in a `many` field changes the row that holds the field when one
of the rows is new, gone or different. Each new or changed row in the list
also counts as a change of its own record. On a new row, each field that gets
a value changes. The same rules apply when an event saves a row in a list.

Use `<Record>.<field>` to start the workflow only when one of the fields you
name changes. In this example, a change to `Peer.profile`, `Peer.notes` or any
field of a linked Product starts the workflow. The check refuses a field that
the record does not have. It also refuses `Peer` and `Peer.profile` together in
one workflow. An item that names a `many` field starts the workflow when the
list changes for the row that holds it: a row joins the list or leaves it, or
a step saves another list. An edit of a row that stays in the list is a change
of that row, so name its record for it.

```yaml
runs:
  onRecordChange: [Peer.profile, Peer.notes, Product]
```

A start by a change gives no inputs. An input named like a field reads the
field, and an optional input is empty. Druks reads the `needs` of the workflow
as the start action does, and a workflow with an empty need gets no run. One
action or one step starts a workflow at most once on a row. A change that a run
makes starts no run of its own workflow, on any row. A run that an action
starts runs as the account that called the action. A run that a step starts
runs as the account of the workflow that wrote. The step lists the starts in the
transaction of its write, and the workflow starts them when the step ends. DBOS
records each start, so a replay of the workflow starts nothing again. A change by a
step starts a workflow at most once: when Druks stops after the write commits
and before DBOS records the step, the step runs again, finds no change, and
starts nothing. Each workflow that a step does
not start gets one feed line in the workflow that wrote, with its row and its
reason: its empty needs, or why Druks refused the account of the workflow. The workflow
goes on.

Know three things when you write `onRecordChange`:

- A change of one row starts a run on each row that links to it. A Product with
  200 Peers starts 200 runs, and Druks has no limit for it. An agent that
  writes a text again rarely writes the same text, so each such write is a
  change.
- A start by a change on a row where a run waits gives that run, which reads the
  row when it begins. Druks starts no second run.
- When a step saves rows in a `many` field, name the listed record to start
  a workflow on each new or changed row only. A workflow on the listed record
  can name the record of the owner or its list field. It then starts on each
  row that links to that owner, even when only one row in the list changed.

### A start by a schedule

A cron in `onSchedule`, such as `"0 9 * * *"`, starts the workflow at each
tick. Druks reads the cron in the timezone of the installation, as the cron of
a Python workflow. A workflow on a record starts a run on each row of the
record, in the order of the ids. A workflow with no record runs once at each
tick. The runs start as the default account, and a run on a row that holds a
sign-in as the owner of the row (see
[A row that holds a sign-in](#a-row-that-holds-a-sign-in)). A start that Druks
refuses for the account gets no run: the row gets one feed line
`workflow.not_started` with the reason, and the tick goes on.

A tick gives no inputs. An input named like a field reads the field, and an
optional input is empty, also when it has a `default`. Druks reads the `needs`
of the workflow for each row, as the start action does. A row with an empty
need gets no run, and the tick goes on.

`skipUnchanged: true` under `runs` makes a tick skip a row when nothing
changed for it since the last finished run of the workflow on it:

```yaml
runs:
  onSchedule: "0 9 * * *"
  skipUnchanged: true
```

The type of a field of the record says what a change is. A `repository` field
changes when its default branch has a new commit. When a run of the workflow
finishes, Druks saves on the row the repository and the commit that the run
pinned. Each workflow on the record keeps its own. At each tick, for each row:

- No saved commit: the row starts. A run that failed, or that a person
  cancelled, saves nothing. A run that a person stopped at an `ask` step
  finishes, and saves its commit.
- The field holds another repository than the saved one: the row starts.
- Druks reads the head of the default branch at GitHub, as the pin does. The
  row starts when the head is another commit, and else the row is unchanged.
- GitHub does not give the head: the row starts. Its run reads the head again
  at its pin, and fails with the reason.

A row with an empty repository starts at each tick. Without `skipUnchanged`, a
tick starts each row that has its needs, whatever its fields hold. See
[A run in its repository](#a-run-in-its-repository) for the pin.

The tick reads the rows and their saved commits, then reads the heads at
GitHub, and lists the rows to start, in one checkpoint. A tick that fails there starts no
run. The tick then starts one run for each listed row. DBOS records each start,
so a replay of the tick starts no run again.

The workflow shows on the Schedules page and in the settings of its app, with
the cron of the file as its default. An operator changes the cron or pauses it
there, as for a Python workflow. Run now starts a tick at once. For the newest
tick of a workflow on a record, the Schedules page shows the number of rows that
the tick started and did not start, and the number of unchanged rows when the
workflow has `skipUnchanged`. It names each row that the newest tick did not
start, with its empty needs. A tick that failed shows no numbers, and its
reason is in the log.

Know three things when you write a cron in `onSchedule`:

- A tick starts a run on each row of the record. 200 Peers are 200 runs at each
  tick, or, with `skipUnchanged`, one run for each Peer with a new commit.
  Druks has no limit for it. Run now does the same, and each person
  who can use the app can press it.
- A start by a tick on a row where a run waits gives that run, which reads the
  row when it begins. Druks starts no second run.
- A row whose `needs` are empty gets no run at the tick. Only the Schedules page
  names it.

The name of a `time` field in `onSchedule`, such as `due`, starts the workflow
once on a row, at the time that the field of the row holds:

```yaml
records:
  - name: Peer
    fields:
      - {name: repo, type: text, key: true}
      - {name: due, type: time, editable: true}
workflows:
  - name: remind_peer
    record: Peer
    runs:
      onSchedule: due
```

- The workflow starts as the account that wrote the time: the person of the add or
  the edit, or the account of the workflow whose step wrote it. When the field gets
  back a time that it held before, the workflow starts as the account that first
  wrote that time. A time field is allowed on a record whose rows hold a
  sign-in.
- A new time moves the start. An empty field or a removed row starts nothing.
- A time that has passed when Druks writes it starts nothing. Give a time with
  its time zone: Postgres reads a time with none in the time zone of the
  database.
- Druks reads `needs` at the time, not when it writes the time. A row with an
  empty need gets no run, and its feed has one line `workflow.not_started` with
  the reason. A start that Druks refuses for the account gets the same line.
- A start at the time gives no inputs, as a tick.
- When Druks is down at the time, the workflow starts when Druks is back.
- At each start, Druks sets the start of each row that holds a time ahead and
  has no start yet, such as a row that held its time before the file named the
  field in `onSchedule`. The row does not record who wrote the time, so such a
  run starts as the owner of a row that holds a sign-in, else as the default
  account. A row whose time has passed gets no start then.
- A time field starts one run and never repeats. No page lists the starts that
  wait for their time, and an operator cannot pause them. To stop one start,
  empty the field.

### A start after a workflow finishes

When a run of a workflow of a file finishes, Druks starts each workflow that
names it in `onWorkflowFinished`. A workflow of an App file names a workflow of
its own file or a Workflow file. When both have the name, it means the workflow
of its own file. A Workflow file names Workflow files. When a Workflow file
finishes, Druks starts the workflows of each enabled App file and each Workflow
file that name it.

```yaml
workflows:
  - name: score_peer
    record: Peer
    outputs:
      - {name: score, type: number}
    steps:
      - {name: rate, run: rate}
  - name: compare_peer
    record: Peer
    runs:
      onWorkflowFinished: [score_peer]
    needs: [score]
    inputs:
      - {name: score, type: number, optional: true}
    steps:
      - {name: compare, run: compare}
```

Only a run that finishes starts them. A run that fails, or that an operator
cancels, starts nothing. To react to a failure, a person retries the workflow. A run
that a person stops at an `ask` step starts nothing, because Stop means "do not
go on". A run that ends at an `ask` whose values are all empty finishes, so it
starts them.

A workflow on the record of the finished workflow starts on the row of the
finished run. A workflow with no record starts with no row. When the row is
gone, nothing starts on it.

Each input of the new run with the name of an input or an output of the
finished workflow takes the value of the finished run: the input as the workflow
read it, or the output that the workflow wrote. An empty value is left out, and a
step that its `needs` or `when` skipped gives no output. An input named like a field of
the record of the new workflow takes nothing from the finished run, because the
new run reads it from the row. An input takes no `default`. Druks reads the
`needs` of the workflow with these inputs, as the start action does. The new run
starts as the account of the finished run.

The finished run lists these runs in its last checkpoint, and then starts each
one. DBOS records each start, so a replay of the workflow starts nothing again. Each
workflow that does not start gets one
feed line `workflow.not_started` in the finished run, with its reason: a value
that does not fit an input, its empty needs, why Druks refused the account, or
a chain of runs that is too long. For these reasons the finished run stays
finished.

The new run has its own entry in the feed. Each run that another run starts
keeps the number of runs above it on the chain of runs that started it: a run
that a change of a row starts, and a run that the Python code of an app starts,
too. A retry keeps the number.

Druks starts no run of a file that would have more than 10 runs above it on
that chain, and the reason names the limit. A `uses` step that calls such a
workflow fails, and a start in the Python code of an app raises `FatalError`.
The check refuses each circle of `onRecordChange` and `onWorkflowFinished`, so
the limit stops a straight chain of 12 or more workflows, and a chain through
the Python code of an app.

Know two things when you write `onWorkflowFinished`:

- A workflow can start twice for one run. When `compare_peer` also runs
  `onRecordChange: [Peer]` and `score_peer` writes a field of the Peer, the
  change starts `compare_peer`, and the finish starts it again. The second start
  takes the place of the workflow that waits, so the row gets at most one more run. A
  workflow with no record has no line: two finishes start two runs that go at
  the same time.
- The check does not compare the type of an input with the input or the output
  of the same name. A value that does not fit shows when the workflow finishes, as a
  feed line.

### A row that an event saves

A record with `saves` keeps one row for each key that its events give. When a
webhook of Druks publishes an event, Druks saves one row of each record of each
enabled App file that names the event in `saves.onEvent` and whose `when` is
true, in the order of the records in the file. Druks drops the same kinds of
event as for [a workflow](#a-start-by-an-event) before it reads `when`, so a
dropped event saves nothing. A record takes the event of a bot only when its
entry in `saves.onEvent` has `includeBots: true`. A record with `saves` needs
no workflow.

```yaml
records:
  - name: Ticket
    fields:
      - {name: url, type: text, key: true}
      - {name: title, type: text}
      - {name: labels, type: text, many: true}
      - {name: stage, type: text, editable: true}
    saves:
      onEvent:
        ticket.created: {}
        ticket.updated: {}
```

Under each event, you can give `when`, `fields`, `lookup` and `includeBots`.
All four are optional. With `{}`, Druks takes each value by name. With `when`,
Druks reads the template as it reads the `when` of a step. If it gives false,
Druks saves no row of this record.

Druks gives the templates only `event`, `now`, `duration` and `time`. The value
of `event` holds the fields of the event that the delivery has. In `when` and
`lookup`, a field that the delivery does not have reads as empty.

By default, the key of the row is the value of the event with the name of the
key field. When a row has that key, Druks updates it. Else Druks adds the row.
Two deliveries with the same new key make one row: the second one updates it.

Under an event, `fields` maps each field of the record that you name to a
template. This also applies to the key field. A field of the type `number`,
`boolean` or `time` and a `many` field keep the type of the expression. A field
of each other type takes the text that the template gives. In `lookup`, the
same rule applies to the field of the owner.

A field without a line in `fields` takes the value of the event with its own
name. A field of the type `agent` takes a value only from a line. A field with
no line and no value of that name keeps its value. In the
example above, an event never touches `stage`. A name that the delivery does
not have is left out, because a Watcher file can leave out a field of its
event. If a template in `fields` reads such a field, Druks leaves out the
whole line. A value that the delivery has is written, also null, an empty text
and an empty list, so an event can empty a field. A link field takes the key
of the linked row, as the add does. A `many` field that lists a record, a
`user` field, a `guest` field, a `file` field and an approval take nothing from an event.

Druks reads each value as the type of its field before it compares it, so a
time that arrives as a text equals the time that the row holds. A time with
no offset is UTC. Druks writes only the values that differ, and an event that
gives the values of the row changes nothing.

Druks saves no field of the row when the key is empty or does not fit the type
of the key, when Druks cannot read a value as the type of its field (a choice
that is not listed, a text that is too long, a number for a text), or when the
key of a link names no row. Druks also saves nothing for this record when a
template fails or `when` does not give true or false. The log then gets one
line with the event, the record and the reason. The other records, the
workflows and the Python subscribers still get the event, and the sender gets
a 200.

In this example, each Ticket from Linear lists one Stage for each status that
the ticket reaches. When the ticket returns to a status, the event updates the
same Stage.

```yaml
records:
  - name: Ticket
    fields:
      - {name: reference, type: text, key: true}
      - {name: stages, type: Stage, many: true}
    saves:
      onEvent:
        ticket.transitioned:
          fields:
            reference: "{{ event.ticket_id }}"
  - name: Stage
    fields:
      - {name: stage, type: text, key: true}
      - {name: assignee_name, type: text}
    saves:
      in: Ticket.stages
      onEvent:
        ticket.transitioned:
          when: "{{ event.source == 'linear' }}"
          lookup:
            Ticket.reference: "{{ event.ticket_id }}"
          fields:
            stage: "{{ event.status }}"
```

Here, `stage` takes `status` and `assignee_name` takes the value with its own
name. The check refuses a map that names a field that the record does not have.

For a listed record, `saves.in` names the `many` field that lists it as
`<Record>.<field>`. By default, Druks finds the owner row by the value of the
event with the name of the key field of the owner. To give that key with a
template, write one line in `lookup`. Name the owner record and its key field
as `<Record>.<field>`. Here, `ticket_id` gives the key of the Ticket.

`lookup` can also name a `text` field of the owner that is no key and has no
`many`. Druks then finds the owner row whose field holds the value. Here, a
Ticket has the field `{name: thread, type: text}` for the thread of its mail,
and each reply joins the Ticket of its thread:

```yaml
          lookup:
            Ticket.thread: "{{ event.thread_id }}"
```

If the same event adds the owner row, put the owner record first in the file.
Druks saves the records in the order of the file. If the value is empty, or
names no owner row or more than one, Druks saves nothing for the listed
record and writes one line to the log with the reason.

Druks looks for the key of the listed row only in the list of that owner row.
A row with that key takes only the values that the event gives. A row with a
new key joins the list. A new or changed row changes the owner row and starts
the same workflows as a step that saves the row in the list.

A record can also save the event of a [watcher on a sign-in](#a-watcher-file),
such as the end of a call on the Zoom of one person. The record then has exactly
one field typed `user`:

```yaml
records:
  - name: Meeting
    fields:
      - {name: meeting_id, type: text, key: true}
      - {name: transcript, type: markdown}
      - {name: host, type: user}
    saves:
      onEvent:
        zoom.meeting_ended: {}
```

When the event adds a row, Druks writes the person who signed in to the `user`
field. When the event updates a row whose `user` field is empty, such as a row that
a person added, Druks writes that person too. Druks never replaces a person that
someone set or that an earlier event wrote. The event saves a row only
for an app that the sign-in lists: the person allows the app on the sign-in in
Settings, as for a [workflow on a sign-in](#a-workflow-on-a-sign-in). A revoked
sign-in, and the sign-in of a person who can no longer use the app, save no row.
The row shows
to each person who can use the app, so the checkbox of the app says that the app
shares the items of the sign-in with those people. A step with `actor: host` then
acts with the sign-ins of that person; see
[A step that acts as a user](#a-step-that-acts-as-a-user). The check refuses this
`saves` in a record with no field typed `user` or with two or more. A record whose
key holds a sign-in saves no event.

A new row starts one run of each workflow that runs `onRecordAdd` on the record,
in the order of the file. A new row in a list starts no `onRecordAdd` run,
as when a step saves a row in a list.
Each input that is no field of the record takes the
value of the event with its name, when that value is not empty. An input of the
type `agent` takes nothing. An input takes
no `default`. A changed row starts the workflows that a change of a row starts;
see [A change of a row](#a-change-of-a-row). Each run starts as the person
behind the event, as a run of `onEvent` with no `actor` does. A workflow that
does not start because a value does not fit an input, because a need is empty,
or because Druks refused the account, is skipped. The row that the workflow does not
start on then gets one feed line `workflow.not_started` with the reason. These
runs are runs of an add and of a change, so
a run by a change joins the run that waits on its row. A time that an event
writes to a `time` field sets the timer of each workflow that runs `onSchedule`
on that field. That timer starts its run as the default account.

Druks saves the rows of all records first. It then starts the workflows that
name the event in `onEvent`, so such a workflow finds the row that the same
event added. The rows and the runs are in the transaction of the delivery. When
a subscriber fails, the delivery rolls back, and no row and no run stay.

Know these things when you write `saves`:

- The key is one field. A template can join two values in one text key,
  such as `"{{ event.repo }}#{{ event.pr_number }}"` for a pull request.
  A row in a list has the key of its owner and its own key.
- An event writes over a field that a person edits or that a step writes, when
  the event gives it a value by name or through a template.
- An event never removes a row. A person removes a row when a workflow works on
  the record, and a step with `remove` removes rows of a list. The next event
  with that key adds the row again, and the `onRecordAdd` workflows start again.
- A workflow that runs `onRecordAdd` on the record and also names the event in
  `onEvent` gets two runs for the event that adds the row. A workflow that names
  the record in `onRecordChange` and the event in `onEvent` gets two runs for an
  event that changes the row.
- When one event saves two records and one links to the other, put the linked
  record first in the file. Else the link names no row yet, and the row is not
  saved.
- `ticket.created` and `ticket.updated` of GitHub have no `author_is_bot` and no
  `author_can_write`, so Druks drops none of them. Each person who can open or
  edit an issue adds a row.
- The check does not compare the type of a field with the value of the event.
  A value that does not fit shows as a log line when the event arrives.
- A record with `saves` that no workflow works on has no remove action and no
  feed.
- The check does not see a save, as it does not see `onEvent`. A workflow whose
  step causes the event that saves its own record starts itself again.

### A start by an event

When a webhook of Druks publishes an event, Druks starts each workflow of each
enabled App file and each Workflow file that names the event in `onEvent`. The
events are those that a webhook declares as a `WebhookEvent` class;
[GitHub facts](writing-an-app.md#github-facts),
[Stripe facts](writing-an-app.md#stripe-facts) and
[Tracker events](writing-an-app.md#tracker-events) list them.

Under each event, you can give `when`, `actor`, `subject`, `inputs` and
`includeBots`. All five are optional. With `{}`, Druks takes the key and the
inputs by name.
With `when`, Druks reads the template as it reads the `when` of a step. If it
gives false, the event does not start this workflow.

```yaml
workflows:
  - name: publish_site
    record: Peer
    runs:
      onEvent:
        github.repo_pushed:
          when: "{{ event.to_default_branch }}"
          subject: "{{ event.repo }}"
    steps:
      - {name: publish, uses: wrangler-deploy-repo}
  - name: note_push
    runs:
      onEvent:
        github.repo_pushed:
          inputs:
            repository: "{{ event.repo }}"
    inputs:
      - {name: repository, type: text}
      - {name: paths, type: text, many: true, optional: true}
    steps:
      - {name: note, run: note}
```

Druks drops two kinds of event for each workflow before it reads `when`, and a
file cannot turn these drops off: an event whose `author_can_write` is false (a
comment, a review or a pull request of a person who cannot write to the
repository), and an event whose `is_fork` is true (a pull request from a fork).

Druks also drops an event whose `author_is_bot` is true: a comment or a review
of a bot, and a comment or a message that a step of Druks sent. Give
`includeBots: true` under the event to take it. Druks then reads `when` as for
each other event:

```yaml
runs:
  onEvent:
    github.pr_review_submitted:
      includeBots: true
      when: "{{ event.action == 'approve' }}"
```

`includeBots` is for the one event that it is under. An event that does not
have one of the three fields, or has no value in it, is not dropped by that
field.

Druks gives the templates only `event`, `now`, `duration` and `time`. The value
of `event` holds the fields of the event that the delivery has. In `when`,
`actor` and `subject`, a field that the delivery does not have reads as empty.

`subject` gives the key of what the run is about. For a workflow with a
record, that is the key of the row. The workflow
starts on each row with the key that the template gives. Without `subject`,
Druks takes the value of the event with the name of the key field. No such
row means no run, and nothing is recorded. An empty value, and a value that
does not fit the type of the key, name no row. The key of a listed record is
unique only among the rows of one owner row, so one event can find more than
one row: the workflow starts on each of them, in the order of their ids. A
workflow with no record starts with no row.

Under the event, `inputs` maps each input that you name to a template. An
input without a line takes the value of the event with its own name. If a
template reads a field that the delivery lacks, Druks leaves out the whole
line. An empty value is left out. The key field and each input take the
value of the template as a `value` output of that type does. For example,
a text key keeps `"12345"` as text, and a `many` input takes a list.

An event gives a value of the type `agent` only through a line of the file: a
line of `inputs` under the event for an input, and a line of `fields` in
`saves` for a field. Such a value takes nothing by name. For example,
`github.pr_review_submitted` has the field `reviewer`, the GitHub login of the
person who wrote the review. If an input `reviewer` of the type `agent` took
that field, that person chose the agent that the workflow works as. With the
line `reviewer: "{{ event.label }}"` under `github.issue_labeled`, the author
of the file lets a label name the agent.

An input named like a field of the record takes nothing from the event,
because the workflow reads it from the row. Only the `saves` of the record
writes a value of an event to a row. See
[A row that an event saves](#a-row-that-an-event-saves). An input takes no
`default`. Druks reads the `needs` of the workflow with these inputs, as the
start action does. The lines of `inputs` under the event have no effect on a
run that `onRecordAdd` starts.

Without `actor`, the workflow starts as the person behind the event, as a run
that a Python subscriber starts does. When the delivery names no person, the
workflow starts as the default account. When the person has no Druks account, an
app with a team refuses the start, and an app with no team or a Workflow file
starts the workflow as the default account.

With `actor`, the workflow starts as another person, in place of the sender of
the event. The template gives the id that the service of the event gives for a
person, or a list of such ids. Druks reads each id as text, and finds the
account that has a sign-in to that service with that id. A list starts the
workflow one time for each id, in the order of the list. Such a start is a start
by that person: the workflow uses the sign-ins and the browser logins of the
person as when the person starts it by hand. The `actor` of an event is not the
`actor` of a step. The `actor` of a step names a `user` field or input, and only
that step acts with the sign-in of that user.

An `actor` that gives null, no value or an empty list starts no workflow and
leaves no line, as a false `when`. A start with `actor` never starts as the default
account. When Druks finds no account for an id, that start does not start, and
it gives its reason as a start that Druks refuses does. This is also so when no
webhook delivered the event, and when Druks cannot find an account by an id of
the service of the event.

If the template of `when`, `actor` or `subject` fails, Druks skips the workflow and
logs one line with the workflow, the event and the reason. A `when` that does
not give true or false fails. An `actor` that gives a value that is no id and
no list of ids fails: an id is a whole number or a text. A `subject` that gives
a value of the wrong type for the key also fails.

A workflow that does not start because a template in `inputs` fails, because
a value does not fit an input, because a need is empty, or because Druks
refused the account, is skipped. With a row, the row gets one feed line
`workflow.not_started` with the reason. With no row, the log gets one line
with the workflow, the event and the reason. The other workflows and the
Python subscribers still get the event, and the sender gets a 200. A false
`when`, a dropped event and a key that matches no row leave no line.

An event that gives inputs, values for inputs that are no field of the record,
starts a run of its own, which waits its turn on its row. An event that gives no
such input joins the run that waits on the row, as a change does. A start with
`actor` joins only the waiting workflow of the same account, so two persons on
one row each have a waiting workflow of their own. So a row can have more than
one waiting run of a workflow, one for each event with inputs, in the order of
the events. In the short time between
two of them, the newest waiting run gives the status of that workflow on the
row. A workflow with no record has no line: each event starts a run that goes at
once.

The starts happen in the delivery of the webhook, in its transaction, and the
runs enter the queue when the delivery commits. When a subscriber fails, the
delivery rolls back, no run starts, and the provider sends the delivery again. A
delivery whose key the webhook holds starts nothing. A run that an event starts
has no run above it.

Know these things when you write `onEvent`:

- Each event on a row starts the workflow one time, or one time for each id
  that `actor` gives. Twenty pushes start it twenty times, one after the other,
  and Druks has no limit for the line of a row.
- An event with no `author_is_bot`, no `author_can_write` and no `is_fork` is
  never dropped. `ticket.created` and `ticket.updated` of GitHub have none of
  them, so each person who can open or edit an issue on the repository starts
  the workflow, also a person with no Druks account. Druks refuses that person
  when the app has a team. With no team, and in a Workflow file, the workflow starts
  as the default account. Give the app a team when a stranger must not start its
  runs.
- A push or a label of the bot of Druks itself is not dropped: these events
  have no field that names a bot. A workflow that pushes to the branch that it
  listens to starts itself again, one run at a time on a row.
- With `includeBots: true`, a workflow also takes the event of each message
  that its own steps send. A workflow that sends a message for each event that
  it takes starts itself again without end. Give a `when` that takes only the
  events that need an answer.
- When a Python subscriber refuses the person of a delivery, the webhook rolls
  the delivery back and answers 200. The runs and the feed lines of the files in
  that delivery are lost too, and the provider does not send it again.
- The check does not see a start through `onEvent`, and a run that an event
  starts has no run above it, so the limit of 10 runs above a run does not
  count across an event.
- The check does not compare the type of an input with the value of the event.
  A value that does not fit shows when the event arrives, as a feed line or a
  log line.
- A row that holds a sign-in gets no check of its owner: the workflow starts on
  it as the person behind the event.

### A Watcher file

A Watcher file polls a service on a cron and publishes one event for each new
item. It polls with the client of the service: with a call of the client in
`call`, or with the function `poll` that the Python in `run` defines. See
[A watcher that calls a client](#a-watcher-that-calls-a-client). Druks runs it
only when something takes its event: the `saves` of a record, the `onEvent` of
a workflow, or a Python subscriber. Druks logs each unused watcher when it
starts.

A watcher can come with a service. When Druks loads the service, an admin can
select its event in **New workflow** before anyone signs in. You need no
local file for that watcher. If you disable the service, Druks omits its
watchers.

To change the poll or the schedule, put a local Watcher file in
`<DRUKS_DATA_DIR>/manifests/` and restart Druks. A local file with the same
YAML `name` or the same `emits.name` replaces the watcher of the service. The file
name alone has no effect. Two local files cannot share a name or emit the
same event. A watcher cannot emit the event of a webhook.

This local example polls with Python of its own. `<service>` is the slug of the
service, and `<call>` is a watcher call of its client:

```yaml
apiVersion: druks/v1
kind: Watcher
name: <service>-open-items
watches: <service>
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: <service>.item_opened
  key: item_id
  title: title
  fields: [item_id, title]
run: |
  async def poll(client, position, folder):
      position, items = await client.<call>(position, folder)
      # The call also lists the items that a person closed.
      return position, [item for item in items if item["is_open"]]
with:
  folder: <folder>
```

In `emits`, `key` names the field that identifies one item, and `title` names
the field that shows the item to a person. Both are optional, and each names a
field of `fields`. A run that the event starts on a sign-in is about that
item. See [A workflow on a sign-in](#a-workflow-on-a-sign-in).

When the code grows, move `poll` into a Python package that is installed on the
server, and import it:

```yaml
run: from acme_orders.watchers import poll
```

An admin can open **Studio → Watchers** at `/watchers`. Each row shows the
service, how often the watcher polls it and what takes its event. **Latest poll**
shows the last result. If the latest poll of any sign-in failed, the row shows
the most recent of those failures and its cause.

Select a row to see when the watcher polls next. **Pause** stops new polls
for all sign-ins. The row shows who paused the watcher and when. **Resume**
puts it back on its schedule. If nothing takes the event, the watcher has
no schedule to pause.

Select **Open the file** to see the Watcher file in the editor. Each Watcher
file opens for reading only, whether it is local or comes with a service.
For a watcher that comes with a service, **Copy** opens a new Watcher file
with the same text. A copy that keeps the
`name` or the `emits.name` replaces the watcher of the service. A copy with a
name and an event of its own is a second watcher, and it runs only when
something takes its event. Before you save, the page says if the copy replaces
the watcher of the service or runs next to it. The page saves a copy only
when it polls with `call`. The Python in `run` runs inside Druks, so an operator
installs a Watcher file with `run` on the server, as
[A watcher that calls a client](#a-watcher-that-calls-a-client) says. Druks uses
a saved copy at its next start. The page does not change or delete a local
Watcher file. To correct a copy, or to remove a copy that replaces the watcher
of the service by mistake, change or delete its file in
`<DRUKS_DATA_DIR>/manifests/` on the server and restart Druks.

Each tick of the cron starts one run of the watcher for each vault row that it
polls:

- When people sign in to the service, the tick polls each live sign-in that
  allows a Workflow file or an app that takes the event. The owner selects
  the workflows and apps in Settings. Only the owner sees the runs. A Python
  subscriber alone cannot start a poll on a sign-in. See
  [A workflow on a sign-in](#a-workflow-on-a-sign-in).
- When people do not sign in to the service, the tick starts one run on its
  card, as the default account.

A sign-in has at most one run of the watcher at a time. A tick that comes while
a run still goes starts no second run for that sign-in.

`emits.label` is optional. It is a short sentence that says what happens and
where. The dashboard shows it after "When": "When a new email arrives in Gmail".
With no label, the dashboard shows `emits.name`.

A field of `emits.fields` is a name, or a name with a type:
`{name: attendees, type: text, many: true}`. The type is `markdown`, `text`,
`number`, `boolean` or `time`, and `many` makes the field a list. A field with
only a name is a `markdown`. The workflow editor gives the input that it adds
for a field this type. An input takes only a value of its type, so give a field
that holds a list, a number or `true` and `false` its type.

A run gives the call or the poll the position that Druks kept for the watcher
and that vault row. The first tick gives the position null. The call or the poll
returns a pair: the new position and a list of items, also an empty one. The
position is any JSON value, also null. Druks keeps it and gives it back at the
next tick. The watcher decides what a position is: Druks never reads it, and it
keeps no list of the items that it sent. Each item is an object with the fields
of the event, as [A watcher that calls a client](#a-watcher-that-calls-a-client)
says.

At the first tick, return the position of now and no items, unless the old
items must arrive too. Druks saves the new position, and then publishes
`emits.name` once for each item, in the order of the list. A run whose call or
poll fails saves no position and publishes nothing, so the next tick gets the
old position and sends the same items again. When a Python subscriber raises, the
watcher fails with the new position saved. The next tick does not send those
items again. A retry of the failed watcher publishes each of its events again,
so an item can arrive more than once, as the delivery of a webhook can.

A run that fails keeps the old position and publishes nothing.
[A watcher that calls a client](#a-watcher-that-calls-a-client) says when a run
fails. The person of the run gets one notification for the first failure. A run that fails after a
failed run of the same watcher and vault row sends none, until a run passes. A
watcher that does not work shows by its runs: the newest one failed.

The event of a watcher on a sign-in carries `sign_in`, the id of the vault row,
beside the fields of the item. Its items belong to the person who signed in. A
[workflow on a sign-in](#a-workflow-on-a-sign-in) takes it, and so does the
`saves` of a record with one field typed `user`, which shows the item to each
person who can use the app; see [A row that an event saves](#a-row-that-an-event-saves).
Each takes the event only for an app or a Workflow file that the sign-in lists. A
Python subscriber of such an event
takes the parameter `sign_in`. The event of a watcher on a card has no
`sign_in`: each record with `saves` and each workflow with `onEvent` takes it as
the event of a webhook. Druks drops an item that has `author_can_write: false`
or `is_fork: true`, and an item that has `author_is_bot: true` for each entry
without `includeBots: true`, as it drops such an event of a webhook.

#### A watcher that calls a client

A Watcher file polls with the client of the service that it watches. It names a
call of the client in `call`, or it defines the function `poll` in `run`. `with`
gives the other arguments of either by name:

```yaml
call: <service>.<call>
with:
  <argument>: <value>
```

`call` is the slug of the service in `watches`, a dot, and the name of a
watcher call of its client. A client names its calls, as for
[a step that calls a client](#a-step-that-calls-a-client), and a watcher call is
a call whose first argument is `position`. It returns a pair: the new position
and a list of items.

`run` holds Python that defines `async def poll(client, position, ...)` at its
top level, with an `async def` or with an import, as the example in
[A Watcher file](#a-watcher-file) shows. Druks calls `poll` with the client, the
position and the arguments of `with`. `poll` returns the same pair as a watcher
call.

Each value in `with` is a JSON value of the installation, so each sign-in that
the file polls gets the same values. Each call or poll gets its own copy of
`with` and of the position, so a call or a poll that changes them changes
nothing that Druks keeps.

The client is what the `get_client` of the service makes. For a service that
people sign in to, Druks makes it with `get_client(connection)` from the sign-in
of the run. For a service that people do not sign in to, Druks makes it with
`get_client()` from the card.

The client of a Service file has no watcher call, so a watcher of its service
defines `poll` in `run`. `poll` sends its requests with `request`, `send` or
`stream`:

```yaml
apiVersion: druks/v1
kind: Watcher
name: acme-new-orders
watches: acme_orders
runs:
  onSchedule: "*/5 * * * *"
emits:
  name: acme_orders.order_created
  label: A new order arrives
  fields: [order_id, customer, url]
run: |
  async def poll(orders, position):
      # With no "after", this API gives the cursor of now and no orders.
      page = await orders.request("GET", "/orders", params={"after": position} if position else {})
      return page["cursor"], page["orders"]
```

The check reads the client from the return annotation of `get_client`, and it
makes no client. It knows each Service file that it reads, so a new Service
file and its Watcher file pass the check before Druks loads them. The check
refuses the file when:

- The service has no `get_client`.
- The file has `call`, and it watches the service of a Service file, whose
  client has no watcher call.
- People sign in to the service and its `get_client` takes another argument than
  `connection`, or takes `connection` only as a keyword argument. People do not
  sign in to the service and its `get_client` takes an argument.
- The file has `call`, and an annotation of `get_client` names something that
  its module does not have when it runs, such as a name that it imports only
  for type checking.
- The client has no watcher call with the name in `call`. The refusal lists the
  watcher calls of the client.
- `with` does not give an argument that the call requires, or it gives an
  argument that the call does not take.
- The Python in `run` does not parse, it defines no `poll` at its top level,
  or it defines `poll` with a `def` that is not `async`.

The check reads the Python in `run` and runs none of it. It imports no package,
so the package of an import can be on the server only. A package that is not
installed and a `with` that `poll` does not take fail the first poll.

Druks runs the top level of the code again at each try of each poll, before the
60 seconds start. Keep it to imports and definitions. A slow statement there
stops `web` until it ends, and nothing that it sets stays for the next poll.

The run makes the client and polls in `web`, on the app server, with no box.
The client has the token that `get_client(connection)` gets, and that token can
permit each thing that the sign-in grants. `access` does not make it smaller.
The check checks `access`, and the app or the Workflow file that takes the
event asks the person for it, as [The access of a step](#the-access-of-a-step)
says.

The Python in `run` runs inside Druks, so it can read the database and the
vault of Druks. Only an operator installs a Watcher file with `run`, in
`<DRUKS_DATA_DIR>/manifests/` on the server. The page Workflows does not save
it. Python loads a package once, so restart `web` to use a new version of the
package of an import.

Druks keeps the position as the call or the poll returns it, so it must be a
JSON value. Each item must be an object. Druks drops a key of an item that
`emits.fields` does not name. A name that an item does not have is not in the
event, and a null value stays null. A time and an amount become text, such as
`2026-01-02T09:30:00Z` and `9.99`.

The run fails, keeps the old position and publishes nothing when druks.toml
turns off the service, when the sign-in is gone, and when Druks cannot make the
client: the refresh of the sign-in fails, or the card holds no key. It
fails the same way when the call or the poll returns no pair, when the position
is not a JSON value, when an item is not an object or has a value with no JSON
form, and when the call or the poll runs longer than 60 seconds. Druks can stop
a call or a poll only while it waits, for example for an answer of the service.
A `poll` that never waits, such as a loop with no `await`, stops `web` until it
ends. The run also fails at once when the top level of the code raises an
error, such as an import of a package that is not installed, and when the code
calls `sys.exit()`. Raise an error to fail a poll. A call or a poll that fails
for another reason, such as an error of the service, runs again with the saved
position, up to two more times. A poll that writes to the service can write
again on each new try. When the third try fails too, the run fails with its
error and keeps the old position.

#### A workflow on a sign-in

A workflow with no record takes the event of a watcher on a sign-in. It is a
Workflow file, or a workflow of an App file. It has one input typed with the
watched service, and each run is on the sign-in of the event:

```yaml
apiVersion: druks/v1
kind: App
name: mail_digest
workflows:
  - name: summarize
    inputs:
      - {name: account, type: gmail}
      - {name: subject, type: markdown, optional: true}
    runs:
      onEvent:
        gmail.email_received: {}
    steps:
      - name: fetch
        run: 'curl -s -H "Authorization: Bearer $GMAIL" https://gmail.googleapis.com/gmail/v1/users/me/labels'
        access: [gmail.read]
```

The input typed with the service takes the sign-in of the event. Each other
input takes its value by name or from its template in `inputs` under the
event. The run belongs to the person who signed in, and only that person sees
it.

Each run is about one item of the sign-in, such as one email. The Watcher file
names the field of the event that identifies the item in `key`, and the field
that shows the item to a person in `title`. A run waits only for a run of the
same workflow on the same item, so an item that waits for an answer stops no
other item. Druks saves nothing of the item.

To keep a larger thing in order, such as one conversation, give its key in
`subject`. The runs whose `subject` gives the same value go one after the
other:

```yaml
    runs:
      onEvent:
        gmail.email_received:
          subject: "{{ event.thread_id }}"
```

When the Watcher file names no `key` and the event has no `subject`, the run
is on the sign-in itself, and each run waits for the run before it on that
sign-in.

A step gives its box the sign-in when its `access`
names the service of the input, as
[The sign-in in a box](#the-sign-in-in-a-box) says.

A sign-in is one thing, and each app uses it: no app keeps a record of it. The
person who signed in chooses what runs on it. In **Settings → Connections**, on the
page of the service, each sign-in shows one checkbox for each such Workflow file,
and for each app with such a workflow or with a record that saves the event. The
checkbox says "Let Mail Digest use it".
For an app whose record saves the event, the checkbox also says "The people who
use Mail Digest see its items." The event of a sign-in starts only
the Workflow files that the sign-in lists and the workflows of the apps that it
lists, and saves only the rows of those apps. The watcher polls a sign-in only
while it lists one that takes the event. A new sign-in lists nothing. Nothing but
such an event starts the workflow, because only that event gives a sign-in.

A watcher belongs to the installation. Its YAML `name` gives the run kind.
The Schedules page omits all watchers. To change the poll interval, change
the cron in a local Watcher file and restart Druks.

Know these things when you write a Watcher file:

- A sign-in is polled while it lists an app or a Workflow file that takes the
  event. To stop, clear the checkbox of each one in Settings, or remove the
  sign-in. A sign-in that its person disconnected is not polled. When the
  provider ended the sign-in, the first poll that it refuses ends it in Druks
  too. The person gets one notification, the run does not fail, and no later
  tick polls the sign-in. When the person connects it again, the watcher goes
  on from the old position.
- Druks keeps one position for each YAML name and vault row. A replacement
  with the same name must read that position. To start from null, give the
  watcher a new YAML name. When you remove the local file and restart Druks,
  the watcher of the service resumes from its own saved position.
- The time limit is 60 seconds, and no key of the file changes it.
- Druks has no limit for the number of items of one tick.

### Python code of an App file

An App file holds no Python. When the app needs code that the file cannot
say, such as a dashboard page or a webhook, the file names one installed
package with `python`:

```yaml
python: acme_reports
```

That package is the package of the app. Druks loads its `pages`,
`workflows`, `webhooks`, `routes` and `subscribers` modules, as it does for a
Python app, and what they declare belongs to the app of the file. The records,
the instructions and the workflows of the file stay in the file.

Before Druks loads the modules of the package, it makes the classes of the
file in the module `<package>.manifest`. This module is only in memory. Code
of the package imports the classes from there:

```python
from druks import ui

from acme_reports.manifest import Report
```

The package registers no app of its own, so it has no `druks.apps` entry
point. The App file is the app. Two App files cannot name one package.
