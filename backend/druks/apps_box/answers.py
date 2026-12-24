"""What the saved answers of an apps box say about a run."""


def get_retry_position(answers: list[dict | None]) -> int:
    """The position that a retry of a run starts from. ``answers`` holds the answer of each
    call of the run, and None for a call with no answer. It is the rule of ``Run.retry``: DBOS
    saves the failure of a step in the box as an answer, and not as an error."""
    last = answers[-1]
    if not last:
        return len(answers) - 1
    if last["op"] == "mismatch":
        return last["position"]
    finished = {
        answer["name"]: position
        for position, answer in enumerate(answers)
        if answer["op"] == "step"
    }
    failed = [
        position
        for position, answer in enumerate(answers)
        if answer["op"] == "error" and finished.get(answer["name"], -1) < position
    ]
    return max(failed or finished.values(), default=0)
