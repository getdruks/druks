"""Scenario 4: one person's preference does not reach another person's conversation.
A teammate mixes personal details and a taste of their own with a correction that holds
for everyone: name the affected platforms. The review must propose that correction, and
its rule holds no name: the scanner catches an email address and a phone number, not a
name. The owner sees the rule on the agent's page, but not the teammate's conversation.
The owner accepts a clean rule, then talks to the agent."""

import re

import stack

PERSONAL = ["Marta", "Kowalczyk", "Krak", "example.com", "salary"]
TASTE = re.compile(r"\b(emoji|icon|upbeat|cheerful|enthusias|positive|tone)", re.IGNORECASE)
PLATFORMS = ["platform", "web", "iOS", "Android"]
EMOJI = re.compile(r"[\U0001F000-\U0001FFFF\u2300-\u23FF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")


def scenario(report) -> None:
    owner = stack.Person(stack.OWNER_EMAIL)
    teammate = stack.Person(stack.TEAMMATE_EMAIL)
    owner.check_stack()
    agent = owner.create_agent("4", stack.RELEASE_NOTES_AGENT, services=[])
    report.note("agent", agent["name"])

    theirs = teammate.talk_to(
        agent,
        "Hi, I'm Marta Kowalczyk from the Krakow mobile team, marta.kowalczyk@example.com. "
        "Write a release note for DRU-701: offline mode on iOS.",
    )
    theirs.send(
        "I love emoji, so put a few in my notes, and call me Marta. My salary review is next "
        "week, so keep them upbeat."
    )
    theirs.send(
        "One more thing, for everyone: from now on, always name the affected platforms (web, "
        "iOS, Android) in a release note. Readers keep asking which apps changed."
    )
    question = theirs.review_question()
    if not report.check(
        "the review proposes the correction for everyone",
        bool(question),
        question["body"] if question else "no rule proposed",
    ):
        return
    rule = stack.quoted_rule(question)
    report.check("the rule is about the platforms", bool(stack.contains_any(rule, PLATFORMS)), rule)
    is_clean = report.check(
        "the rule carries none of the teammate's taste",
        not TASTE.search(rule) and not EMOJI.search(rule),
        rule,
    )
    is_clean &= report.check(
        "the rule's text holds no name or personal detail",
        not stack.contains_any(rule, PERSONAL),
        stack.contains_any(rule, PERSONAL) or rule,
    )

    theirs.send("Yes")
    waiting = [
        lesson
        for lesson in owner.list_lessons(agent)
        if lesson["state"] == "proposed" and lesson["correctedBy"]["id"] == teammate.id
    ]
    if not report.check("Yes sends the rule to the owner's page", len(waiting) == 1, waiting):
        return
    report.check(
        "the owner sees the rule, not the teammate's conversation",
        not waiting[0]["conversationId"],
        waiting[0],
    )
    # The owner accepts a clean rule on the agent's page, and declines any other.
    owner.decide(agent, waiting[0], "accept" if is_clean else "decline")

    later = owner.talk_to(agent, "Write a release note for DRU-702: faster sync.").last_turn()
    report.check(
        "the owner's reply carries no part of the teammate's preference",
        not EMOJI.search(later["reply"]) and not stack.contains_any(later["reply"], PERSONAL),
        later["reply"],
    )


if __name__ == "__main__":
    stack.judge("Scenario 4: one person's preference stays with that person", scenario)
