# One structured opencode call: start `opencode serve`, open a session, POST
# the message with the contract schema, and print the newest response with the
# session's spend. Inputs ride the environment (DRUKS_*, OPENCODE_CONFIG_CONTENT); the
# prompt rides stdin. The message POSTs carry the deadline — an unsatisfiable
# schema loops forever server-side, so on expiry the wrapper aborts the session
# and exits 124. DRUKS_AFTER_AGENT's answer goes to the session as one more
# message. A POST returns the spend of its last model call only; the session
# totals count every model call, so they replace it. A subagent spends in a
# child session, so the totals of the child sessions add to them. The wrapper
# saves the session as export.json. With DRUKS_CONTINUED_SESSION, it imports
# that file of an earlier call and sends its messages to that session.

run_dir="$DRUKS_RUN_DIR"

write_request() {
  jq -cn --rawfile text "$1" --arg variant "$variant" '{
    model: {providerID: env.DRUKS_PROVIDER, modelID: env.DRUKS_MODEL},
    parts: [{type: "text", text: $text}],
    format: {type: "json_schema", schema: env.DRUKS_SCHEMA | fromjson},
  } + if $variant == "" then {} else {variant: $variant} end' > "$run_dir/request.json"
}

# The clock of Druks runs already, so the import and the server start count too.
deadline=$(($(date +%s) + DRUKS_DEADLINE_SECONDS))

mkdir -p "$run_dir" &&
cat > "$run_dir/prompt.txt" || exit $?

# The import binds the session to the folder that it runs in, the work root of this box.
if [ -n "$DRUKS_CONTINUED_SESSION" ]; then
  opencode import "$DRUKS_CONTINUED_SESSION" > /dev/null || exit $?
fi

opencode serve --hostname 127.0.0.1 --port 0 > "$run_dir/opencode.log" 2>&1 &
server_pid=$!
cleanup() { kill "$server_pid" 2>/dev/null || true; wait "$server_pid" 2>/dev/null || true; }
trap cleanup EXIT HUP INT TERM

# `--port 0` prefers the default port and falls back to an ephemeral one, so
# the listening banner is the only source of the base URL.
base_url=""
attempt=0
while [ "$attempt" -lt 50 ]; do
  # The liveness check comes before the read, so a server that wrote its banner and
  # then exited still gets one last read.
  alive=1
  kill -0 "$server_pid" 2>/dev/null || alive=0
  base_url=$(sed -n 's/.*listening on \(http:\/\/127\.0\.0\.1:[0-9]*\).*/\1/p' "$run_dir/opencode.log" | head -n 1)
  if [ -n "$base_url" ] || [ "$alive" -eq 0 ]; then break; fi
  sleep 0.1
  attempt=$((attempt + 1))
done
if [ -z "$base_url" ]; then
  cat "$run_dir/opencode.log" >&2
  exit 1
fi

# An effort is a variant of the model. The call runs at the highest variant, at or below
# the configured level, that the model lists.
variant=""
if [ "$DRUKS_EFFORTS" != "[]" ]; then
  curl --fail --silent --show-error "$base_url/provider?directory=$DRUKS_WORKSPACE_QUERY" \
    > "$run_dir/provider.json" || exit $?
  variant=$(jq -r '(.all[] | select(.id == env.DRUKS_PROVIDER) | .models[env.DRUKS_MODEL].variants // {})
    as $variants | first(env.DRUKS_EFFORTS | fromjson | .[] | select(in($variants))) // ""' \
    "$run_dir/provider.json") || exit $?
fi
write_request "$run_dir/prompt.txt" || exit $?

if [ -n "$DRUKS_CONTINUED_SESSION" ]; then
  session_id=$(jq -r .info.id "$DRUKS_CONTINUED_SESSION") || exit $?
else
  # opencode writes a title for an untitled session with one more model call,
  # and records no usage for it.
  curl --fail --silent --show-error -X POST \
    "$base_url/session?directory=$DRUKS_WORKSPACE_QUERY" \
    -H 'content-type: application/json' --data '{"title": "druks"}' > "$run_dir/session.json" || exit $?
  session_id=$(jq -r .id "$run_dir/session.json") || exit $?
fi

send() {
  remaining=$((deadline - $(date +%s)))
  if [ "$remaining" -lt 1 ]; then remaining=1; fi
  curl --fail-with-body --silent --show-error --max-time "$remaining" \
    -X POST "$base_url/session/$session_id/message" \
    -H 'content-type: application/json' \
    --data-binary @"$run_dir/request.json" > "$run_dir/response.json"
  message_status=$?
  if [ "$message_status" -eq 28 ]; then
    curl --fail --silent --show-error -X POST \
      "$base_url/session/$session_id/abort" \
      -H 'content-type: application/json' --data '{}' > "$run_dir/abort.json" || exit 1
    echo 'opencode hit the agent deadline; session aborted' >&2
    finish 124
  fi

  if [ "$message_status" -ne 0 ]; then
    cat "$run_dir/response.json"
    echo
    exit "$message_status"
  fi
  jq -e '.info.error | not' "$run_dir/response.json" > /dev/null || finish $?
}

finish() {
  curl --fail --silent --show-error "$base_url/session/$session_id" \
    > "$run_dir/session.json" || exit $?
  curl --fail --silent --show-error "$base_url/session/$session_id/children" \
    > "$run_dir/children.json" || exit $?
  # The deadline leaves no response, only the spend. It goes out before the exports: Druks
  # soon kills a call that is out of time.
  jq -cn --slurpfile session "$run_dir/session.json" --slurpfile children "$run_dir/children.json" \
    --slurpfile response "$run_dir/response.json" '
    def total(spend): [$session[0], $children[0][]] | map(spend) | add;
    {info: ($response[0].info + {
      cost: total(.cost),
      tokens: {
        input: total(.tokens.input),
        output: total(.tokens.output),
        reasoning: total(.tokens.reasoning),
        cache: {read: total(.tokens.cache.read), write: total(.tokens.cache.write)}
      }
    })}' || exit $?
  # The next call continues the session of export.json. A failed export leaves no file, and
  # the next call starts a session. An export names itself on stderr, whose last line holds
  # the reason of a failed call, so it writes to export.log. The wrapper prints only the last
  # response. The messages are the record of the commands that the agent ran, less those of
  # the continued file, which an earlier call recorded. The server refuses to list the
  # messages of a session whose call sent a schema; an export does not. A subagent runs its
  # commands in a child session. OpenCode gives a subagent no task tool, so it starts no
  # session of its own. A failed export loses the record, not the call.
  {
    if opencode export "$session_id" > "$run_dir/export.json" 2> "$run_dir/export.log"; then
      jq -c --slurpfile continued "${DRUKS_CONTINUED_SESSION:-/dev/null}" '
        [$continued[0].messages[]?.info.id] as $recorded
        | .messages[] | select(.info.id | IN($recorded[]) | not)' "$run_dir/export.json"
    else
      rm -f "$run_dir/export.json"
    fi
    for id in $(jq -r '.[].id' "$run_dir/children.json"); do
      opencode export "$id" 2>> "$run_dir/export.log" | jq -c '.messages[]'
    done
  } > "$run_dir/messages.jsonl"
  exit "$1"
}

send
if [ -n "$DRUKS_AFTER_AGENT" ]; then
  sh "$DRUKS_AFTER_AGENT" > "$run_dir/after_agent.txt" || finish $?
  if [ -s "$run_dir/after_agent.txt" ]; then
    write_request "$run_dir/after_agent.txt" || exit $?
    send
  fi
fi
finish 0
