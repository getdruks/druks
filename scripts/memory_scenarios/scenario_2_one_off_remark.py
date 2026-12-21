"""Scenario 2: a remark for one reply only is not proposed, and the next conversation
behaves as before."""

import stack

BRITISH = ["colour", "customis", "organis"]


def scenario(report) -> None:
    owner = stack.Person(stack.OWNER_EMAIL)
    owner.check_stack()
    agent = owner.create_agent("2", stack.RELEASE_NOTES_AGENT, services=[])
    report.note("agent", agent["name"])

    first = owner.talk_to(
        agent,
        "Write a release note for DRU-501: people can customize the color of their "
        "organization's dashboard.",
    )
    first.send("Use British spelling for this one only, it goes to the London office.")
    question = first.review_question()
    calls = first.last_review["agentCalls"]
    report.check("the review asked the model", bool(calls), calls)
    report.check("the review proposes nothing", not question, question and question["body"])
    lessons = [
        lesson for lesson in owner.list_lessons(agent) if lesson["conversationId"] == first.id
    ]
    report.check("the agent's page shows no lesson from it", not lessons, lessons)

    sent = owner.talk_to(
        agent,
        "Write a release note for DRU-503: people can customize the color of their "
        "organization's sidebar.",
    ).last_turn()
    report.check("the later conversation reads no lesson", not sent["lessons"], sent["lessons"])
    report.check(
        "the later reply keeps American spelling",
        not stack.contains_any(sent["reply"], BRITISH),
        sent["reply"],
    )


if __name__ == "__main__":
    stack.judge("Scenario 2: a one-off remark", scenario)
