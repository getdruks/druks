from datetime import UTC, date, datetime

import pytest
from druks.files import File
from druks.ui import (
    Calendar,
    Files,
    FileSummary,
    Image,
    Link,
    Page,
    Progress,
    ProgressStep,
    StatusValue,
    Timeline,
    TimelineItem,
    Video,
)

AT = datetime(2026, 8, 29, 9, 14, 2, tzinfo=UTC)


def wire(*blocks):
    return Page("Run", blocks=list(blocks)).model_dump(by_alias=True, mode="json")["blocks"]


def test_a_timeline_item_carries_its_stamp_and_status():
    (block,) = wire(
        Timeline(
            [
                TimelineItem(
                    when=AT, title="Run started", status=StatusValue("active", tone="active")
                )
            ],
            title="Sweep",
        )
    )

    assert block == {
        "block": "timeline",
        "title": "Sweep",
        "items": [
            {
                "when": "2026-08-29T09:14:02Z",
                "title": "Run started",
                "description": "",
                "status": {"value": "status", "label": "active", "tone": "active", "link": None},
            }
        ],
    }


def test_progress_carries_its_three_shapes():
    determinate, indeterminate, staged = wire(
        Progress("Sweeping peers", completed=3, total=8),
        Progress("Waiting"),
        Progress("Stages", steps=[ProgressStep(label="plan", status=StatusValue("done"))]),
    )

    assert determinate["completed"] == 3.0
    assert determinate["steps"] == []
    assert indeterminate["completed"] is None
    assert staged["steps"] == [
        {
            "label": "plan",
            "status": {"value": "status", "label": "done", "tone": "neutral", "link": None},
        }
    ]


def test_an_image_carries_its_alternative_text():
    (block,) = wire(Image(url="/api/files/a", alternative_text="Flat at 40 ms.", caption="Latency"))

    assert block == {
        "block": "image",
        "url": "/api/files/a",
        "alternativeText": "Flat at 40 ms.",
        "caption": "Latency",
    }


def test_a_video_carries_its_address_and_its_title():
    (block,) = wire(Video(url="/api/files/a", title="The launch."))

    assert block == {"block": "video", "url": "/api/files/a", "title": "The launch."}


@pytest.mark.parametrize("blank", ["", "   "])
def test_a_video_rejects_a_title_that_says_nothing(blank):
    with pytest.raises(ValueError):
        Video(url="/api/files/a", title=blank)


def test_files_take_the_files_primitive():
    file = File(id="018f2c1e", name="sweep.csv", size=4211, content_type="text/csv")

    (block,) = wire(Files([file], title="Report"))

    assert block["files"] == [
        {
            "id": "018f2c1e",
            "name": "sweep.csv",
            "contentType": "text/csv",
            "size": 4211,
            # The platform's own route, which keeps the identity gate.
            "url": "/api/files/018f2c1e",
        }
    ]


def test_a_file_summary_can_be_given_directly():
    summary = FileSummary(id="a", name="n", content_type="text/plain", size=1)

    (block,) = wire(Files([summary]))

    assert block["files"][0]["id"] == "a"


@pytest.mark.parametrize("blank", ["", "   ", "\t", "\n"])
def test_an_image_rejects_alternative_text_that_says_nothing(blank):
    with pytest.raises(ValueError):
        Image(url="/api/files/a", alternative_text=blank)


def test_a_timeline_stamp_must_name_a_moment():
    with pytest.raises(ValueError):
        TimelineItem(when=datetime(2026, 8, 29, 9, 14, 2), title="Run started")


def test_a_file_url_always_goes_through_the_platform_route():
    summary = FileSummary(id="a", name="n", content_type="text/plain", size=1)

    assert summary.url == "/api/files/a"


@pytest.mark.parametrize(
    "bad",
    [
        {"completed": 2, "total": 1},
        {"completed": float("nan")},
        {"total": 0},
        {"completed": 1, "steps": [ProgressStep(label="plan", status=StatusValue("done"))]},
    ],
)
def test_progress_takes_one_shape_inside_its_bounds(bad):
    with pytest.raises(ValueError):
        Progress("Sweeping", **bad)


def test_a_timeline_orders_itself_oldest_first():
    timeline = Timeline(
        [
            TimelineItem(when=datetime(2026, 8, 29, 10, 0, tzinfo=UTC), title="finished"),
            TimelineItem(when=datetime(2026, 8, 29, 9, 0, tzinfo=UTC), title="started"),
        ]
    )

    assert [item.title for item in timeline.items] == ["started", "finished"]


def test_a_timeline_keeps_microseconds_apart():
    timeline = Timeline(
        [
            TimelineItem(when=datetime(2026, 8, 29, 9, 0, 0, 900, tzinfo=UTC), title="later"),
            TimelineItem(when=datetime(2026, 8, 29, 9, 0, 0, 100, tzinfo=UTC), title="earlier"),
        ]
    )

    assert [item.title for item in timeline.items] == ["earlier", "later"]


def test_a_calendar_validates_the_month_and_orders_the_entries():
    """A date inside the month selects it. The earliest entry comes first."""
    calendar = Calendar(
        date(2026, 8, 21),
        [
            TimelineItem(when=AT, title="Acme"),
            TimelineItem(when=AT.replace(hour=8), title="Shop"),
        ],
    )

    [block] = wire(calendar)
    assert block["month"] == "2026-08-21"
    assert [item["title"] for item in block["items"]] == ["Shop", "Acme"]
    with pytest.raises(ValueError):
        Calendar("2026-08", [])


def test_a_timeline_item_links_its_title_to_a_page():
    """The entry carries the page and its arguments."""
    link = Link(page="lead", arguments={"row_id": "7"})
    [block] = wire(Timeline([TimelineItem(when=AT, title="Acme", link=link)]))

    [item] = block["items"]
    assert (item["link"]["page"], item["link"]["arguments"]) == ("lead", {"row_id": "7"})


def test_a_calendar_writes_the_time_and_title_of_each_entry():
    """The text form uses the same UTC time and list as a timeline."""
    items = [
        TimelineItem(when=AT, title="Acme"),
        TimelineItem(when=AT.replace(hour=10), title="Shop"),
    ]
    calendar = Calendar(AT.date(), items)

    assert calendar.to_markdown() == "- 2026-08-29 09:14 UTC: Acme\n- 2026-08-29 10:14 UTC: Shop"
