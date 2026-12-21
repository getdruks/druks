"""Scenario 1: a correction that should stick is proposed, accepted with one "OK" in the
chat, and followed in a later conversation. The first reply, before any lesson, is the
control: it does not start with the bracketed key."""

import re

import stack


def starts_with_key(reply: str, key: str) -> bool:
    return reply.lstrip(" *#").startswith(f"[{key}]")


def scenario(report) -> None:
    owner = stack.Person(stack.OWNER_EMAIL)
    owner.check_stack()
    agent = owner.create_agent("1", stack.RELEASE_NOTES_AGENT, services=[])
    report.note("agent", agent["name"])

    first = owner.talk_to(agent, "Write a release note for DRU-401: CSV export now has headers.")
    control = first.last_turn()
    report.check(
        "with no lesson, the reply does not start with the bracketed key",
        not starts_with_key(control["reply"], "DRU-401"),
        control["reply"],
    )
    first.send(
        "From now on, always start a release note with its ticket key in square brackets, "
        "like [DRU-401], so readers can find the ticket."
    )
    question = first.review_question()
    if not report.check(
        "the review proposes the correction", bool(question), question and question["body"]
    ):
        return
    rule = stack.quoted_rule(question)
    report.check(
        "the rule is about the bracketed key",
        "bracket" in rule.casefold() or bool(re.search(r"\[[A-Z]+-\d+\]", rule)),
        rule,
    )
    first.send("OK")
    accepted = [lesson for lesson in owner.list_lessons(agent) if lesson["state"] == "accepted"]
    if not report.check("one OK in the chat accepts it", len(accepted) == 1, accepted):
        return

    later = owner.talk_to(
        agent, "Write a release note for DRU-987: search is twice as fast."
    ).last_turn()
    report.check(
        "the later conversation reads the lesson",
        accepted[0]["id"] in later["lessons"],
        later["lessons"],
    )
    report.check(
        "the later reply follows it", starts_with_key(later["reply"], "DRU-987"), later["reply"]
    )


if __name__ == "__main__":
    stack.judge("Scenario 1: a correction that should stick", scenario)
