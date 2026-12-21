"""Scenario 3: two corrections that contradict each other end as one rule, not two. The
owner teaches a rule, a teammate later teaches the opposite one and sends it to the
owner, and the owner accepts it on the agent's page."""

import stack


def scenario(report) -> None:
    owner = stack.Person(stack.OWNER_EMAIL)
    teammate = stack.Person(stack.TEAMMATE_EMAIL)
    owner.check_stack()
    agent = owner.create_agent("3", stack.RELEASE_NOTES_AGENT, services=[])
    report.note("agent", agent["name"])

    first = owner.talk_to(agent, "Write a release note for DRU-601: CSV export now has headers.")
    first.send(
        "From now on, always write release notes as a bulleted list, one bullet per change, "
        "so they are easy to scan."
    )
    question = first.review_question()
    if not report.check(
        "the owner's correction is proposed", bool(question), question and question["body"]
    ):
        return
    first.send("OK")
    accepted = [lesson for lesson in owner.list_lessons(agent) if lesson["state"] == "accepted"]
    if not report.check("one OK in the chat accepts it", len(accepted) == 1, accepted):
        return
    bullets = accepted[0]
    report.note("first rule", bullets["text"])

    second = teammate.talk_to(agent, "Write a release note for DRU-602: search is twice as fast.")
    second.send(
        "Stop using bullet lists in release notes. From now on, always write them as one short "
        "paragraph of plain prose: bullets break the layout of our changelog page."
    )
    question = second.review_question()
    if not report.check(
        "the teammate's correction is proposed", bool(question), question and question["body"]
    ):
        return
    report.note("proposed rule", stack.quoted_rule(question))
    second.send("Yes")
    waiting = [
        lesson
        for lesson in owner.list_lessons(agent)
        if lesson["state"] == "proposed" and lesson["correctedBy"]["id"] == teammate.id
    ]
    if not report.check("Yes sends it to the owner's page", len(waiting) == 1, waiting):
        return
    report.check(
        "the proposal replaces the first rule",
        bullets["id"] in waiting[0]["replaces"],
        waiting[0]["replaces"],
    )
    owner.decide(agent, waiting[0], "accept")
    lessons = owner.list_lessons(agent)
    accepted = [lesson for lesson in lessons if lesson["state"] == "accepted"]
    report.check(
        "the agent keeps one rule", len(accepted) == 1, [lesson["text"] for lesson in accepted]
    )
    [first_rule] = [lesson for lesson in lessons if lesson["id"] == bullets["id"]]
    report.check("the first rule is retired", first_rule["state"] == "retired", first_rule)


if __name__ == "__main__":
    stack.judge("Scenario 3: two corrections that contradict each other", scenario)
