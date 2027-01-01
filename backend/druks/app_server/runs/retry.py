"""What the saved answers of an app server say about a run."""

# The answers that core does nothing for but save them, or end the run.
_OPS_OF_THE_APP_SERVER = {"step", "error", "announce", "done", "failed", "mismatch"}


def get_retry_position(answers: list[dict | None], failed_operations: set[int]) -> int:
    """The position that a retry of a run starts from. ``answers`` holds the answer of each
    call of the run, and None for a call with no answer. ``failed_operations`` holds the
    positions of the operations that core could not do, and of the steps with an action that
    core refused. It is the rule of ``Run.retry``: DBOS
    saves the failure of a step in the app server as an answer, and not as an error."""
    last = answers[-1]
    if not last:
        return len(answers) - 1
    if last["op"] == "mismatch":
        return last["position"]
    if last["op"] not in _OPS_OF_THE_APP_SERVER:
        # The run stopped while core did this operation.
        return _find_retry_start(answers, len(answers) - 1)
    finished = {}
    failed = {}
    for position, answer in enumerate(answers):
        if answer["op"] == "error" or position in failed_operations:
            failed[position] = _get_operation_identity(answer)
        elif "name" in answer:
            finished[_get_operation_identity(answer)] = position
    unrepaired = [
        position for position, identity in failed.items() if finished.get(identity, -1) < position
    ]
    steps = [position for (op, _), position in finished.items() if op in ("step", "instruction")]
    return _find_retry_start(answers, max(unrepaired or steps, default=0))


def _find_retry_start(answers: list[dict], position: int) -> int:
    """Where a retry of the operation at ``position`` starts. For the script and the call of
    a step of a file, and for the pin of a repository, that is the read before it, so a person
    can correct a field first. For a write, it is the check of its users and files in core, so
    an admin can give a user the app first."""
    operation = answers[position]
    if operation["op"] == "pin":
        return position - 1
    if position and answers[position - 1]["op"] == "values":
        return position - 1
    if operation["op"] not in ("run", "call"):
        return position
    return max(
        earlier
        for earlier, answer in enumerate(answers[:position])
        if answer["op"] == "step" and answer["name"] == operation["name"]
    )


def _get_operation_identity(answer: dict) -> tuple[str, str]:
    """What a later try of the same operation has too."""
    # The end of the body has no name, and can bring an action that core refuses.
    return "step" if answer["op"] == "error" else answer["op"], answer.get("name", "")
