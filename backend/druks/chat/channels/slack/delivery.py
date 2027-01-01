import asyncio
import contextlib
import itertools
import logging
import re
from collections.abc import Sequence
from functools import partial
from typing import Literal

import aiohttp
from slack_sdk.errors import SlackApiError, SlackRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.models import Account
from druks.chat.channels.constants import IMAGE_EXTENSIONS, TRUNCATION_MARKER
from druks.chat.channels.delivery import cut_markdown, get_image_files, is_druks_page
from druks.chat.channels.slack import constants as slack
from druks.chat.exceptions import FormError
from druks.files.storage import get_file_storage
from druks.notifications import constants as notifications
from druks.notifications.buttons import encode_action, encode_button
from druks.notifications.exceptions import (
    BlocksRefusedError,
    ChannelUnavailableError,
    DeliveryError,
)
from druks.services.slack.client import SlackClient
from druks.ui.blocks import get_absolute_url, iter_parts

logger = logging.getLogger(__name__)

# What Slack's answer means when the bot cannot post to the channel, and the fix.
_CHANNEL_REASONS = {
    "not_in_channel": "the bot is not in channel {channel}. Invite the bot to the channel in Slack",
    "channel_not_found": (
        "Slack finds no channel {channel} for the bot. Check the channel ID. "
        "If the channel is private, invite the bot to it"
    ),
    "is_archived": "channel {channel} is archived. Choose another channel",
}

# What Slack answers when it refuses the blocks of a message.
_BLOCK_REFUSALS = {
    "invalid_blocks",
    "invalid_blocks_format",
    "msg_blocks_too_long",
    "posting_to_channel_denied",
}

# A link as a text form writes it: its words, each bracket escaped, then its address.
_MARKDOWN_LINK = re.compile(r"\[((?:\\.|[^\\\]])*)\]\((https?://[^)\s]+)\)", re.IGNORECASE)

# An outside http(s) address. Its path ends at the query or the fragment.
_OUTSIDE_ADDRESS = re.compile(r"https?://[^/?#]*(?P<path>[^?#]*)", re.IGNORECASE)

# A number field takes text. Slack shows its number input only in a modal.
FIELD_ELEMENTS = {
    "text": "plain_text_input",
    "text_area": "plain_text_input",
    "number": "plain_text_input",
    "select": "static_select",
    "multi_select": "multi_static_select",
    "radio": "radio_buttons",
    "checkbox": "checkboxes",
}

# The state of a task of Slack for the tone of a status. A step of another tone is pending,
# and the words of its status are the details of its task.
TASK_STATES = {
    "active": "in_progress",
    "success": "complete",
    "danger": "error",
}

# The last line of a message that Druks cut to fit Slack. It says what Druks cut. When the
# installation has an address, a link to all of it follows.
OMISSION_MESSAGE = "Druks cut the end of this message because Slack limits its length."
OMISSION_LINK = " Read all of it in Druks: {link}"
TABLE_OMISSION_MESSAGE = (
    "Druks did not send {left:,} of the {total:,} rows of this table because Slack limits its size."
)
PLAN_OMISSION_MESSAGE = (
    "Druks did not send the first {left:,} of the {total:,} tasks of this plan because Slack "
    "limits its size."
)


def get_input(field: dict) -> dict:
    """The input block that shows a form's ``field``. It holds the label, the help text as
    the hint, whether the field is optional, and an element with its default. The id of the
    block is the field's name. Slack sends the answer under the id of the block. Raises
    FormError for a kind of field that Slack has no input for."""
    if field["field"] not in FIELD_ELEMENTS:
        raise FormError(
            f"Slack has no input for field {field['name']!r} of kind {field['field']!r}. "
            "Ask for the field on a page of the app."
        )
    # Slack answers a text input with one text, and a list field sends a list. A form
    # stored before text areas took ``is_list`` has no such key.
    if field["field"] == "text_area" and field.get("is_list"):
        raise FormError(
            f"Slack has no input for the list field {field['name']!r}. Ask for the field on "
            "a page of the app."
        )
    element: dict = {"type": FIELD_ELEMENTS[field["field"]]}
    options = [
        {"text": {"type": "plain_text", "text": option["label"]}, "value": option["value"]}
        for option in field.get("options", [])
    ]
    match field:
        case {"field": "text" | "text_area", "value": value, "placeholder": placeholder}:
            element["multiline"] = field["field"] == "text_area"
            if value:
                element["initial_value"] = value
            if placeholder:
                element["placeholder"] = {"type": "plain_text", "text": placeholder}
        case {"field": "number", "value": value} if value is not None:  # ast-grep-ignore: rule-2
            element["initial_value"] = str(value).removesuffix(".0")
        case {"field": "multi_select", "value": value}:
            element["options"] = options
            if chosen_options := [option for option in options if option["value"] in value]:
                element["initial_options"] = chosen_options
        case {"field": "select" | "radio", "value": value}:
            element["options"] = options
            if chosen_options := [option for option in options if option["value"] == value]:
                element["initial_option"] = chosen_options[0]
        case {"field": "checkbox", "value": value}:
            box = {"text": {"type": "plain_text", "text": "Yes"}, "value": "yes"}
            element["options"] = [box]
            if value:
                element["initial_options"] = [box]
    block = {
        "type": "input",
        "block_id": field["name"],
        "label": {"type": "plain_text", "text": field["label"]},
        "optional": not field["is_required"],
        "element": element,
    }
    if field["help_text"]:
        block["hint"] = {"type": "plain_text", "text": field["help_text"]}
    return block


def check_input(block: dict) -> None:
    """Refuse an input block that Slack refuses: a name, a text, or options past their Slack
    limits. The id of the block names its field."""
    name, element = block["block_id"], block["element"]
    options = element.get("options", [])
    options_limit = slack.OPTIONS_LIMITS[element["type"]]
    if len(options) > options_limit:
        raise FormError(
            f"Field {name!r} has {len(options)} options. Slack shows {options_limit} at most "
            f"in this field. Give it {options_limit} options or fewer."
        )
    texts = [
        ("name", name, slack.BLOCK_ID_LIMIT),
        ("label", block["label"]["text"], slack.LABEL_LIMIT),
    ]
    if hint := block.get("hint"):
        texts.append(("help text", hint["text"], slack.HINT_LIMIT))
    if placeholder := element.get("placeholder"):
        texts.append(("placeholder", placeholder["text"], slack.PLACEHOLDER_LIMIT))
    if "initial_value" in element:
        texts.append(("value", element["initial_value"], slack.INITIAL_VALUE_LIMIT))
    for option in options:
        texts.append(("option label", option["text"]["text"], slack.OPTION_TEXT_LIMIT))
        texts.append(("option value", option["value"], slack.OPTION_VALUE_LIMIT))
    for part, text, limit in texts:
        if not 0 < len(text) <= limit:
            raise FormError(
                f"Slack takes 1 to {limit} characters for the {part} of a field. The "
                f"{part} of field {name!r} has {len(text)}. Give it 1 to {limit} characters."
            )


def cut_text(text: str, limit: int) -> str:
    """``text`` when it fits in ``limit`` characters. Otherwise, its start and an ellipsis."""
    if len(text) <= limit:
        return text
    return text[: limit - 1] + "…"


def get_image_block(image: ui.Image, slack_file_ids: dict[str, str] | None) -> dict:
    """The image block that draws ``image``: the Slack file in ``slack_file_ids`` for its
    address, or else its outside address of a png, jpg, or gif. Empty when it has neither,
    or when its alternative text or its caption is too long for Slack."""
    outside_address = _OUTSIDE_ADDRESS.match(image.url)
    address = get_absolute_url(image.url)
    source = {}
    if slack_file_ids and image.url in slack_file_ids:
        source = {"slack_file": {"id": slack_file_ids[image.url]}}
    elif (
        outside_address
        and outside_address["path"].lower().endswith(IMAGE_EXTENSIONS)
        and len(address) <= slack.IMAGE_URL_LIMIT
    ):
        source = {"image_url": address}
    if (
        source
        and len(image.alternative_text) <= slack.IMAGE_ALT_TEXT_LIMIT
        and len(image.caption) <= slack.IMAGE_TITLE_LIMIT
    ):
        block = {"type": "image", **source, "alt_text": image.alternative_text}
        if image.caption:
            block["title"] = {"type": "plain_text", "text": image.caption}
        return block
    return {}


def get_button(action: ui.Action, action_id: str) -> dict:
    """The button that runs ``action``, with Slack's dialog when it asks to confirm. Empty
    when its label is empty, or when its label or its confirm text is too long for Slack."""
    label, confirm = action.label, action.confirm
    if (
        label
        and len(label) <= slack.BUTTON_TEXT_LIMIT
        and len(confirm) <= slack.CONFIRM_TEXT_LIMIT
        and (not confirm or len(label) <= slack.CONFIRM_BUTTON_LIMIT)
    ):
        button = {
            "type": "button",
            "text": {"type": "plain_text", "text": label},
            "action_id": action_id,
        }
        if confirm:
            button["confirm"] = {
                "title": {"type": "plain_text", "text": label},
                "text": {"type": "plain_text", "text": confirm},
                "confirm": {"type": "plain_text", "text": label},
                "deny": {"type": "plain_text", "text": slack.CONFIRM_DENY_TEXT},
            }
        return button
    return {}


def get_form(
    position: int, fields: Sequence[ui.Field], actions: dict[str, ui.Action]
) -> list[dict]:
    """An input for each of ``fields``, then a button for each of ``actions``. ``actions``
    holds each action under the id of its button. The id of each input starts with
    ``position``, the position of the block of the fields in the blocks of the notification.
    A button asks with Slack's dialog when its action asks to confirm. When Slack cannot take
    one of the inputs or buttons, the function returns no block. A button then never sends a form
    without all of its inputs."""
    buttons = [get_button(action, action_id) for action_id, action in actions.items()]
    with contextlib.suppress(FormError):
        inputs = [
            {
                **get_input(field.model_dump()),
                "block_id": notifications.INPUT_ID_PREFIX.format(position=position) + field.name,
            }
            for field in fields
        ]
        for block in inputs:
            check_input(block)
        if all(buttons):
            return [*inputs, {"type": "actions", "elements": buttons}]
    return []


def escape_mrkdwn(text: str) -> str:
    """``text`` as Slack's mrkdwn shows it. Slack reads &, < and > as markup."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def get_tag(text: str, tone: str) -> dict:
    return {
        "type": "tag",
        "text": text or slack.EMPTY_CELL_TEXT,
        "color": slack.TAG_COLORS[tone],
    }


def get_rich_text(elements: list[dict]) -> dict:
    section = {"type": "rich_text_section", "elements": elements}
    return {"type": "rich_text", "elements": [section]}


def get_text_elements(text: str) -> list[dict]:
    """The words and the links of ``text``, in order, as rich text holds them."""
    elements, end = [], 0
    for link in _MARKDOWN_LINK.finditer(text):
        escaped_words, address = link.groups()
        words = escaped_words.replace("\\[", "[").replace("\\]", "]")
        elements.append({"type": "text", "text": text[end : link.start()]})
        elements.append({"type": "link", "url": address, "text": words})
        end = link.end()
    elements.append({"type": "text", "text": text[end:]})
    # Slack takes no text element without text.
    return [element for element in elements if element["text"]]


def get_link_buttons(links: Sequence[ui.Link]) -> list[dict]:
    """A button that opens each of ``links``, in order. A button is empty when Slack cannot
    draw it: its link has no address, or its label is empty, or its label or its address is too
    long for Slack. Each button after the first adds its number to its id. A block then holds no
    two buttons of one id."""
    buttons = []
    for number, link in enumerate(links):
        address = get_absolute_url(link.url)
        action_id = slack.LINK_BUTTON_ACTION_ID
        if number:
            action_id = f"{action_id}:{number}"
        button = {}
        if (
            address
            and link.label
            and len(link.label) <= slack.BUTTON_TEXT_LIMIT
            and len(address) <= slack.BUTTON_URL_LIMIT
        ):
            button = {
                "type": "button",
                "text": {"type": "plain_text", "text": link.label},
                "url": address,
                "action_id": action_id,
            }
        buttons.append(button)
    return buttons


def get_link_actions(links: Sequence[ui.Link]) -> list[dict]:
    """The actions block of a button for each of ``links``. When Slack cannot draw one of the
    buttons, a markdown block holds the text forms of the links in its place. With no links,
    there is no block."""
    buttons = get_link_buttons(links)
    if buttons and all(buttons):
        return [{"type": "actions", "elements": buttons}]
    if text := " · ".join(link.to_markdown() for link in links):
        return [{"type": "markdown", "text": text}]
    return []


def is_simple_card(card: ui.Card) -> bool:
    """Whether ``card`` holds only links and one image at most. A card block of Slack shows no
    other block."""
    kinds = [child.block for child in card.blocks]
    return set(kinds) <= {"link", "image"} and kinds.count("image") <= 1


def get_card_block(card: ui.Card, slack_file_ids: dict[str, str] | None) -> dict:
    """The card block that draws ``card``: its title, its description as the body, its image as
    the hero image, and a button for each of its links. The buttons open the link of the card,
    each link among its blocks, then each link among its controls. The link of the card takes
    the title as its label, as in its text form. Slack runs no action of the controls. Empty
    when the card is not simple, when it shows nothing, or when Slack cannot draw it."""
    images = [child for child in card.blocks if child.block == "image"]
    links = [card.link.model_copy(update={"label": card.title})] if card.link and card.title else []
    links += [child for child in card.blocks if child.block == "link"]
    links += [control for control in card.controls if control.block == "link"]
    buttons = get_link_buttons(links)
    # Slack's image element has no title. A hero image thus shows no caption.
    hero_images = [
        get_image_block(image.model_copy(update={"caption": ""}), slack_file_ids)
        for image in images
    ]
    if (
        is_simple_card(card)
        and (card.title or card.description or images or links)
        and len(card.title) <= slack.CARD_TITLE_LIMIT
        and len(card.description) <= slack.CARD_BODY_LIMIT
        and all(hero_images)
        and all(buttons)
        and len(buttons) <= slack.CARD_BUTTONS_LIMIT
    ):
        card_block = {"type": "card"}
        if card.title:
            card_block["title"] = {"type": "plain_text", "text": card.title}
        if card.description:
            card_block["body"] = {"type": "plain_text", "text": card.description}
        if hero_images:
            card_block["hero_image"] = hero_images[0]
        if buttons:
            card_block["actions"] = buttons
        return card_block
    return {}


def get_container(title: str, child_blocks: list[dict]) -> dict:
    """The container that holds ``child_blocks`` under ``title``. Empty when Slack cannot draw
    it: with no title, with a title that is too long, with no child or more children than Slack
    takes, or with a child in a markdown block. Only the message holds markdown."""
    if (
        0 < len(title) <= slack.CONTAINER_TITLE_LIMIT
        and 0 < len(child_blocks) <= slack.CONTAINER_BLOCKS_LIMIT
        and all(child["type"] != "markdown" for child in child_blocks)
    ):
        return {
            "type": "container",
            "title": {"type": "plain_text", "text": title},
            "child_blocks": child_blocks,
        }
    return {}


def get_plan(title: str, tasks: list[dict], deep_link: str | None) -> list[dict]:
    """The plan of the last 50 of ``tasks`` under ``title``. When there are more tasks, a line
    above the plan says how many Druks did not send, with ``deep_link``."""
    parts = [{"type": "plan", "title": title, "tasks": tasks[-slack.PLAN_TASKS_LIMIT :]}]
    if len(tasks) > slack.PLAN_TASKS_LIMIT:
        notice = PLAN_OMISSION_MESSAGE.format(
            left=len(tasks) - slack.PLAN_TASKS_LIMIT, total=len(tasks)
        )
        if deep_link:
            notice += OMISSION_LINK.format(link=deep_link)
        parts.insert(0, {"type": "markdown", "text": notice})
    return parts


def list_blocks(parts: list[dict]) -> list[dict]:
    """Each of ``parts`` and each block inside them, at any depth: the children of a
    container, the cards of a carousel, and the block of each item of a layout."""
    blocks = []
    for part in parts:
        blocks.append(part)
        match part:
            case {"type": "container", "child_blocks": children}:
                blocks += list_blocks(children)
            case {"type": "carousel", "elements": cards}:
                blocks += list_blocks(cards)
            case {"type": "layout", "rows": rows}:
                blocks += list_blocks([item["block"] for row in rows for item in row["items"]])
    return blocks


def get_parts(
    block: ui.Block,
    *,
    room: dict[str, int],
    slack_file_ids: dict[str, str] | None,
    deep_link: str | None,
    token: str | None = None,
    index: int = 0,
    parent: Literal["message", "container", "layout"] = "message",
    depth: int = 0,
) -> list[dict]:
    """The blocks of Slack that show ``block`` in ``parent``: the message, a container, or an
    item of a layout. ``depth`` is how many containers and layouts hold ``block``.

    Each kind of Druks block has a branch of its own. Facts and metrics become a section of
    fields for each ten, with the title on the first. A divider becomes a divider. A link
    becomes a button that opens it. In a container or a layout, text becomes a section, a
    callout becomes a context block, and a list becomes rich text with a bullet for each item.

    A table becomes a data table of its first rows that fit. When rows do not fit, a line
    above it says how many rows Druks did not send, with the link. In a layout, a table becomes
    a data table only when all of its rows fit. A table that selects rows becomes its text
    form, which holds its actions.

    A chart becomes a chart of its kind under its title, or under its value label when it has
    no title. Druks cuts each long title of a chart, and each long label of a line, bar, or
    area chart. A pie has a segment for each category. Druks cuts no label of a pie. A
    message draws the first two charts that Slack can draw.

    A progress with steps becomes a plan under its label, with a task for each step. The tone
    of the status of a step gives the state of its task. The words of the status are the
    details of a pending task, which tell a skipped step from one that waits to start. A
    timeline becomes a plan under its title, with a task for each item, oldest first. A
    timeline with no title gets one. The
    description and the time of an item are the details of its task. The task is complete
    unless the tone of the status of the item gives another state. A plan holds the last 50
    tasks. When there are more, a line above it says how many Druks did not send, with the
    link. Only the message holds a plan. A message draws its first plan. In a container or a
    layout, a progress with steps becomes a tag for each step, in the color of its tone.

    Only a block at the top of the message has ``token``, and only until its approval has an
    outcome. Such an action becomes an input for each of its fields and a button that
    carries ``token`` and ``index``, the position of the block. An action with no fields,
    alone in a cell of a table, also becomes such a button. A form that sends on a button
    becomes an input for each of its fields and a button for each of its actions. A button
    asks with Slack's dialog when its action asks to confirm.

    An image at an outside address of a png, a jpg, or a gif becomes an image block. So does
    an image whose address has a Slack file in ``slack_file_ids``. A gallery becomes one image
    block for each such image, under its title. Each other image of a gallery keeps its line
    of the text form, in its place.

    A card that holds only links and one image at most becomes a card block. Any other card
    becomes a container of its blocks, under its title and its description. So does a section
    with a title, under its title. The links of the controls of a card or a section become
    buttons. Slack runs no action of the controls. A list of cards becomes a carousel when
    each of its cards becomes a card block. Otherwise, in the message, each of its cards shows
    on its own. Columns become a layout with each column side by side. A carousel, a data
    table, and a chart each take a row of the layout. A stack, a section with no title, and
    more than three columns show their blocks in order.

    Any other block, and a block past a limit of Slack, shows its text form in a markdown
    block. A block whose text form is empty shows nothing. Only the message holds markdown. A
    container or a layout that holds a text form thus shows its own text form.

    ``room`` holds what the message has left for the text of the cells of its data tables,
    under ``cells``, for its charts, under ``charts``, and for its plans, under ``plans``. A
    block that shows its text form takes nothing from it."""
    draw = partial(get_parts, room=room, slack_file_ids=slack_file_ids, deep_link=deep_link)
    room_before = dict(room)
    parts: list[dict] = []
    match block:
        case ui.Facts(title=title, facts=items) | ui.Metrics(title=title, metrics=items):
            texts = [f"*{title}*"]
            texts += [f"*{item.label}*\n{item.value.to_markdown()}" for item in items]
            texts = [escape_mrkdwn(text) for text in texts]
            # Slack writes a link as <address|words>.
            heading, *cells = [
                _MARKDOWN_LINK.sub(r"<\2|\1>", text).replace("\\[", "[").replace("\\]", "]")
                for text in texts
            ]
            if (
                cells
                and len(heading) <= slack.SECTION_TEXT_LIMIT
                and all(len(cell) <= slack.FIELD_TEXT_LIMIT for cell in cells)
            ):
                parts = [
                    {
                        "type": "section",
                        "fields": [
                            {"type": "mrkdwn", "text": cell}
                            for cell in cells[start : start + slack.SECTION_FIELDS_LIMIT]
                        ],
                    }
                    for start in range(0, len(cells), slack.SECTION_FIELDS_LIMIT)
                ]
                if title:
                    parts[0]["text"] = {"type": "mrkdwn", "text": heading}
        case ui.Divider():
            parts = [{"type": "divider"}]
        case ui.Link():
            parts = get_link_actions([block])
        case ui.Text(text=text) if parent != "message":
            mrkdwn = escape_mrkdwn(text)
            if 0 < len(mrkdwn) <= slack.SECTION_TEXT_LIMIT:
                parts = [{"type": "section", "text": {"type": "mrkdwn", "text": mrkdwn}}]
        case ui.Callout(title=title, text=text, controls=[]) if parent != "message":
            mrkdwn = escape_mrkdwn(text)
            if title:
                mrkdwn = f"*{escape_mrkdwn(title)}*\n{mrkdwn}"
            if 0 < len(mrkdwn) <= slack.FIELD_TEXT_LIMIT:
                parts = [{"type": "context", "elements": [{"type": "mrkdwn", "text": mrkdwn}]}]
        case ui.List(title=title, items=items) if (
            parent != "message" and items and len(block.to_markdown()) <= slack.SECTION_TEXT_LIMIT
        ):
            bullets = [
                {
                    "type": "rich_text_section",
                    "elements": get_text_elements(item.to_markdown() or slack.EMPTY_CELL_TEXT),
                }
                for item in items
            ]
            sections = [{"type": "rich_text_list", "style": "bullet", "elements": bullets}]
            if title:
                heading = {"type": "text", "text": title, "style": {"bold": True}}
                sections.insert(0, {"type": "rich_text_section", "elements": [heading]})
            parts = [{"type": "rich_text", "elements": sections}]
        case ui.Table(title=title, columns=columns, rows=rows, actions=[]) if (
            block.is_flat
            and parent != "container"
            and 0 < len(columns) <= slack.TABLE_COLUMNS_LIMIT
        ):
            labels = [column.label or slack.EMPTY_CELL_TEXT for column in columns]
            size = len("".join(labels))
            body = []

            for row_index, row in enumerate(rows[: slack.TABLE_ROWS_LIMIT]):
                cells, texts = [], []

                for cell_index, value in enumerate(row.cells):
                    text = value.to_markdown() or slack.EMPTY_CELL_TEXT
                    match value:
                        case ui.ControlsValue(controls=[ui.Action(fields=[]) as action]) if (
                            token
                            and (
                                button := get_button(
                                    action, encode_action(token, index, row_index, cell_index)
                                )
                            )
                        ):
                            cells.append({"type": "action_cell", "element": button})
                            # Slack counts the text of a button toward the limit of the cells.
                            text = action.label
                        case ui.NumberValue(number=number):
                            # Slack sorts a column of number cells as numbers.
                            cells.append({"type": "raw_number", "value": number, "text": text})
                        case _ if _MARKDOWN_LINK.search(text):
                            cells.append(get_rich_text(get_text_elements(text)))
                        case _:
                            cells.append({"type": "raw_text", "text": text})
                    texts.append(text)

                if size + len("".join(texts)) > room["cells"]:
                    break
                size += len("".join(texts))
                body.append(cells)

            # Slack draws a data table only with a row under its header.
            if body and (parent == "message" or len(body) == len(rows)):
                room["cells"] -= size
                header = [{"type": "raw_text", "text": label} for label in labels]
                caption = title or labels[0]
                parts = [{"type": "data_table", "caption": caption, "rows": [header, *body]}]
            if parts and len(body) < len(rows):
                notice = TABLE_OMISSION_MESSAGE.format(left=len(rows) - len(body), total=len(rows))

                if deep_link:
                    notice += OMISSION_LINK.format(link=deep_link)
                # Above the table, its link never comes right before the link of the message.
                parts.insert(0, {"type": "markdown", "text": notice})
        case ui.Chart(
            kind="line" | "bar" | "area" as kind,
            title=title,
            categories=categories,
            series=series,
            category_label=category_label,
            value_label=value_label,
        ) if (
            parent != "container"
            and room["charts"]
            and 0 < len(series) <= slack.CHART_SERIES_LIMIT
            and 0 < len(categories) <= slack.CHART_POINTS_LIMIT
            and all(None not in one.points for one in series)
        ):
            heading = cut_text(title or value_label, slack.CHART_TITLE_LIMIT)
            labels = [
                cut_text(category or slack.EMPTY_CELL_TEXT, slack.CHART_LABEL_LIMIT)
                for category in categories
            ]
            names = [
                cut_text(one.label or slack.EMPTY_CELL_TEXT, slack.CHART_LABEL_LIMIT)
                for one in series
            ]

            if heading and len(set(labels)) == len(labels) and len(set(names)) == len(names):
                room["charts"] -= 1
                axes: dict = {"categories": labels}

                if category_label:
                    axes["x_label"] = cut_text(category_label, slack.CHART_AXIS_TITLE_LIMIT)
                if value_label:
                    axes["y_label"] = cut_text(value_label, slack.CHART_AXIS_TITLE_LIMIT)
                chart = {
                    "type": kind,
                    "series": [
                        {
                            "name": name,
                            "data": [
                                {"label": label, "value": point}
                                for label, point in zip(labels, one.points, strict=True)
                            ],
                        }
                        for name, one in zip(names, series, strict=True)
                    ],
                    "axis_config": axes,
                }
                parts = [{"type": "data_visualization", "title": heading, "chart": chart}]
        case ui.Chart(
            kind="pie",
            title=title,
            categories=categories,
            series=[one],
            value_label=value_label,
        ) if (
            parent != "container"
            and room["charts"]
            and 0 < len(categories) <= slack.CHART_SEGMENTS_LIMIT
            and all(point and point > 0 for point in one.points)
            # A cut label can hide the category of a share. Druks cuts no label of a pie.
            and all(len(category) <= slack.CHART_LABEL_LIMIT for category in categories)
        ):
            heading = cut_text(title or value_label, slack.CHART_TITLE_LIMIT)

            if heading:
                room["charts"] -= 1
                chart = {
                    "type": "pie",
                    "segments": [
                        {"label": category or slack.EMPTY_CELL_TEXT, "value": point}
                        for category, point in zip(categories, one.points, strict=True)
                    ],
                }
                parts = [{"type": "data_visualization", "title": heading, "chart": chart}]
        case ui.Progress(steps=steps) if parent != "message" and steps:
            elements = []
            for step in steps:
                if elements:
                    elements.append({"type": "text", "text": "  →  "})
                elements.append(get_tag(step.label, step.status.tone))
            parts = [get_rich_text(elements)]
        case ui.Progress(label=label, steps=steps) if (
            parent == "message" and room["plans"] and steps
        ):
            room["plans"] -= 1
            tasks = []
            for number, step in enumerate(steps):
                task = {
                    "task_id": str(number),
                    "title": step.label,
                    "status": TASK_STATES.get(step.status.tone, "pending"),
                }
                if step.status.tone not in TASK_STATES and step.status.label:
                    task["details"] = get_rich_text([{"type": "text", "text": step.status.label}])
                tasks.append(task)
            parts = get_plan(label, tasks, deep_link)
        case ui.Timeline(title=title, items=items) if (
            parent == "message" and room["plans"] and items
        ):
            room["plans"] -= 1
            tasks = []
            for number, item in enumerate(items):
                details = ui.TimeValue(item.when).to_markdown()
                if item.description:
                    details = f"{item.description}\n{details}"
                task = {
                    "task_id": str(number),
                    "title": item.title,
                    # An item happened. Its task is complete unless its status says otherwise.
                    "status": "complete",
                    "details": {
                        "type": "rich_text",
                        "elements": [
                            {
                                "type": "rich_text_section",
                                "elements": [{"type": "text", "text": details}],
                            }
                        ],
                    },
                }
                if item.status and item.status.tone in TASK_STATES:
                    task["status"] = TASK_STATES[item.status.tone]
                tasks.append(task)
            parts = get_plan(title or slack.TIMELINE_TITLE, tasks, deep_link)
        case ui.Action() if token:
            parts = get_form(index, block.fields, {encode_action(token, index): block})
        case ui.Form(submit="button") if token:
            parts = get_form(
                index,
                block.inputs,
                {
                    encode_action(token, index, number): action
                    for number, action in enumerate([block.action, *block.extra_actions])
                },
            )
        case ui.Image():
            if image_block := get_image_block(block, slack_file_ids):
                parts = [image_block]
        case ui.ImageGallery(title=title, images=images) if parent == "message" and any(
            get_image_block(image, slack_file_ids) for image in images
        ):
            parts = [{"type": "markdown", "text": f"### {title}"}] if title else []
            for image in images:
                if image_block := get_image_block(image, slack_file_ids):
                    parts.append(image_block)
                    continue
                line = f"- {image.to_markdown()}"
                if parts and parts[-1]["type"] == "markdown":
                    parts[-1]["text"] += f"\n{line}"
                else:
                    parts.append({"type": "markdown", "text": line})
        case ui.Card() if parent != "container" and (
            card_block := get_card_block(block, slack_file_ids)
        ):
            parts = [card_block]
        case ui.Card(title=title, description=description, link=link, blocks=children) if (
            not is_simple_card(block) and parent != "container" and depth < slack.NESTING_LIMIT
        ):
            header: dict = {"has_header_divider": True}
            # A description that is too long for the subtitle opens the container.
            if len(description) > slack.CONTAINER_TITLE_LIMIT:
                children = [ui.Text(description), *children]
            elif description:
                header["subtitle"] = {"type": "plain_text", "text": description}
            heading = {"type": "text", "text": title, "style": {"bold": True}}
            if link and (address := get_absolute_url(link.url)):
                heading |= {"type": "link", "url": address}
            elements = [heading]
            steps = iter_parts(children, ui.ProgressStep)
            started_statuses = [step.status for step in steps if step.status.tone != "neutral"]
            if started_statuses:
                status = started_statuses[-1]
                label = status.label[:1].upper() + status.label[1:]
                elements += [{"type": "text", "text": "  "}, get_tag(label, status.tone)]
            # Slack shows this title in place of the plain one.
            header["rich_text_title"] = get_rich_text(elements)
            child_blocks = [
                part
                for child in children
                for part in draw(child, parent="container", depth=depth + 1)
            ]
            links = [control for control in block.controls if control.block == "link"]
            if container := get_container(title, [*child_blocks, *get_link_actions(links)]):
                parts = [container | header]
        case ui.Cards(title=title, cards=cards) if cards and parent != "container":
            heading = [{"type": "markdown", "text": f"### {title}"}] if title else []
            card_blocks = [get_card_block(card, slack_file_ids) for card in cards]
            if (
                all(card_blocks)
                and len(card_blocks) <= slack.CAROUSEL_CARDS_LIMIT
                # Only the message holds the title of the list.
                and (parent == "message" or not title)
            ):
                parts = [*heading, {"type": "carousel", "elements": card_blocks}]
            elif parent == "message":
                card_parts = [
                    part for card in cards for part in draw(card, parent=parent, depth=depth)
                ]
                if card_parts:
                    parts = [*heading, *card_parts]
        case ui.Section(title=title, blocks=children, controls=controls):
            # The links of the section come first, as in its text form.
            actions = get_link_actions([control for control in controls if control.block == "link"])
            if not title:
                parts = [
                    *actions,
                    *(
                        part
                        for child in children
                        for part in draw(child, parent=parent, depth=depth)
                    ),
                ]
            elif parent != "container" and depth < slack.NESTING_LIMIT:
                child_blocks = [
                    part
                    for child in children
                    for part in draw(child, parent="container", depth=depth + 1)
                ]
                if container := get_container(title, [*actions, *child_blocks]):
                    parts = [container]
        case ui.Columns(blocks=columns) if len(columns) <= slack.LAYOUT_ITEMS_LIMIT:
            # Columns that cannot be a layout here show their text form.
            if parent != "layout" and depth < slack.NESTING_LIMIT:
                # Each column is one item of the layout. An empty column is none.
                items = [draw(column, parent="layout", depth=depth + 1) for column in columns]
                items = [item for item in items if item]
                if items and all(
                    len(item) == 1 and item[0]["type"] != "markdown" for item in items
                ):
                    rows = []
                    for is_wide, group in itertools.groupby(
                        (item for (item,) in items),
                        key=lambda item: item["type"] in slack.WIDE_BLOCK_TYPES,
                    ):
                        row_items = list(group)
                        rows += [[item] for item in row_items] if is_wide else [row_items]
                    layout_rows = [{"items": [{"block": item} for item in row]} for row in rows]
                    parts = [{"type": "layout", "label": slack.LAYOUT_LABEL, "rows": layout_rows}]
        case ui.Stack(blocks=children) | ui.Columns(blocks=children):
            parts = [part for child in children for part in draw(child, parent=parent, depth=depth)]
    if not parts:
        room.update(room_before)
        if text_form := block.to_markdown():
            parts = [{"type": "markdown", "text": text_form}]
    return parts


def get_blocks(
    text: str,
    *,
    blocks: Sequence[ui.Block] = (),
    slack_file_ids: dict[str, str] | None = None,
    question: str = "",
    deep_link: str | None = None,
    actions: list[dict] | None = None,
    fields: list[dict] | None = None,
    token: str | None = None,
    outcome: str = "",
) -> list[dict]:
    """The blocks of a notification's message, in order. First come ``text`` as markdown, or
    ``blocks`` as Slack draws them, with a link that opens ``deep_link``. An address outside
    Druks is a line of text in place of the link. A chat agent's ``question`` comes after that.
    Then come an input for each of ``fields``, a button that carries ``token`` for each action,
    and ``outcome``.

    Fields without actions are a form. Its one button is its Submit button. Fields with
    actions are a run's questions and note.

    An input shows the start of a label that is too long for it. The content holds the
    whole label. The message holds no input that Slack refuses. Druks still sends the message,
    with its question in the content.

    ``get_parts`` draws each of ``blocks``. While there is no ``outcome``, the actions of the
    blocks carry ``token``. Text that follows text joins it in one markdown block. When the
    blocks are one card, with or without a callout after it, the container of the card holds
    the callout and the link if they fit.

    ``blocks`` use the room that the rest leaves, the question included. Each block inside a
    container, a carousel, or a layout takes room too. When no room is left, the last block
    holds the text forms of the other blocks. A block that does not fit whole, such as a
    gallery, a form, or a container, is one of them. When the markdown is longer than Slack
    accepts, Druks cuts the end of the blocks. A line in place of the link then says so, with
    the link."""
    controls: list[dict] = []
    if fields and actions:
        inputs_by_id = {}
        for field in fields:
            block = get_input(
                {
                    **field,
                    "label": cut_text(field["label"], slack.LABEL_LIMIT),
                    "options": [
                        {
                            **option,
                            "label": cut_text(option["label"], slack.OPTION_TEXT_LIMIT),
                        }
                        for option in field.get("options", [])
                    ],
                }
            )
            with contextlib.suppress(FormError):
                check_input(block)
                # Slack refuses a message with two blocks of one id.
                inputs_by_id.setdefault(block["block_id"], block)
        inputs = list(inputs_by_id.values())
        # The content and the buttons take a block each. The note is the last input. It stays
        # when the message has no room for every input.
        room = slack.MESSAGE_BLOCKS_LIMIT - 2
        controls += inputs if len(inputs) <= room else [*inputs[: room - 1], inputs[-1]]
    elif fields:
        controls += [get_input(field) for field in fields]
        actions = [notifications.SUBMIT_ACTION]
    if actions:
        controls.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": action["label"]},
                        "action_id": encode_button(token, action["id"]),
                    }
                    for action in actions
                ],
            }
        )
    if outcome:
        section = {"type": "mrkdwn", "text": cut_markdown(outcome, slack.SECTION_TEXT_LIMIT)}
        controls.append({"type": "section", "text": section})
    if not blocks:
        return [{"type": "markdown", "text": text}, *controls]
    # The question stays whole above its inputs and buttons.
    if question:
        controls.insert(0, {"type": "markdown", "text": question})
    content: list[dict] = []
    message_room = {
        "cells": slack.MESSAGE_CELL_TEXT_LIMIT,
        "charts": slack.MESSAGE_CHARTS_LIMIT,
        "plans": slack.MESSAGE_PLANS_LIMIT,
    }
    # An outcome closes the message, so its blocks lose their buttons.
    if outcome:
        token = ""
    draw = partial(
        get_parts,
        room=message_room,
        slack_file_ids=slack_file_ids,
        deep_link=deep_link,
        token=token,
    )
    line, links = deep_link or "", []
    if is_druks_page(line):
        line, links = "", [ui.Link("Open in Druks", url=line)]
    match blocks:
        case [ui.Card() as card] | [ui.Card() as card, ui.Callout()] if not is_simple_card(card):
            contents = {
                "blocks": [*card.blocks, *blocks[1:]],
                "controls": [*card.controls, *links],
            }
            whole_card = card.model_copy(update=contents)
            # This draw only asks whether it all fits. It takes no room from the message.
            parts = draw(whole_card, room=dict(message_room))
            if parts and parts[0]["type"] == "container":
                blocks, links = [whole_card], []

    blocks = [*blocks, *links]
    for index, block in enumerate(blocks):
        parts = draw(block, index=index)
        # One block of the room stays free for the link. When no room is left, its last
        # block holds the other blocks as their text forms.
        is_full = len(list_blocks([*content, *parts])) >= slack.MESSAGE_BLOCKS_LIMIT - len(controls)
        if is_full:
            parts = [{"type": "markdown", "text": ui.Stack(blocks[index:]).to_markdown()}]
        for part in parts:
            if part["type"] == "markdown" and content and content[-1]["type"] == "markdown":
                content[-1] = {
                    "type": "markdown",
                    "text": f"{content[-1]['text']}\n\n{part['text']}",
                }
            else:
                content.append(part)
        if is_full:
            break
    markdown_size = sum(len(part["text"]) for part in content if part["type"] == "markdown")
    # The line adds one newline before it.
    if markdown_size + bool(line) + len(line) + len(question) > slack.MARKDOWN_TEXT_LIMIT:
        line = OMISSION_MESSAGE + (OMISSION_LINK.format(link=deep_link) if deep_link else "")
        room = slack.MARKDOWN_TEXT_LIMIT - len(line) - 1 - len(question)
        kept_parts = []
        # The content keeps its start, as a cut body does. Druks removes what follows the cut.
        for part in content:
            if part["type"] == "markdown" and len(part["text"]) > room:
                if room > len(TRUNCATION_MARKER):
                    kept_parts.append(
                        {"type": "markdown", "text": cut_markdown(part["text"], room)}
                    )
                break
            if part["type"] == "markdown":
                room -= len(part["text"])
            kept_parts.append(part)
        content = kept_parts
    if line and content and content[-1]["type"] == "markdown":
        content[-1] = {"type": "markdown", "text": f"{content[-1]['text']}\n{line}"}
    elif line:
        content.append({"type": "markdown", "text": line})
    return [*content, *controls]


async def deliver(
    client: SlackClient,
    channel: str,
    body: str,
    *,
    session: AsyncSession,
    account: Account | None,
    blocks: list[dict] | None = None,
    thread_ts: str = "",
    message_ts: str = "",
    user: str = "",
    actions: list[dict] | None = None,
    fields: list[dict] | None = None,
    token: str | None = None,
    deep_link: str | None = None,
    outcome: str = "",
    question_offset: int | None = None,
    mention: str | None = None,
    username: str | None = None,
    icon_url: str | None = None,
) -> dict:
    """Post ``body`` as markdown, with ``deep_link`` on the line after it. ``blocks`` are
    the Druks blocks whose text form is ``body`` up to its question. Slack draws them in its
    place. When Slack refuses them, Druks sends the body in their place once.

    Each action becomes a button that carries ``token``. A click then answers this
    notification. Each of ``fields`` becomes an input above the buttons. Without actions,
    the button below the inputs is a Submit button that carries ``token``.

    With ``message_ts``, Druks edits that posted message. ``outcome`` then replaces its
    buttons and inputs. With ``user``, only that person sees the message.
    ``question_offset`` is where a chat agent's question starts in ``body``. The question
    keeps its room when Druks cuts the rest to fit, with blocks and without. ``mention`` is
    the Slack user that the start of the message mentions.

    Before the post, Druks uploads to Slack the Druks file of each image that the message
    shows: in an image block, at any depth, or as the hero image of a card. The file is a
    png, a jpg, or a gif of at most 10 MiB, of an app that ``account`` can use. ``account``
    is the account that the message is for. Only a message with no blocks has none. Druks
    reads the record of the file in ``session``. Slack keeps each file private.

    The uploads stop at Slack's answer missing_scope, because each upload after it fails
    too. An image whose upload fails keeps its link. Druks uploads nothing again when it
    sends the body in place of the blocks.

    ``username`` and ``icon_url`` replace the app's name and picture on a new message.
    Returns Slack's answer, which names the message's channel and ts."""
    link = f"\n{deep_link}" if deep_link else ""
    if mention:
        tag = ui.Markdown(f"<@{mention}>")
        body = f"{tag.text}\n\n{body}"
        if question_offset:
            question_offset += len(tag.text) + 2
        if blocks:
            # The mention joins the first block, so that each action keeps its position.
            head = ui.Stack([tag, blocks[0]]).model_dump(mode="json", by_alias=True)
            blocks = [head, *blocks[1:]]
    reply, question = body, ""
    if question_offset:
        reply, question = body[:question_offset], body[question_offset:]
    # Slack refuses markdown longer than this. A long body loses its end and keeps the link.
    # The link opens the full text.
    text = (
        cut_markdown(reply, slack.MARKDOWN_TEXT_LIMIT - len(question) - len(link)) + question + link
    )
    message = partial(
        get_blocks, text, actions=actions, fields=fields, token=token, outcome=outcome
    )

    async def post(parts: list[dict]) -> dict:
        # Each raise is from None, because these errors can keep the request. Its headers
        # carry the bot token.
        try:
            if message_ts:
                response = await client.chat_update(
                    channel=channel,
                    ts=message_ts,
                    text=cut_markdown(text, slack.EDIT_TEXT_LIMIT),
                    blocks=parts,
                )
            elif user:
                response = await client.chat_postEphemeral(
                    channel=channel, user=user, text=text, blocks=parts, thread_ts=thread_ts or None
                )
            else:
                response = await client.chat_postMessage(
                    channel=channel,
                    text=text,
                    blocks=parts,
                    thread_ts=thread_ts or None,
                    username=username,
                    icon_url=icon_url,
                )
        except SlackApiError as error:
            reason = error.response.get("error") or f"HTTP {error.response.status_code}"
            if reason in _CHANNEL_REASONS:
                raise ChannelUnavailableError(
                    _CHANNEL_REASONS[reason].format(channel=channel)
                ) from None
            if reason in _BLOCK_REFUSALS:
                raise BlocksRefusedError(reason) from None
            raise DeliveryError(reason) from None
        except (aiohttp.ClientError, TimeoutError) as error:
            raise DeliveryError(type(error).__name__) from None
        return response.data

    if blocks:
        druks_blocks = ui.Stack(blocks).blocks
        # In a block of its own, the question needs no blank line before it.
        draw = partial(
            message, blocks=druks_blocks, question=question.lstrip("\n"), deep_link=deep_link
        )
        files = await get_image_files(session, druks_blocks, account, limit=slack.IMAGE_BYTES_LIMIT)
        # This layout uses the address of each file in place of a Slack file id. An image
        # that keeps its block then names its address.
        drawn = draw(slack_file_ids={url: url for url in files})
        shown_images = [part.get("hero_image", part) for part in list_blocks(drawn)]
        shown_urls = dict.fromkeys(
            image["slack_file"]["id"] for image in shown_images if "slack_file" in image
        )
        slack_file_ids = {}
        for url in shown_urls:
            record = files[url]
            try:
                upload = await client.files_upload_v2(
                    filename=record.name,
                    content=await asyncio.to_thread(get_file_storage().open, record.id),
                )
            except SlackApiError as error:
                reason = error.response.get("error")
                logger.warning(
                    "Slack refused the upload of file %s. Its image goes as a link. %s",
                    record.id,
                    reason,
                )
                if reason == "missing_scope":
                    break
            except (
                FileNotFoundError,
                SlackRequestError,
                aiohttp.ClientError,
                TimeoutError,
            ) as error:
                logger.warning(
                    "The upload of file %s to Slack failed. Its image goes as a link. %s",
                    record.id,
                    type(error).__name__,
                )
            else:
                slack_file_ids[url] = upload["file"]["id"]
        parts = draw(slack_file_ids=slack_file_ids)
        try:
            return await post(parts)
        except BlocksRefusedError as error:
            # Slack can refuse a block that Druks draws. Druks then sends the text form in its
            # place.
            logger.warning(
                "Slack refused the blocks of a message. Druks sends it as text. %s", error
            )
    return await post(message())
