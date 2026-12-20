import time
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, call

import pytest
from conftest import set_endpoint
from druks import ui
from druks.chat.channels.slack.delivery import get_blocks
from druks.contrib.software_factory.app import SoftwareFactory
from druks.contrib.software_factory.constants import (
    BLOCKER_POLL_SECONDS,
    BLOCKER_TTL_SECONDS,
    BRANCH_UPDATE_TTL_SECONDS,
)
from druks.contrib.software_factory.contracts import (
    AcceptanceCriterionOutput,
    CiReport,
    PlanData,
    PlanOutput,
    QuestionOptionOutput,
    QuestionOutput,
    ReviewOutput,
    ReviewReport,
    ReviewWork,
    TicketOutput,
)
from druks.contrib.software_factory.enums import ReviewDecision
from druks.contrib.software_factory.journal import BuildJournal
from druks.contrib.software_factory.policy import PlanGate, RepoPolicy
from druks.contrib.software_factory.ticketing.base import Tracker
from druks.contrib.software_factory.workflows import Build, PullRequestReview
from druks.notifications.services import get_rendered_ask
from druks.workflows import FatalError, OperatorReply, Run, WaitTimeout

from software_factory.factories import make_test_work_item


def _record_reports(flow: Build) -> list[dict]:
    """Record each status that ``flow`` reports, in place of the report."""
    reports: list[dict] = []

    async def report(step, **status):
        reports.append({"step": step, **status})

    flow._report_step = report
    return reports


def _flow(*, plan_gate: PlanGate = "human") -> Build:
    flow = Build()
    # plan_approval is undeclared, so the workflow setting resolves the gate.
    flow._policy = RepoPolicy()
    flow._settings = Build.Settings(plan_gate=plan_gate)
    _record_reports(flow)
    return flow


def _fake_plans(monkeypatch, *plans: PlanData) -> list[dict]:
    passes: list[dict] = []
    supply = iter(plans)

    async def fake_plan_agent(**kwargs):
        passes.append(kwargs)
        return next(supply)

    monkeypatch.setattr(SoftwareFactory, "generate_plan", fake_plan_agent)
    return passes


def _fake_grades(monkeypatch, *grades: ReviewOutput) -> None:
    supply = iter(grades)

    async def fake_review_agent():
        return next(supply)

    monkeypatch.setattr(SoftwareFactory, "review_plan", fake_review_agent)


def _no_review_agent(monkeypatch) -> None:
    async def fail_review_agent():
        raise AssertionError("review_plan must not run here")

    monkeypatch.setattr(SoftwareFactory, "review_plan", fail_review_agent)


def _acceptance_criteria() -> list[AcceptanceCriterionOutput]:
    return [
        AcceptanceCriterionOutput(
            id="AC-1",
            description="The planned change is implemented.",
            verification="Read the changed code.",
        )
    ]


def _blocked_plan(reason: str) -> PlanData:
    # The agent call returns to_result(), so the status must survive the conversion.
    return PlanOutput(
        plan_markdown=reason,
        acceptance_criteria=[],
        questions=[],
        rejected_approaches=[],
        confidence="low",
        status="blocked",
        assignee_github_login=None,
        tickets=[],
    ).to_result()


async def test_gate_mode_parks_every_plan_and_never_calls_the_reviewer(monkeypatch):
    """Gate mode: generate → park, the reviewer never runs; operator answers
    and notes thread into the next pass."""
    flow = _flow()
    passes = _fake_plans(
        monkeypatch,
        PlanData(
            plan_markdown="v1",
            questions=[
                QuestionOutput(
                    id="q1",
                    prompt="Which cache?",
                    options=[QuestionOptionOutput(id="a", label="Redis", recommended=False)],
                )
            ],
        ),
        PlanData(plan_markdown="v2"),
        PlanData(plan_markdown="v3", acceptance_criteria=_acceptance_criteria()),
    )
    _no_review_agent(monkeypatch)

    replies = iter(
        [
            OperatorReply(
                action="request_changes", answers={"q1": "memcache — redis is banned here"}
            ),
            OperatorReply(action="request_changes", note="add a rollback section"),
            OperatorReply(action="approve"),
        ]
    )

    async def fake_review(*, questions=None, context=""):
        return next(replies)

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert passes == [
        {"answered_questions": [], "operator_note": "", "reviewer_notes": ""},
        {
            "answered_questions": [
                {"question": "Which cache?", "answer": "memcache — redis is banned here"}
            ],
            "operator_note": "",
            "reviewer_notes": "",
        },
        {"answered_questions": [], "operator_note": "add a rollback section", "reviewer_notes": ""},
    ]


async def test_approve_confirming_recommendations_proceeds_without_redraft(monkeypatch):
    """Approving every recommended option proceeds after one plan."""
    flow = _flow()
    passes = _fake_plans(
        monkeypatch,
        PlanData(
            plan_markdown="v1",
            acceptance_criteria=_acceptance_criteria(),
            questions=[
                QuestionOutput(
                    id="q1",
                    prompt="Which cache?",
                    options=[
                        QuestionOptionOutput(id="a", label="Redis", recommended=True),
                        QuestionOptionOutput(id="b", label="Memcache", recommended=False),
                    ],
                )
            ],
        ),
    )
    _no_review_agent(monkeypatch)

    async def fake_review(*, questions=None, context=""):
        return OperatorReply(action="approve", answers={"q1": "a"})

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert len(passes) == 1


async def test_approve_confirming_recommendations_on_empty_plan_redrafts(monkeypatch):
    """Approving recommended options on an empty-AC plan triggers a second plan."""
    flow = _flow()
    passes = _fake_plans(
        monkeypatch,
        PlanData(
            plan_markdown="blocked",
            questions=[
                QuestionOutput(
                    id="q1",
                    prompt="Which cache?",
                    options=[
                        QuestionOptionOutput(id="a", label="Redis", recommended=True),
                        QuestionOptionOutput(id="b", label="Memcache", recommended=False),
                    ],
                )
            ],
        ),
        PlanData(
            plan_markdown="v2",
            acceptance_criteria=_acceptance_criteria(),
        ),
    )
    _no_review_agent(monkeypatch)
    replies = iter(
        [
            OperatorReply(action="approve", answers={"q1": "a"}),
            OperatorReply(action="approve"),
        ]
    )

    async def fake_review(*, questions=None, context=""):
        return next(replies)

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert len(passes) == 2
    assert passes[1]["answered_questions"] == [{"question": "Which cache?", "answer": "Redis"}]


async def test_approve_diverging_from_recommendation_redrafts(monkeypatch):
    """Approving a different option folds that answer into a second plan."""
    flow = _flow()
    passes = _fake_plans(
        monkeypatch,
        PlanData(
            plan_markdown="v1",
            questions=[
                QuestionOutput(
                    id="q1",
                    prompt="Which cache?",
                    options=[
                        QuestionOptionOutput(id="a", label="Redis", recommended=True),
                        QuestionOptionOutput(id="b", label="Memcache", recommended=False),
                    ],
                )
            ],
        ),
        PlanData(plan_markdown="v2", acceptance_criteria=_acceptance_criteria()),
    )
    _no_review_agent(monkeypatch)
    replies = iter(
        [
            OperatorReply(action="approve", answers={"q1": "b"}),
            OperatorReply(action="approve"),
        ]
    )

    async def fake_review(*, questions=None, context=""):
        return next(replies)

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert len(passes) == 2
    assert passes[1]["answered_questions"] == [{"question": "Which cache?", "answer": "Memcache"}]


async def test_approve_with_note_redrafts(monkeypatch):
    """An approve note is change guidance and triggers a second plan."""
    flow = _flow()
    passes = _fake_plans(
        monkeypatch,
        PlanData(
            plan_markdown="v1",
            questions=[
                QuestionOutput(
                    id="q1",
                    prompt="Which cache?",
                    options=[QuestionOptionOutput(id="a", label="Redis", recommended=True)],
                )
            ],
        ),
        PlanData(plan_markdown="v2", acceptance_criteria=_acceptance_criteria()),
    )
    _no_review_agent(monkeypatch)
    replies = iter(
        [
            OperatorReply(
                action="approve",
                answers={"q1": "a"},
                note="include the rollback command",
            ),
            OperatorReply(action="approve"),
        ]
    )

    async def fake_review(*, questions=None, context=""):
        return next(replies)

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert len(passes) == 2
    assert passes[1]["operator_note"] == "include the rollback command"


async def test_machine_mode_folds_the_critique_into_one_redraft(monkeypatch):
    """Machine mode, no questions: REQUEST_CHANGES routes the critique into one
    redraft (reviewer_notes) that implements without re-review, and nothing
    parks — the reviewer's single grade is all the loop may consume."""
    flow = _flow(plan_gate="machine")
    passes = _fake_plans(monkeypatch, PlanData(plan_markdown="v1"), PlanData(plan_markdown="v2"))
    _fake_grades(
        monkeypatch,
        ReviewOutput(decision=ReviewDecision.REQUEST_CHANGES, body="name the wire schema"),
    )

    async def fail_park(*, questions=None, context=""):
        raise AssertionError("a machine-mode plan must not park")

    flow.review = fail_park

    assert await flow._plan_phase() is True
    assert [p["reviewer_notes"] for p in passes] == ["", "name the wire schema"]


async def test_machine_mode_redraft_questions_park_without_the_folded_critique(monkeypatch):
    """A redraft's questions park without repeating the critique already folded
    into it; the answered redraft implements without a second review."""
    flow = _flow(plan_gate="machine")
    passes = _fake_plans(
        monkeypatch,
        PlanData(plan_markdown="v1"),
        PlanData(
            plan_markdown="v2",
            questions=[QuestionOutput(id="q1", prompt="Feature flag?", options=[])],
        ),
        PlanData(plan_markdown="v3"),
    )
    _fake_grades(
        monkeypatch,
        ReviewOutput(decision=ReviewDecision.REQUEST_CHANGES, body="name the rollout boundary"),
    )
    parks: list[list[QuestionOutput]] = []

    async def fake_review(*, questions=None, context=""):
        parks.append(list(questions or []))
        return OperatorReply(action="request_changes", answers={"q1": "behind a flag"})

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert len(parks) == 1
    assert [question.id for question in parks[0]] == ["q1"]
    assert [p["reviewer_notes"] for p in passes] == [
        "",
        "name the rollout boundary",
        "",
    ]


async def test_adaptive_high_confidence_approved_plan_implements_without_parking(monkeypatch):
    """Adaptive: the critic's approval plus the planner's own high confidence
    skip the operator entirely."""
    flow = _flow(plan_gate="adaptive")
    _fake_plans(
        monkeypatch,
        PlanData(
            plan_markdown="v1",
            acceptance_criteria=_acceptance_criteria(),
            confidence="high",
        ),
    )
    _fake_grades(monkeypatch, ReviewOutput(decision=ReviewDecision.APPROVE, body=""))

    async def fail_park(*, questions=None, context=""):
        raise AssertionError("a high-confidence approved plan must not park")

    flow.review = fail_park

    assert await flow._plan_phase() is True


async def test_adaptive_questions_park_before_confidence_counts(monkeypatch):
    """Adaptive: open questions always park — confidence never outranks them."""
    flow = _flow(plan_gate="adaptive")
    _fake_plans(
        monkeypatch,
        PlanData(
            plan_markdown="v1",
            confidence="high",
            questions=[QuestionOutput(id="q1", prompt="Feature flag?", options=[])],
        ),
        PlanData(
            plan_markdown="v2",
            acceptance_criteria=_acceptance_criteria(),
            confidence="high",
        ),
    )
    _fake_grades(monkeypatch, ReviewOutput(decision=ReviewDecision.APPROVE, body=""))
    parks: list[list[QuestionOutput]] = []
    replies = iter(
        [
            OperatorReply(action="request_changes", answers={"q1": "behind a flag"}),
        ]
    )

    async def fake_review(*, questions=None, context=""):
        parks.append(list(questions or []))
        return next(replies)

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert [question.id for question in parks[0]] == ["q1"]
    assert len(parks) == 1


async def test_adaptive_confident_plan_without_acceptance_criteria_parks(monkeypatch):
    """Adaptive: skipping the operator takes the same bar the human path holds —
    no acceptance criteria, no auto-proceed."""
    flow = _flow(plan_gate="adaptive")
    _fake_plans(
        monkeypatch,
        PlanData(plan_markdown="v1", confidence="high"),
        PlanData(
            plan_markdown="v2",
            acceptance_criteria=_acceptance_criteria(),
            confidence="high",
        ),
    )
    _fake_grades(monkeypatch, ReviewOutput(decision=ReviewDecision.APPROVE, body=""))
    parks = 0

    async def fake_review(*, questions=None, context=""):
        nonlocal parks
        parks += 1
        return OperatorReply(action="approve")

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert parks == 2


@pytest.mark.parametrize("confidence", ["medium", "low"])
async def test_adaptive_parks_unless_the_planner_is_confident(monkeypatch, confidence):
    """Adaptive: a critic-approved plan still parks when the planner hedges."""
    flow = _flow(plan_gate="adaptive")
    _fake_plans(
        monkeypatch,
        PlanData(
            plan_markdown="v1",
            acceptance_criteria=_acceptance_criteria(),
            confidence=confidence,
        ),
    )
    _fake_grades(monkeypatch, ReviewOutput(decision=ReviewDecision.APPROVE, body=""))
    parks: list[list[QuestionOutput]] = []

    async def fake_review(*, questions=None, context=""):
        parks.append(list(questions or []))
        return OperatorReply(action="approve")

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert parks == [[]]


async def test_adaptive_critic_concerns_park_even_at_high_confidence(monkeypatch):
    """Adaptive: a critique means the operator looks — the folded redraft parks
    no matter how confident it claims to be."""
    flow = _flow(plan_gate="adaptive")
    passes = _fake_plans(
        monkeypatch,
        PlanData(plan_markdown="v1", confidence="high"),
        PlanData(
            plan_markdown="v2",
            acceptance_criteria=_acceptance_criteria(),
            confidence="high",
        ),
    )
    _fake_grades(
        monkeypatch,
        ReviewOutput(decision=ReviewDecision.REQUEST_CHANGES, body="wrong layer"),
    )
    parks: list[list[QuestionOutput]] = []

    async def fake_review(*, questions=None, context=""):
        parks.append(list(questions or []))
        return OperatorReply(action="approve")

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert [p["reviewer_notes"] for p in passes] == ["", "wrong layer"]
    assert parks == [[]]


@pytest.mark.parametrize("plan_gate", ["machine", "machine_then_human", "adaptive"])
async def test_questions_park_before_machine_review(monkeypatch, plan_gate):
    """Open questions always park for the operator — the machine reviewer only
    ever sees a question-free plan."""
    flow = _flow(plan_gate=plan_gate)
    _fake_plans(
        monkeypatch,
        PlanData(
            plan_markdown="v1",
            questions=[QuestionOutput(id="q1", prompt="Feature flag?", options=[])],
        ),
        PlanData(plan_markdown="v2", acceptance_criteria=_acceptance_criteria()),
    )
    _fake_grades(monkeypatch, ReviewOutput(decision=ReviewDecision.APPROVE, body=""))
    replies = iter(
        [
            OperatorReply(action="request_changes", answers={"q1": "yes, behind a flag"}),
            OperatorReply(action="approve"),
        ]
    )
    parks: list[list[QuestionOutput]] = []

    async def fake_review(*, questions=None, context=""):
        parks.append(list(questions or []))
        return next(replies)

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert [question.id for question in parks[0]] == ["q1"]
    assert len(parks) == (1 if plan_gate == "machine" else 2)


async def test_machine_then_human_approval_parks_for_operator_approval(monkeypatch):
    """A machine-approved plan still parks for operator approval."""
    flow = _flow(plan_gate="machine_then_human")
    _fake_plans(
        monkeypatch,
        PlanData(plan_markdown="v1", acceptance_criteria=_acceptance_criteria()),
    )
    _fake_grades(monkeypatch, ReviewOutput(decision=ReviewDecision.APPROVE, body=""))
    parks: list[tuple[list, str]] = []

    async def fake_review(*, questions=None, context=""):
        parks.append((list(questions or []), context))
        return OperatorReply(action="approve")

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert parks == [([], "")]


async def test_machine_then_human_critiques_force_one_redraft_before_the_park(monkeypatch):
    """The machine critique is folded into one redraft that parks for the
    operator without a re-review."""
    flow = _flow(plan_gate="machine_then_human")
    passes = _fake_plans(
        monkeypatch,
        PlanData(plan_markdown="v1"),
        PlanData(plan_markdown="v2", acceptance_criteria=_acceptance_criteria()),
    )
    _fake_grades(
        monkeypatch,
        ReviewOutput(decision=ReviewDecision.REQUEST_CHANGES, body="name the wire schema"),
    )
    parks: list[list[QuestionOutput]] = []

    async def fake_review(*, questions=None, context=""):
        parks.append(list(questions or []))
        return OperatorReply(action="approve")

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert [passing["reviewer_notes"] for passing in passes] == ["", "name the wire schema"]
    assert parks == [[]]


async def test_operator_rounds_after_the_critique_never_rerun_the_reviewer(monkeypatch):
    """The reviewer's pass is spent: operator request_changes rounds redraft
    and re-park on the operator alone."""
    flow = _flow(plan_gate="machine_then_human")
    passes = _fake_plans(
        monkeypatch,
        PlanData(plan_markdown="v1"),
        PlanData(plan_markdown="v2", acceptance_criteria=_acceptance_criteria()),
        PlanData(plan_markdown="v3", acceptance_criteria=_acceptance_criteria()),
    )
    _fake_grades(
        monkeypatch,
        ReviewOutput(decision=ReviewDecision.REQUEST_CHANGES, body="wrong layer"),
    )
    replies = iter(
        [
            OperatorReply(action="request_changes", note="steer left"),
            OperatorReply(action="approve"),
        ]
    )
    parks = 0

    async def fake_review(*, questions=None, context=""):
        nonlocal parks
        parks += 1
        return next(replies)

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert parks == 2
    assert [passing["reviewer_notes"] for passing in passes] == ["", "wrong layer", ""]
    assert [passing["operator_note"] for passing in passes] == ["", "", "steer left"]


def _split_plan() -> PlanData:
    return PlanData(
        plan_markdown="Split into the API and the web client.",
        tickets=[
            TicketOutput(repo="acme/api", title="Add the endpoint", description="d", blocked_by=[]),
            TicketOutput(
                repo="acme/web", title="Call the endpoint", description="d", blocked_by=["acme/api"]
            ),
        ],
    )


async def test_a_split_parks_for_a_person_under_the_machine_gate(monkeypatch):
    flow = _flow(plan_gate="machine")
    flow.subject = SimpleNamespace(source="linear")
    _fake_plans(monkeypatch, _split_plan())
    _no_review_agent(monkeypatch)
    asked = []

    async def fake_review(*, questions=None, context=""):
        asked.append(questions)
        return OperatorReply(action="approve")

    flow.review = fake_review

    assert await flow._plan_phase() is True
    assert asked == [[]]


async def test_a_split_outside_linear_fails_the_run_before_any_review(monkeypatch):
    flow = _flow()
    flow.subject = SimpleNamespace(source="github")
    _fake_plans(monkeypatch, _split_plan())

    async def fail_park(*, questions=None, context=""):
        raise AssertionError("a split outside Linear must not park")

    flow.review = fail_park

    with pytest.raises(FatalError, match="only a Linear ticket can split"):
        await flow._plan_phase()


async def test_an_approved_split_reports_its_new_tickets_instead_of_implementing():
    flow = Build()
    flow.journal = BuildJournal()
    flow.journal.add(_split_plan())
    reports = _record_reports(flow)

    async def load_policy_and_profile():
        return {"policy": RepoPolicy().model_dump(mode="json"), "profile": {}}

    async def load_settings():
        return Build.Settings()

    async def load_blockers():
        return []

    async def plan_phase():
        return True

    async def split():
        return {"acme/api": "ENG-2", "acme/web": "ENG-3"}

    async def implement_phase():
        raise AssertionError("a split opens no pull request")

    flow._load_policy_and_profile = load_policy_and_profile
    flow._load_settings = load_settings
    flow._load_blockers = load_blockers
    flow._plan_phase = plan_phase
    flow._split = split
    flow._implement_phase = implement_phase

    await flow.run_multistep()

    assert reports == [
        {"step": "Plan", "new_tickets": ["ENG-2 Add the endpoint", "ENG-3 Call the endpoint"]}
    ]


async def test_a_build_returns_the_pull_request_that_it_delivered(monkeypatch):
    flow = Build()
    flow.subject = SimpleNamespace(repo="org/repo")
    flow.journal = BuildJournal()
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))

    async def load_policy_and_profile():
        return {"policy": RepoPolicy().model_dump(mode="json"), "profile": {}}

    async def load_settings():
        return Build.Settings()

    async def load_blockers():
        return []

    async def plan_phase():
        return True

    async def implement_phase():
        return

    flow._load_policy_and_profile = load_policy_and_profile
    flow._load_settings = load_settings
    flow._load_blockers = load_blockers
    flow._plan_phase = plan_phase
    flow._implement_phase = implement_phase

    assert await flow.run_multistep() == {
        "repo": "org/repo",
        "pr_number": 42,
        "url": "https://github.com/org/repo/pull/42",
    }


async def test_a_split_creates_the_tickets_and_links_then_releases_the_spike(druks_db, monkeypatch):
    keys = {"acme/api": "ENG-2", "acme/web": "ENG-3"}
    calls = []

    class _FakeTracker(Tracker):
        async def get_ticket(self, key):
            return {"team": "team-1", "ticket_id": "issue-1"}

        async def create_ticket(self, key, **kwargs):
            calls.append(("create", key, kwargs))
            return keys[key.rsplit(":", 1)[-1]]

        async def add_blockers(self, key, blockers):
            calls.append(("link", key, blockers))

        async def release(self, key):
            calls.append(("release", key))

        async def get_status_name(self, key):
            return

        async def set_status(self, key, status):
            return

        async def aclose(self):
            return

    async def get_tracker(cls, source=None):
        return _FakeTracker(status_names={})

    monkeypatch.setattr(SoftwareFactory, "get_tracker", classmethod(get_tracker))
    flow = Build()
    flow.journal = BuildJournal()
    flow.journal.add(_split_plan())
    spike = await make_test_work_item(repo="acme/api", title="t", ticket_key="ENG-1")
    flow.subject = spike

    assert await Build._split.__wrapped__(flow) == keys
    assert calls == [
        (
            "create",
            f"{spike.source}:ENG-1:acme/api",
            {
                "team": "team-1",
                "parent": "issue-1",
                "label": "api",
                "title": "Add the endpoint",
                "description": "d",
            },
        ),
        (
            "create",
            f"{spike.source}:ENG-1:acme/web",
            {
                "team": "team-1",
                "parent": "issue-1",
                "label": "web",
                "title": "Call the endpoint",
                "description": "d",
            },
        ),
        ("link", "ENG-2", []),
        ("link", "ENG-3", ["ENG-2"]),
        ("release", "ENG-1"),
    ]


@pytest.mark.parametrize("plan_gate", ["human", "machine", "machine_then_human", "adaptive"])
async def test_blocked_plan_fails_the_run_before_any_review(monkeypatch, plan_gate):
    """A planner that cannot read the ticket or the repo fails the run with its
    own reason. Neither the machine reviewer nor the operator sees the plan."""
    flow = _flow(plan_gate=plan_gate)
    _fake_plans(monkeypatch, _blocked_plan("Blocked: the tracker tools cannot read ACME-1."))
    _no_review_agent(monkeypatch)

    async def fail_park(*, questions=None, context=""):
        raise AssertionError("a blocked plan must not park")

    flow.review = fail_park

    with pytest.raises(FatalError) as failure:
        await flow._plan_phase()
    assert str(failure.value) == "Blocked: the tracker tools cannot read ACME-1."


async def test_blocked_redraft_fails_the_run_instead_of_implementing(monkeypatch):
    """The machine gate sends a redraft to implementation without a second
    review, so a blocked redraft fails the run on its own pass."""
    flow = _flow(plan_gate="machine")
    passes = _fake_plans(
        monkeypatch,
        PlanData(plan_markdown="v1"),
        _blocked_plan("Blocked: the repo checkout is empty."),
    )
    _fake_grades(
        monkeypatch,
        ReviewOutput(decision=ReviewDecision.REQUEST_CHANGES, body="name the wire schema"),
    )

    with pytest.raises(FatalError, match="the repo checkout is empty"):
        await flow._plan_phase()
    assert [passing["reviewer_notes"] for passing in passes] == ["", "name the wire schema"]


async def test_review_work_ask_renders_a_notification_body(druks_db, monkeypatch):
    workflow = _flow()
    workflow.subject = SimpleNamespace(repo="org/repo")
    workflow.journal = BuildJournal()
    workflow.journal.add(CiReport(head_sha="0f3a2c1d", conclusion="green"))
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))
    input_requests: list[dict] = []

    async def fake_wait(*, input_request):
        input_requests.append(input_request)
        return ReviewWork(action="approve")

    async def fake_approved_work():
        return True

    monkeypatch.setattr(ReviewWork, "wait", fake_wait)
    monkeypatch.setattr(workflow, "_approved_work", fake_approved_work)

    await workflow._work_gate()

    run = Run(input_request=input_requests[0])
    assert (await get_rendered_ask(druks_db, run))["body"]
    assert input_requests[0]["url"] == "https://github.com/org/repo/pull/42"
    assert input_requests[0]["label"] == "Review implementation on GitHub: PR #42"


@pytest.mark.parametrize(
    ("conclusion", "note"),
    [
        ("red", "CI on 0f3a2c1 is red"),
        ("unfinished", "CI on 0f3a2c1 did not finish within 60 minutes"),
    ],
)
async def test_a_round_without_green_ci_parks_saying_so(monkeypatch, conclusion, note):
    workflow = _flow()
    workflow.subject = SimpleNamespace(repo="org/repo")
    workflow.journal = BuildJournal()
    workflow.journal.add(CiReport(head_sha="0f3a2c1d", conclusion=conclusion))
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))
    input_requests: list[dict] = []

    async def fake_wait(*, input_request):
        input_requests.append(input_request)
        return ReviewWork(action="merged")

    monkeypatch.setattr(ReviewWork, "wait", fake_wait)

    await workflow._work_gate()

    assert input_requests[0]["label"] == f"Review implementation on GitHub: PR #42. {note}"


@pytest.mark.parametrize(
    ("gate", "conclusion", "calls"),
    [
        # A person's approval stands over red CI.
        ("human", "red", ["clear_draft", "merge"]),
        # With no gate, the review of a head with green CI requested no changes.
        ("none", "green", ["clear_draft", "merge"]),
    ],
)
async def test_an_approved_or_ready_pr_leaves_draft_before_a_merge(
    monkeypatch, gate, conclusion, calls
):
    flow = Build()
    flow._policy = RepoPolicy(on_approval="merge", gates={"implementation_approval": gate})
    flow.input = Build._run_input_model()
    flow.subject = SimpleNamespace(repo="org/repo")
    flow.journal = BuildJournal()
    flow.journal.add(CiReport(head_sha="0f3a2c1d", conclusion=conclusion))
    flow.journal.add(ReviewReport(decision="approve", summary="", findings=[], context_repos=[]))
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))
    recorded: list[str] = []

    async def fake_wait(*, input_request):
        return ReviewWork(action="approve")

    async def clear_draft():
        recorded.append("clear_draft")

    async def merge():
        recorded.append("merge")
        return True

    monkeypatch.setattr(ReviewWork, "wait", fake_wait)
    monkeypatch.setattr(flow, "_clear_draft", clear_draft)
    monkeypatch.setattr(flow, "declare_merge_intent", merge)

    assert await flow._work_gate() is True
    assert recorded == calls


@pytest.mark.parametrize("on_approval", ["none", "merge"])
async def test_a_pr_that_is_not_ready_parks_even_with_no_approval_gate(monkeypatch, on_approval):
    """A build that used all its revisions reaches the gate with red CI. Its PR stays a
    draft until a person answers."""
    flow = Build()
    flow._policy = RepoPolicy(on_approval=on_approval, gates={"implementation_approval": "none"})
    flow.input = Build._run_input_model()
    flow.subject = SimpleNamespace(repo="org/repo")
    flow.journal = BuildJournal()
    flow.journal.add(CiReport(head_sha="0f3a2c1d", conclusion="red"))
    flow.journal.add(ReviewReport(decision="approve", summary="", findings=[], context_repos=[]))
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))
    monkeypatch.setattr(flow, "_clear_draft", AsyncMock())
    monkeypatch.setattr(flow, "declare_merge_intent", AsyncMock(return_value=True))
    wait = AsyncMock(return_value=ReviewWork(action="merged"))
    monkeypatch.setattr(ReviewWork, "wait", wait)

    assert await flow._work_gate() is True

    wait.assert_awaited_once()
    flow._clear_draft.assert_not_awaited()
    flow.declare_merge_intent.assert_not_awaited()


async def test_needs_clarification_delivery_stops_the_run(monkeypatch):
    """The implementer bailing (needs_clarification) fails the run with its own
    reason — the stop is a workflow decision now, not a contract side effect."""
    flow = Build()

    async def bailed():
        return SimpleNamespace(
            status="needs_clarification",
            summary="AC-3 requires a pure function that performs I/O",
        )

    monkeypatch.setattr(SoftwareFactory, "implement", bailed)
    with pytest.raises(FatalError, match="pure function"):
        await flow.implement()


async def test_approval_ends_the_build_without_merging_by_default(monkeypatch):
    """A repository that has not opted in keeps its merge: approval marks the PR
    ready and the build ends."""
    flow = Build()
    flow._policy = RepoPolicy()
    cleared = []

    async def merged():
        raise AssertionError("merge without opt-in")

    async def fake_clear_draft():
        cleared.append(True)

    monkeypatch.setattr(flow, "declare_merge_intent", merged)
    monkeypatch.setattr(flow, "_clear_draft", fake_clear_draft)

    assert await flow._approved_work() is True
    assert cleared == [True]


def _refused_build(monkeypatch, *, merges, merge_states, head_moved=True, conclusion="green"):
    """An approved build whose merges GitHub answers with the next of ``merges``. Each read
    of the PR's merge state gives the next of ``merge_states``."""
    flow = Build()
    flow._policy = RepoPolicy(on_approval="merge")
    flow.input = Build._run_input_model()
    flow.subject = SimpleNamespace(repo="clawhaven/example")
    flow.journal = BuildJournal()
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))
    monkeypatch.setattr(flow, "declare_merge_intent", AsyncMock(side_effect=list(merges)))
    monkeypatch.setattr(flow, "_read_merge_state", AsyncMock(side_effect=list(merge_states)))
    monkeypatch.setattr(flow, "_update_branch", AsyncMock(return_value=head_moved))
    monkeypatch.setattr(
        flow,
        "_wait_for_ci",
        AsyncMock(return_value=CiReport(head_sha="9c1d", conclusion=conclusion)),
    )
    monkeypatch.setattr(flow, "_work_gate", AsyncMock(return_value=True))
    return flow


async def test_a_refused_merge_parks_naming_github_s_merge_state(monkeypatch):
    """A PR that is not behind gets no update. The park says why the merge failed."""
    flow = _refused_build(monkeypatch, merges=[False], merge_states=["blocked"])

    assert await flow._approved_work() is True

    flow._update_branch.assert_not_awaited()
    flow._work_gate.assert_awaited_once_with(refused_merge_state="blocked")


@pytest.mark.parametrize(
    ("merges", "head_moved", "conclusion", "is_done", "reparked_as"),
    [
        ([False, True], True, "green", True, None),
        ([False, False], True, "green", True, "blocked"),
        # The update moved the base's change in, and CI is red on it.
        ([False, False], True, "red", False, None),
        # GitHub refused the update. The head never moved.
        ([False], False, "green", True, "behind"),
    ],
)
async def test_a_pr_behind_its_base_is_updated_and_merged_again(
    monkeypatch, merges, head_moved, conclusion, is_done, reparked_as
):
    """A base that requires an up-to-date branch refuses a PR behind it. With auto-merge
    off, Druks updates the branch, waits for CI on the new head and asks once more."""
    flow = _refused_build(
        monkeypatch,
        merges=merges,
        merge_states=["behind", "blocked"],
        head_moved=head_moved,
        conclusion=conclusion,
    )

    assert await flow._approved_work() is is_done

    flow._update_branch.assert_awaited_once_with()
    assert flow._wait_for_ci.await_count == (1 if head_moved else 0)
    if reparked_as:
        flow._work_gate.assert_awaited_once_with(refused_merge_state=reparked_as)
    else:
        flow._work_gate.assert_not_awaited()


@pytest.mark.parametrize(
    ("accepted", "heads", "moved"),
    [
        (True, ["old", "new"], True),
        (True, ["old", "old"], False),
        # GitHub refused the update, so nothing waits for the head to move.
        (False, ["old"], False),
    ],
)
async def test_a_branch_update_waits_until_github_moves_the_head(
    monkeypatch, accepted, heads, moved
):
    """GitHub answers the update before it moves the head. CI read on the old head would
    be the CI that finished there."""
    flow = Build()
    monkeypatch.setattr(flow, "_read_head_sha", AsyncMock(side_effect=heads))
    monkeypatch.setattr(flow, "_request_branch_update", AsyncMock(return_value=accepted))
    flow.sleep = AsyncMock(return_value=True)

    assert await flow._update_branch() is moved

    if accepted:
        flow.sleep.assert_awaited_once_with(
            BRANCH_UPDATE_TTL_SECONDS,
            label="Waiting for GitHub to update the branch",
            until="pr.synchronized",
        )
    else:
        flow.sleep.assert_not_awaited()


@pytest.mark.parametrize(
    ("merge_state", "reason"),
    [("behind", "it is behind its base branch"), ("draft", "it is still a draft")],
)
async def test_a_refused_merge_parks_even_with_no_approval_gate(monkeypatch, merge_state, reason):
    """With no gate, a refused merge that went straight back to the merge would call
    GitHub again and again. A person must act on GitHub first."""
    flow = Build()
    flow._policy = RepoPolicy(on_approval="merge", gates={"implementation_approval": "none"})
    flow.subject = SimpleNamespace(repo="org/repo")
    flow.journal = BuildJournal()
    flow.journal.add(CiReport(head_sha="0f3a2c1d", conclusion="green"))
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))
    wait = AsyncMock(return_value=ReviewWork(action="merged"))
    monkeypatch.setattr(ReviewWork, "wait", wait)

    assert await flow._work_gate(refused_merge_state=merge_state) is True

    assert wait.await_args.kwargs["input_request"]["label"] == (
        f"GitHub refused the merge of PR #42: {reason}. Fix that on "
        "GitHub, then approve the pull request or merge it by hand"
    )


def _approved_build_on_a_blocker(
    monkeypatch,
    *,
    sits_on_blocker=(False,),
    answers=(),
    conclusion="green",
    merged=True,
) -> Build:
    """An approved build that started on a blocker's branch. Each read of where its branch
    sits gives the next of ``sits_on_blocker``. Each wait for the blocker gives the next of
    ``answers``: facts, or a timeout. CI on the PR's head concludes ``conclusion``. GitHub
    accepts the merge when ``merged`` is true."""
    flow = Build()
    flow._policy = RepoPolicy(on_approval="merge")
    flow.input = Build._run_input_model(base_ticket="ACME-1")
    flow.subject = SimpleNamespace(repo="org/repo")
    flow.journal = BuildJournal()
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))
    monkeypatch.setattr(flow, "_now", AsyncMock(return_value=0.0))
    monkeypatch.setattr(flow, "_sits_on_a_blocker", AsyncMock(side_effect=list(sits_on_blocker)))
    monkeypatch.setattr(flow, "wait", AsyncMock(side_effect=list(answers)))
    monkeypatch.setattr(
        flow,
        "_wait_for_ci",
        AsyncMock(return_value=CiReport(head_sha="9c1d", conclusion=conclusion)),
    )
    monkeypatch.setattr(flow, "declare_merge_intent", AsyncMock(return_value=merged))
    monkeypatch.setattr(flow, "_read_merge_state", AsyncMock(return_value="blocked"))
    monkeypatch.setattr(flow, "_triage", AsyncMock(return_value=False))
    monkeypatch.setattr(flow, "_work_gate", AsyncMock(return_value=True))
    return flow


_WAIT = call(
    "pr.changed", label="Waiting for its blocker to merge", ttl_seconds=BLOCKER_POLL_SECONDS
)


async def test_approval_waits_to_merge_while_the_branch_sits_on_its_blocker(monkeypatch):
    """A merge before the blocker's puts the ticket's change on the blocker's branch. Druks
    moves the branch onto the default branch when the blocker merges. A wake and a poll both
    read where the branch sits again."""
    flow = _approved_build_on_a_blocker(
        monkeypatch,
        sits_on_blocker=[True, True, False],
        answers=[{"action": "moved"}, WaitTimeout("pr.changed")],
    )

    assert await flow._approved_work() is True

    assert flow.wait.await_args_list == [_WAIT, _WAIT]
    flow.declare_merge_intent.assert_awaited_once_with()


async def test_a_build_that_waits_too_long_for_its_blocker_fails(monkeypatch):
    flow = _approved_build_on_a_blocker(monkeypatch, sits_on_blocker=[True])
    flow._now.side_effect = [0.0, BLOCKER_TTL_SECONDS + 1.0]

    with pytest.raises(FatalError, match="ACME-1 did not merge in time"):
        await flow._approved_work()

    flow.declare_merge_intent.assert_not_awaited()


async def test_a_change_request_while_the_build_waits_goes_to_triage(monkeypatch):
    """The wait is not the review gate. A review that asks for changes reaches the build
    through the wait, and the PR does not merge."""
    review = {"action": "request_changes", "reviewer": "paulo", "body": "Rename it."}
    flow = _approved_build_on_a_blocker(monkeypatch, sits_on_blocker=[True], answers=[review])

    assert await flow._approved_work() is False

    flow._triage.assert_awaited_once_with()
    flow.declare_merge_intent.assert_not_awaited()
    assert [(entry["reviewer"], entry["body"]) for entry in flow.journal.human_feedback] == [
        ("paulo", "Rename it.")
    ]


async def test_the_ci_wait_starts_again_on_a_head_that_moved(monkeypatch):
    """Druks moves the branch of a build on a blocker when the blocker changes. The verdict
    is the one on the head that the PR has after the wait."""
    flow = Build()
    heads = iter(["old"])
    monkeypatch.setattr(flow, "_now", AsyncMock(return_value=0.0))
    monkeypatch.setattr(flow, "_read_head_sha", AsyncMock(side_effect=lambda: next(heads, "new")))
    monkeypatch.setattr(
        flow,
        "_read_ci",
        AsyncMock(side_effect=lambda head_sha, _: CiReport(head_sha=head_sha, conclusion="green")),
    )

    await flow._wait_for_ci()

    assert [ci_report.head_sha for ci_report in flow.journal.filter(CiReport)] == ["new"]


async def test_the_ci_wait_says_when_a_repo_with_no_checks_goes_on(monkeypatch):
    """A repo with no CI waits for checks to register. The run says why it waits."""
    flow = Build()
    monkeypatch.setattr(flow, "_now", AsyncMock(return_value=0.0))
    monkeypatch.setattr(flow, "_read_head_sha", AsyncMock(return_value="abc"))
    monkeypatch.setattr(
        flow,
        "_read_ci",
        AsyncMock(side_effect=[None, CiReport(head_sha="abc", conclusion="green")]),
    )
    flow.sleep = AsyncMock(return_value=False)

    await flow._wait_for_ci()

    [wait] = flow.sleep.await_args_list
    assert wait.kwargs == {
        "label": "Waiting for CI. With no checks, it goes on after 3 minutes.",
        "until": "check.completed",
    }


async def test_an_old_push_gives_checks_no_more_time_to_register(monkeypatch):
    flow = Build()
    flow.subject = SimpleNamespace(repo="org/repo")
    suite = {"created_at": datetime(2026, 12, 1, tzinfo=UTC), "latest_check_runs_count": 0}
    github = SimpleNamespace(
        list_check_suites=AsyncMock(return_value=[suite]),
        list_commit_statuses=AsyncMock(return_value=[]),
    )
    monkeypatch.setattr(
        "druks.contrib.software_factory.workflows.Github.get_client",
        AsyncMock(return_value=github),
    )

    ci_report = await Build._read_ci.__wrapped__(flow, "abc", time.time())

    assert ci_report.conclusion == "green"


@pytest.mark.parametrize(
    ("conclusion", "merged", "is_done", "review_asks"),
    [
        # Red checks that GitHub refuses go back to the implementer.
        ("red", False, False, 0),
        # The base requires only some checks. GitHub decides.
        ("red", True, True, 0),
        ("green", False, True, 1),
    ],
)
async def test_github_decides_the_merge_of_a_moved_pr(
    monkeypatch, conclusion, merged, is_done, review_asks
):
    flow = _approved_build_on_a_blocker(monkeypatch, conclusion=conclusion, merged=merged)

    assert await flow._approved_work() is is_done

    assert flow._work_gate.await_count == review_asks


def _branching_build(monkeypatch, *, pull_request: dict) -> tuple[Build, list[dict | None]]:
    """A build that starts on its blocker's PR 7, which GitHub gives as ``pull_request``.
    It returns the bases that its branch was created on."""
    flow = Build()
    flow._base = {"repo": "org/repo", "pr_number": 7, "title": "t", "branch": "agent/ACME-1"}
    bases: list[dict | None] = []

    async def create_branch(*, base=None):
        bases.append(base)

    flow.subject = SimpleNamespace(repo="org/repo", create_branch=create_branch)
    github = SimpleNamespace(get_pull_request=AsyncMock(return_value=pull_request))
    monkeypatch.setattr(
        "druks.contrib.software_factory.workflows.Github.get_client",
        AsyncMock(return_value=github),
    )
    return flow, bases


@pytest.mark.parametrize(
    ("pull_request", "starts_on_blocker"),
    [
        ({"state": "open", "merged": False}, True),
        # The default branch holds the blocker's change after its merge.
        ({"state": "closed", "merged": True}, False),
    ],
)
async def test_a_branch_starts_on_its_blockers_branch_while_the_blockers_pr_is_open(
    monkeypatch, pull_request, starts_on_blocker
):
    flow, bases = _branching_build(monkeypatch, pull_request=pull_request)

    await Build._create_branch.__wrapped__(flow)

    assert bases == [flow._base if starts_on_blocker else None]


async def test_a_blockers_pr_that_closed_without_a_merge_fails_the_build(monkeypatch):
    """The blocker's change is on no branch then, and the default branch does not hold it."""
    flow, bases = _branching_build(monkeypatch, pull_request={"state": "closed", "merged": False})

    with pytest.raises(FatalError, match=r"agent/ACME-1 \(#7\) closed without a merge"):
        await Build._create_branch.__wrapped__(flow)

    assert bases == []


def _reviewing_flow(monkeypatch, facts: dict) -> tuple[Build, list[dict]]:
    flow = Build()
    flow.subject = SimpleNamespace(repo="acme/widget")
    flow.account = SimpleNamespace(id="acct-1")
    flow.journal = BuildJournal()
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))
    dispatched: list[dict] = []

    async def dispatch(cls, **kwargs):
        dispatched.append(kwargs)

    async def wait(topic, *, label):
        assert topic == "review.completed"
        return facts

    monkeypatch.setattr(PullRequestReview, "dispatch", classmethod(dispatch))
    monkeypatch.setattr(flow, "wait", wait)
    return flow, dispatched


async def test_a_build_hands_its_pull_request_to_the_review(monkeypatch):
    flow, dispatched = _reviewing_flow(
        monkeypatch,
        {
            "decision": "request_changes",
            "summary": "Rename the flag.",
            "findings": [],
            "context_repos": [],
        },
    )

    review = await flow._review_work()

    assert dispatched == [{"repo": "acme/widget", "pr_number": 42, "account": flow.account}]
    assert review == ReviewReport(
        decision="request_changes", summary="Rename the flag.", findings=[], context_repos=[]
    )
    assert flow.journal.reviews == [review]


def _implementing_build(
    monkeypatch, *, max_revisions, heads, conclusions, decisions
) -> tuple[Build, list[str]]:
    """A build whose implementer delivers ``heads``, whose CI concludes ``conclusions``,
    and whose review decides ``decisions``, each in turn. It returns the calls made."""
    flow = Build()
    flow._settings = Build.Settings(max_implementation_revisions=max_revisions)
    flow.journal = SimpleNamespace(
        implementation_revision=0, last_implementation=None, revision_request=None
    )
    _record_reports(flow)
    heads, conclusions, decisions = iter(heads), iter(conclusions), iter(decisions)
    calls: list[str] = []

    async def create_branch():
        return

    async def implement():
        delivery = SimpleNamespace(head_sha=next(heads))
        flow.journal.implementation_revision += 1
        flow.journal.last_implementation = delivery
        calls.append("implement")
        return delivery

    async def wait_for_ci():
        conclusion = next(conclusions)
        calls.append(f"ci:{conclusion}")
        return CiReport(head_sha=flow.journal.last_implementation.head_sha, conclusion=conclusion)

    async def review_work():
        calls.append("review")
        return ReviewReport(decision=next(decisions), summary="", findings=[], context_repos=[])

    async def work_gate():
        calls.append("work_gate")
        return True

    monkeypatch.setattr(flow, "_create_branch", create_branch)
    monkeypatch.setattr(flow, "implement", implement)
    monkeypatch.setattr(flow, "_wait_for_ci", wait_for_ci)
    monkeypatch.setattr(flow, "_review_work", review_work)
    monkeypatch.setattr(flow, "_work_gate", work_gate)
    return flow, calls


@pytest.mark.parametrize(
    ("max_revisions", "expected"),
    [
        (5, ["implement", "ci:green", "review", "implement", "ci:green", "review", "work_gate"]),
        (1, ["implement", "ci:green", "review", "work_gate"]),
    ],
)
async def test_requested_changes_go_back_to_implement_until_the_cap(
    monkeypatch, max_revisions, expected
):
    flow, calls = _implementing_build(
        monkeypatch,
        max_revisions=max_revisions,
        heads=["a", "b"],
        conclusions=["green", "green"],
        decisions=["request_changes", "approve"],
    )

    await flow._implement_phase()

    assert calls == expected


@pytest.mark.parametrize(
    ("max_revisions", "expected"),
    [
        (5, ["implement", "ci:red", "implement", "ci:green", "review", "work_gate"]),
        (1, ["implement", "ci:red", "review", "work_gate"]),
    ],
)
async def test_red_ci_goes_back_to_implement_before_the_review_until_the_cap(
    monkeypatch, max_revisions, expected
):
    flow, calls = _implementing_build(
        monkeypatch,
        max_revisions=max_revisions,
        heads=["a", "b"],
        conclusions=["red", "green"],
        decisions=["approve"],
    )

    await flow._implement_phase()

    assert calls == expected


@pytest.mark.parametrize("conclusion", ["green", "red"])
async def test_a_round_that_pushes_nothing_reads_ci_again_then_goes_to_the_review(
    monkeypatch, conclusion
):
    # The implementer can rerun a check that its diff did not break, so the head can turn
    # green. A head that stays red does not go back to the implementer a second time.
    flow, calls = _implementing_build(
        monkeypatch,
        max_revisions=5,
        heads=["a", "a"],
        conclusions=["red", conclusion],
        decisions=["approve"],
    )

    await flow._implement_phase()

    assert calls == [
        "implement",
        "ci:red",
        "implement",
        f"ci:{conclusion}",
        "review",
        "work_gate",
    ]


@pytest.mark.parametrize(
    ("conclusion", "decision", "leaves_draft"),
    [
        ("green", "approve", True),
        ("green", "comment", True),
        ("red", "approve", False),
        ("green", "request_changes", False),
    ],
)
async def test_the_work_park_takes_the_pr_out_of_draft_only_when_ready(
    monkeypatch, conclusion, decision, leaves_draft
):
    flow = Build()
    flow.journal.add(CiReport(head_sha="0f3a2c1d", conclusion=conclusion))
    flow.journal.add(ReviewReport(decision=decision, summary="", findings=[], context_repos=[]))
    drafts: list[bool] = []

    async def set_pr_draft(*, draft):
        drafts.append(draft)

    async def request_assignee_review():
        pass

    monkeypatch.setattr(flow, "set_pr_draft", set_pr_draft)
    monkeypatch.setattr(flow, "request_assignee_review", request_assignee_review)

    await ReviewWork.on_wait(flow)

    assert drafts == ([False] if leaves_draft else [])


@pytest.mark.parametrize(
    ("entries", "review_asks"),
    [
        # No person approved: a first park, or no approval gate.
        ([], 1),
        # The park after a refused merge of the head that the person approved.
        ([ReviewWork(action="approve")], 0),
        # Druks updated the branch, and CI ran on the new head.
        ([ReviewWork(action="approve"), CiReport(head_sha="9c1d", conclusion="green")], 1),
        ([ReviewWork(action="request_changes")], 1),
    ],
)
async def test_a_park_asks_no_review_of_a_person_who_approved_its_head(
    monkeypatch, entries, review_asks
):
    flow = Build()
    for entry in entries:
        flow.journal.add(entry)
    monkeypatch.setattr(flow, "request_assignee_review", AsyncMock())

    await ReviewWork.on_wait(flow)

    assert flow.request_assignee_review.await_count == review_asks


async def test_the_plan_phase_reports_its_start_its_wait_and_the_requested_changes(monkeypatch):
    flow = _flow()
    reports = _record_reports(flow)
    _fake_plans(
        monkeypatch,
        PlanData(
            plan_markdown="v1",
            questions=[
                QuestionOutput(
                    id="q1",
                    prompt="Which cache?",
                    options=[QuestionOptionOutput(id="a", label="Redis", recommended=False)],
                )
            ],
        ),
        PlanData(plan_markdown="v2", acceptance_criteria=_acceptance_criteria()),
    )
    replies = iter(
        [
            OperatorReply(
                action="request_changes", answers={"q1": "a"}, note="Add a rollback section."
            ),
            OperatorReply(action="approve"),
        ]
    )

    async def fake_review(*, questions=None, context=""):
        return next(replies)

    flow.review = fake_review

    await flow._plan_phase()

    requested_changes = ["Which cache? Redis", "Add a rollback section."]
    assert reports == [
        {"step": "Plan", "status": "writing the plan", "message": "", "requested_changes": []},
        {"step": "Plan", "requested_changes": []},
        {
            "step": "Plan",
            "status": "revising the plan",
            "message": "No action needed right now. Druks returns with the revised plan.",
            "requested_changes": requested_changes,
        },
        {"step": "Plan", "requested_changes": requested_changes},
    ]


async def test_the_implement_phase_reports_each_step_and_the_requested_changes(monkeypatch):
    flow, _ = _implementing_build(
        monkeypatch,
        max_revisions=5,
        heads=["a", "b"],
        conclusions=["green", "green"],
        decisions=["approve", "approve"],
    )
    reports = _record_reports(flow)
    approvals = iter([False, True])

    async def work_gate():
        flow.journal.revision_request = "Rename the flag."
        return next(approvals)

    monkeypatch.setattr(flow, "_work_gate", work_gate)

    await flow._implement_phase()

    after_the_push = [
        {"step": "Draft pull request", "status": "waiting for CI"},
        {"step": "Review", "status": "reviewing the pull request"},
        {"step": "Review"},
    ]
    assert reports == [
        {
            "step": "Implement",
            "status": "implementing the plan",
            "requested_changes": [],
        },
        *after_the_push,
        {
            "step": "Implement",
            "status": "changing the pull request",
            "requested_changes": ["Rename the flag."],
        },
        *after_the_push,
    ]


def _reporting_build(*, ticket_url) -> tuple[Build, list[ui.Block]]:
    """A build of one ticket that keeps the blocks of each status it reports."""
    flow = Build()
    flow.subject = SimpleNamespace(
        ticket_key="ENG-1", title="Add the endpoint", repo="acme/api", ticket_url=ticket_url
    )
    reported: list[ui.Block] = []

    async def report(blocks):
        reported.extend(blocks)

    flow.report = report
    return flow, reported


async def test_a_build_status_shows_the_ticket_the_steps_the_changes_and_the_links(monkeypatch):
    flow, reported = _reporting_build(ticket_url="https://linear.app/acme/issue/ENG-1")
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))

    await flow._report_step(
        "Draft pull request",
        status="waiting for CI",
        requested_changes=["Rename the flag."],
    )

    done = ui.StatusValue("done", tone="success")
    assert reported == [
        ui.Card(
            title="ENG-1",
            description="Add the endpoint",
            link=ui.Link(url="https://linear.app/acme/issue/ENG-1"),
            blocks=[
                ui.Progress(
                    "Build",
                    steps=[
                        ui.ProgressStep(label="Plan", status=done),
                        ui.ProgressStep(label="Implement", status=done),
                        ui.ProgressStep(
                            label="Draft pull request",
                            status=ui.StatusValue("waiting for CI", tone="active"),
                        ),
                        ui.ProgressStep(label="Review", status=ui.StatusValue("to do")),
                    ],
                ),
                ui.List(["Rename the flag."], title="Requested changes"),
            ],
            controls=[ui.Link("Pull request #42", url="https://github.com/acme/api/pull/42")],
        ),
    ]


async def test_the_status_of_a_split_shows_only_the_plan_step_and_the_new_tickets():
    flow, reported = _reporting_build(ticket_url=None)

    await flow._report_step("Plan", new_tickets=["ENG-2 Add the route"])

    plan = ui.ProgressStep(label="Plan", status=ui.StatusValue("in progress", tone="active"))
    assert reported == [
        ui.Card(
            title="ENG-1",
            description="Add the endpoint",
            blocks=[
                ui.Progress("Build", steps=[plan]),
                ui.List(["ENG-2 Add the route"], title="New tickets"),
            ],
        ),
    ]


async def test_slack_shows_the_whole_build_report_in_one_container(monkeypatch):
    set_endpoint("https://druks.example")
    ticket = "https://linear.app/acme/issue/ENG-1"
    page = "https://druks.example/runs/run-1"
    message = "No action needed right now. Druks returns with the revised plan."
    flow, reported = _reporting_build(ticket_url=ticket)
    monkeypatch.setattr(Build, "pr_number", property(lambda self: 42))

    await flow._report_step(
        "Plan", status="revising the plan", message=message, requested_changes=["Use Redis."]
    )

    title = [
        {"type": "link", "url": ticket, "text": "ENG-1", "style": {"bold": True}},
        {"type": "text", "text": "  "},
        {"type": "tag", "text": "Revising the plan", "color": "orange"},
    ]
    arrow = {"type": "text", "text": "  →  "}
    steps = [
        {"type": "tag", "text": "Plan", "color": "orange"},
        arrow,
        {"type": "tag", "text": "Implement", "color": "gray"},
        arrow,
        {"type": "tag", "text": "Draft pull request", "color": "gray"},
        arrow,
        {"type": "tag", "text": "Review", "color": "gray"},
    ]
    heading = {"type": "text", "text": "Requested changes", "style": {"bold": True}}
    change = {"type": "rich_text_section", "elements": [{"type": "text", "text": "Use Redis."}]}
    assert get_blocks("text", blocks=reported, deep_link=page) == [
        {
            "type": "container",
            "title": {"type": "plain_text", "text": "ENG-1"},
            "rich_text_title": {
                "type": "rich_text",
                "elements": [{"type": "rich_text_section", "elements": title}],
            },
            "subtitle": {"type": "plain_text", "text": "Add the endpoint"},
            "has_header_divider": True,
            "child_blocks": [
                {
                    "type": "rich_text",
                    "elements": [{"type": "rich_text_section", "elements": steps}],
                },
                {
                    "type": "rich_text",
                    "elements": [
                        {"type": "rich_text_section", "elements": [heading]},
                        {"type": "rich_text_list", "style": "bullet", "elements": [change]},
                    ],
                },
                {"type": "context", "elements": [{"type": "mrkdwn", "text": message}]},
                {
                    "type": "actions",
                    "elements": [
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "Pull request #42"},
                            "url": "https://github.com/acme/api/pull/42",
                            "action_id": "link",
                        },
                        {
                            "type": "button",
                            "text": {"type": "plain_text", "text": "Open in Druks"},
                            "url": page,
                            "action_id": "link:1",
                        },
                    ],
                },
            ],
        }
    ]
