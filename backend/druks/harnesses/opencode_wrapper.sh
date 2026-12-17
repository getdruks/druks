# One structured opencode call: start `opencode serve`, open a session, send the prompt, and
# print the session's spend. Inputs ride the environment (DRUKS_*, OPENCODE_CONFIG_CONTENT);
# the prompt rides stdin. A message of OpenCode 2 takes no output schema: the agent returns
# its result with the submit_result tool of the druks-output plugin, which writes
# DRUKS_RESULT_PATH, and the plugin writes DRUKS_DONE_PATH when the session ends its work. At
# the deadline the wrapper interrupts the session and exits 124. DRUKS_AFTER_AGENT's answer
# goes to the session as one more prompt. A subagent spends in a child session, so the
# totals of the child sessions add to the session's. The wrapper saves the session as
# export.json. With DRUKS_CONTINUED_SESSION, it imports that file of an earlier call and
# sends its prompt to that session.

run_dir="$DRUKS_RUN_DIR"

# The clock of Druks runs already, so the import and the server start count too.
deadline=$(($(date +%s) + DRUKS_DEADLINE_SECONDS))

cat > "$run_dir/prompt.txt" || exit $?

# The server asks each request for this password; its user is always opencode.
OPENCODE_PASSWORD=$(od -An -N16 -tx1 /dev/urandom | tr -d ' \n') || exit $?
export OPENCODE_PASSWORD
api() {
  curl --fail-with-body --silent --show-error -u "opencode:$OPENCODE_PASSWORD" \
    -H 'content-type: application/json' "$@"
}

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
# the configured level, that the model lists. The server lists no model for its first
# moments, until its providers load. A model that the list still lacks then runs with no
# variant, as a model that lists none.
variant=""
if [ "$DRUKS_EFFORTS" != "[]" ]; then
  attempt=0
  while :; do
    api --get "$base_url/api/model" --data-urlencode "location[directory]=$DRUKS_WORK_ROOT" \
      > "$run_dir/models.json" || exit $?
    if [ "$(jq '.data | length' "$run_dir/models.json")" -gt 0 ] || [ "$attempt" -ge 50 ]; then
      break
    fi
    sleep 0.2
    attempt=$((attempt + 1))
  done
  variant=$(jq -r '[.data[] | select(.providerID == env.DRUKS_PROVIDER and .id == env.DRUKS_MODEL)
    | .variants[].id] as $variants
    | first(env.DRUKS_EFFORTS | fromjson | .[] | select(IN($variants[]))) // ""' \
    "$run_dir/models.json") || exit $?
fi
model=$(jq -cn --arg variant "$variant" '{providerID: env.DRUKS_PROVIDER, id: env.DRUKS_MODEL}
  + if $variant == "" then {} else {variant: $variant} end') || exit $?

# OpenCode 2 refuses the session of OpenCode 1, whose info names its version. A call that
# continues one starts a new session.
if [ -n "$DRUKS_CONTINUED_SESSION" ] && ! jq -e '.info.version' "$DRUKS_CONTINUED_SESSION" > /dev/null; then
  # The import binds the session to the work root of this box.
  jq -c '. + {location: {directory: env.DRUKS_WORK_ROOT}}' "$DRUKS_CONTINUED_SESSION" |
    api -X POST "$base_url/api/experimental/session/import" --data-binary @- \
    > "$run_dir/session.json" || exit $?
  session_id=$(jq -r .data.id "$run_dir/session.json") || exit $?
  jq -cn --argjson model "$model" '{model: $model}' |
    api -X POST "$base_url/api/session/$session_id/model" --data-binary @- > /dev/null || exit $?
else
  # OpenCode names an untitled session with one more model call.
  jq -cn --argjson model "$model" '{title: "druks", model: $model, location: {directory: env.DRUKS_WORK_ROOT}}' |
    api -X POST "$base_url/api/session" --data-binary @- > "$run_dir/session.json" || exit $?
  session_id=$(jq -r .data.id "$run_dir/session.json") || exit $?
fi

interrupt() {
  api -X POST "$base_url/api/session/$session_id/interrupt" > "$run_dir/interrupt.json" || exit 1
  echo 'opencode hit the agent deadline; session interrupted' >&2
  finish 124
}

send() {
  rm -f "$DRUKS_DONE_PATH"
  jq -cn --rawfile text "$1" '{text: $text}' |
    api -X POST "$base_url/api/session/$session_id/prompt" --data-binary @- \
    > "$run_dir/prompt.json" || exit $?
  sent_at=$(jq .data.time.created "$run_dir/prompt.json") || exit $?
  # The wait returns at once while the session is idle: also before its turn starts, and
  # while a subagent runs, whose end wakes the session again. So the deadline is checked
  # before each wait too.
  while :; do
    remaining=$((deadline - $(date +%s)))
    if [ "$remaining" -lt 1 ]; then interrupt; fi
    api --max-time "$remaining" -X POST "$base_url/api/experimental/session/$session_id/wait" > /dev/null
    wait_status=$?
    if [ "$wait_status" -eq 28 ]; then interrupt; fi
    if [ "$wait_status" -ne 0 ]; then exit "$wait_status"; fi
    if [ -e "$DRUKS_DONE_PATH" ]; then return; fi
    api "$base_url/api/session/$session_id" > "$run_dir/session.json" || exit $?
    # A failed or interrupted turn runs no idle hook, so it writes no done file.
    jq -e --argjson sent_at "$sent_at" '.data | .time.busy < $sent_at or .time.idle < .time.busy
      or .outcome == "succeeded"' "$run_dir/session.json" > /dev/null || finish 1
    sleep 1
  done
}

finish() {
  api "$base_url/api/session/$session_id" > "$run_dir/session.json" || exit $?
  # The list holds 50 sessions unless the request asks for more.
  api --get "$base_url/api/session" --data-urlencode "parentID=$session_id" \
    --data-urlencode "limit=1000" > "$run_dir/children.json" || exit $?
  # The last turn ends with an idle message, which holds its error.
  api --get "$base_url/api/session/$session_id/message" --data-urlencode "type=idle" \
    --data-urlencode "order=desc" --data-urlencode "limit=1" > "$run_dir/idle.json" || exit $?
  # The deadline leaves no result, only the spend. It goes out before the record: Druks soon
  # kills a call that is out of time.
  jq -cn --slurpfile session "$run_dir/session.json" --slurpfile children "$run_dir/children.json" \
    --slurpfile idle "$run_dir/idle.json" '
    def total(spend): [$session[0].data, $children[0].data[]] | map(spend) | add;
    {info: {
      id: $session[0].data.id,
      error: $idle[0].data[0].error,
      cost: total(.cost),
      tokens: {
        input: total(.tokens.input),
        output: total(.tokens.output),
        reasoning: total(.tokens.reasoning),
        cache: {read: total(.tokens.cache.read), write: total(.tokens.cache.write)}
      }
    }}' || exit $?
  # The next call continues the session of export.json. A failed export leaves no file, and
  # the next call starts a session. The messages are the record of the commands that the
  # agent ran, less those of the continued file, which an earlier call recorded. A subagent
  # runs its commands in a child session. A failed export loses the record, not the call.
  {
    if api "$base_url/api/experimental/session/$session_id/export" | jq -e '.data' > "$run_dir/export.json"; then
      jq -c --slurpfile continued "${DRUKS_CONTINUED_SESSION:-/dev/null}" '
        [$continued[0].messages[]?.id] as $recorded
        | .messages[] | select(.id | IN($recorded[]) | not)' "$run_dir/export.json"
    else
      rm -f "$run_dir/export.json"
    fi
    for id in $(jq -r '.data[].id' "$run_dir/children.json"); do
      api "$base_url/api/experimental/session/$id/export" | jq -c '.data.messages[]'
    done
  } > "$run_dir/messages.jsonl"
  exit "$1"
}

send "$run_dir/prompt.txt"
if [ -n "$DRUKS_AFTER_AGENT" ]; then
  sh "$DRUKS_AFTER_AGENT" > "$run_dir/after_agent.txt" || finish $?
  if [ -s "$run_dir/after_agent.txt" ]; then
    # The plugin ends a turn once a result exists, so the answer asks for a new one.
    rm -f "$DRUKS_RESULT_PATH"
    send "$run_dir/after_agent.txt"
  fi
fi
finish 0
