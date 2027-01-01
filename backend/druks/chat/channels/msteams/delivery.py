import asyncio
import base64
import contextlib
import logging
import re
from collections.abc import Sequence
from urllib.parse import quote

import httpx
import httpx2
from markdown_it import MarkdownIt
from microsoft_teams import cards
from microsoft_teams.api import Account as TeamsAccount
from microsoft_teams.api import CreateConversationParams, MessageActivityInput
from sqlalchemy.ext.asyncio import AsyncSession

from druks import ui
from druks.accounts.models import Account
from druks.chat.channels.constants import IMAGE_EXTENSIONS
from druks.chat.channels.delivery import cut_markdown, get_image_files, is_druks_page
from druks.chat.exceptions import FormError
from druks.files.storage import get_file_storage
from druks.notifications import constants as notifications
from druks.notifications.buttons import encode_action, encode_button
from druks.notifications.exceptions import BlocksRefusedError, DeliveryError
from druks.notifications.models import Notification
from druks.services.microsoft import MicrosoftError
from druks.services.microsoft_teams import MicrosoftTeams
from druks.ui.blocks import get_absolute_url

from . import constants

logger = logging.getLogger(__name__)

_MARKDOWN = MarkdownIt().enable("table")
# The bytes of an image in a card, which Teams does not count.
_INLINE_IMAGE = re.compile(r'"url":"data:image/(?:png|jpeg|gif);base64,[A-Za-z0-9+/=]+"')
# An outside https address. Its path ends at the query or the fragment.
_HTTPS_ADDRESS = re.compile(r"https://[^/?#]+(?P<path>/[^?#]*)", re.IGNORECASE)
# The color of Teams for each tone. A neutral tone has none.
_COLORS = {"active": "Accent", "success": "Good", "warning": "Warning", "danger": "Attention"}
_CALLOUT_STYLES = {
    "info": "accent",
    "success": "good",
    "warning": "warning",
    "danger": "attention",
}


def escape_markdown(text: str) -> str:
    """Plain words for a text block or a fact, where Teams reads Markdown. Teams starts a
    new line only after a blank line."""
    return re.sub(r"([\\*\[\]_])", r"\\\1", text).replace("\n", "\n\n")


def get_text_block(text: str, **style) -> cards.TextBlock:
    return cards.TextBlock(text=text, wrap=True, **style)


def get_heading(text: str, level: int = 3) -> cards.TextBlock:
    size = {1: "ExtraLarge", 2: "Large"}.get(level, "Medium")
    return get_text_block(text, style="heading", weight="Bolder", size=size)


def with_title(title: str, elements: list[cards.CardElement]) -> list[cards.CardElement]:
    """An empty block shows nothing, not even its title, as in its text form."""
    if title and elements:
        return [get_heading(escape_markdown(title)), *elements]
    return elements


def get_table(rows: list[list[cards.CardElement]]) -> cards.Table:
    return cards.Table(
        first_row_as_headers=True,
        columns=[cards.ColumnDefinition(width=1) for _ in rows[0]],
        rows=[
            cards.TableRow(cells=[cards.TableCell(items=[cell]) for cell in row]) for row in rows
        ],
    )


def draw_markdown(text: str) -> list[cards.CardElement]:
    """Draw the structures that a Teams text block cannot read. Keep inline Markdown."""
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    tokens = _MARKDOWN.parse(text)
    elements = []
    for index, token in enumerate(tokens):
        if token.level or not token.map:
            continue
        start, end = token.map
        source = "\n".join(lines[start:end])
        match token.type:
            case "heading_open":
                elements.append(get_heading(tokens[index + 1].content, int(token.tag[1:])))
            case "fence" | "code_block":
                code = token.content.removesuffix("\n")
                # Only the web and desktop clients draw a code block.
                fallback = get_text_block(escape_markdown(code), font_type="Monospace")
                elements.append(
                    cards.CodeBlock(code_snippet=code, language="PlainText", fallback=fallback)
                )
            case "table_open":
                rows = []
                for cell in tokens[index + 1 :]:
                    if cell.type == "table_close":
                        break
                    if cell.type == "tr_open":
                        rows.append([])
                    if cell.type == "inline":
                        rows[-1].append(get_text_block(cell.content))
                elements.append(get_table(rows))
            case "blockquote_open":
                quote_text = re.sub(r"^ {0,3}> ?", "", source, flags=re.MULTILINE)
                elements.append(cards.Container(style="emphasis", items=draw_markdown(quote_text)))
            case "hr":
                elements.append(get_text_block("\u200b", separator=True))
            case _:
                elements.append(get_text_block(source))
    return elements


def get_input(field: dict, prefix: str = "") -> cards.CardElement:
    """The input that shows a form's ``field``. Teams does not require the answer, because a
    click on any button of the card then needs it. Druks checks the answer instead."""
    name = prefix + field["name"]
    label = field["label"]
    if not field["is_required"]:
        label += " (optional)"
    match field["field"]:
        case "text" | "text_area" if not field.get("is_list"):
            return cards.TextInput(
                id=name,
                label=label,
                value=field["value"] or None,
                is_multiline=field["field"] == "text_area",
                placeholder=field["placeholder"] or None,
            )
        case "number":
            value = field["value"]
            if value is not None:  # ast-grep-ignore: rule-2
                value = str(value).removesuffix(".0")
            return cards.TextInput(id=name, label=label, value=value)
        case "select" | "radio" | "multi_select":
            is_multiple = field["field"] == "multi_select"
            choices = []
            for option in field["options"]:
                value = option["value"]
                # Teams joins the selected values with commas.
                if is_multiple:
                    value = quote(value, safe="")
                choices.append(cards.Choice(title=option["label"], value=value))
            selected = field["value"]
            if is_multiple:
                selected = ",".join(quote(value, safe="") for value in selected)
            return cards.ChoiceSetInput(
                id=name,
                label=label,
                choices=choices,
                value=selected or None,
                wrap=True,
                style="expanded" if field["field"] == "radio" else "compact",
                is_multi_select=is_multiple,
            )
        case "checkbox":
            return cards.ToggleInput(
                id=name,
                label=label,
                title="Yes",
                value_on="true",
                value_off="false",
                value="true" if field["value"] else "false",
                wrap=True,
            )
    raise FormError(
        f"Teams has no input for field {name!r} of kind {field['field']!r}. "
        "Ask for the field on a page of the app."
    )


def get_controls(
    fields: Sequence[dict], buttons: list[cards.Action], prefix: str = ""
) -> list[cards.CardElement]:
    """An input for each field, then the buttons, in as many sets as Teams needs."""
    elements = []
    for field in fields:
        elements.append(get_input(field, prefix))
        if field["help_text"]:
            elements.append(get_text_block(escape_markdown(field["help_text"]), is_subtle=True))
    limit = constants.ACTIONS_PER_SET
    for start in range(0, len(buttons), limit):
        elements.append(cards.ActionSet(actions=buttons[start : start + limit]))
    return elements


def get_form(
    fields: Sequence[ui.Field], buttons: list[cards.Action], index: int
) -> list[cards.CardElement]:
    """The inputs and the buttons of the block at ``index`` of the message. The name of each
    input starts with ``index``, because two blocks can have fields of one name."""
    prefix = notifications.INPUT_ID_PREFIX.format(position=index)
    return get_controls([field.model_dump() for field in fields], buttons, prefix)


def get_button(action: ui.Action, verb: str) -> cards.Action:
    """The button that runs ``action``. Teams has no dialog, so an action that asks to
    confirm opens a card with the question and the button."""
    button = cards.ExecuteAction(title=action.label, verb=verb)
    if action.confirm:
        return cards.ShowCardAction(
            title=action.label,
            card=cards.AdaptiveCard(
                body=[
                    get_text_block(escape_markdown(action.confirm)),
                    cards.ActionSet(actions=[button]),
                ]
            ),
        )
    return button


def get_chart(chart: ui.Chart) -> cards.CardElement:
    # Microsoft does not say that each client of Teams draws charts.
    fallback = cards.Container(items=draw_markdown(chart.to_markdown()))
    if not chart.categories or not chart.series or any(None in one.points for one in chart.series):
        return fallback
    title = chart.title
    first = chart.series[0]
    points = list(zip(chart.categories, first.points, strict=True))
    if chart.kind == "pie":
        if not all(value and value > 0 for _, value in points):
            return fallback
        labels = [title, chart.category_label, first.label, chart.value_label]
        return cards.PieChart(
            title=" — ".join(filter(bool, labels)),
            show_title=True,
            show_legend=True,
            data=[cards.DonutChartData(legend=label, value=value) for label, value in points],
            fallback=fallback,
        )
    axes = {"x_axis_title": chart.category_label or "category", "y_axis_title": chart.value_label}
    if chart.kind == "bar" and len(chart.series) == 1:
        return cards.VerticalBarChart(
            title=" — ".join(filter(bool, [title, first.label])),
            show_title=True,
            data=[cards.VerticalBarChartDataValue(x=x, y=y) for x, y in points],
            fallback=fallback,
            **axes,
        )
    if chart.kind == "bar":
        return cards.GroupedVerticalBarChart(
            title=title,
            show_title=True,
            show_legend=True,
            data=[
                cards.GroupedVerticalBarChartData(
                    legend=series.label,
                    values=[
                        cards.BarChartDataValue(x=x, y=y)
                        for x, y in zip(chart.categories, series.points, strict=True)
                    ],
                )
                for series in chart.series
            ],
            fallback=fallback,
            **axes,
        )
    return cards.LineChart(
        title=title,
        show_title=True,
        show_legend=True,
        data=[
            cards.LineChartData(
                legend=series.label,
                values=[
                    cards.LineChartValue(x=x, y=y)
                    for x, y in zip(chart.categories, series.points, strict=True)
                ],
            )
            for series in chart.series
        ],
        fallback=fallback,
        **axes,
    )


def get_value_text(value: ui.Value) -> str:
    """The text form of ``value``, for a text block or a fact."""
    match value:
        case ui.TextValue(link=ui.Link()) | ui.StatusValue(link=ui.Link()) | ui.ControlsValue():
            # The text form of a link escapes its words.
            return value.to_markdown()
    return escape_markdown(value.to_markdown())


def get_cell(value: ui.Value, token: str, *position: int) -> cards.CardElement:
    match value:
        case ui.ControlsValue(controls=[ui.Action(fields=[]) as action]) if token:
            return cards.ActionSet(actions=[get_button(action, encode_action(token, *position))])
        case ui.NumberValue():
            return get_text_block(
                get_value_text(value), horizontal_alignment="Right", color=_COLORS.get(value.tone)
            )
        case ui.StatusValue():
            return get_text_block(get_value_text(value), color=_COLORS.get(value.tone))
        case _:
            return get_text_block(get_value_text(value))


def draw(
    block: ui.Block, images: dict[str, str], *, token: str = "", index: int = 0
) -> list[cards.CardElement]:
    """The elements that show ``block``, or its text form when Teams has no element for it.
    Only a block at the top of the message has ``token``. ``index`` is its position, which the
    buttons of its actions carry. ``images`` holds the data of each Druks image, by address."""

    def draw_all(blocks: Sequence[ui.Block]) -> list[cards.CardElement]:
        return [element for child in blocks for element in draw(child, images)]

    match block:
        case ui.Text(text=text):
            return [get_text_block(escape_markdown(text))]
        case ui.Markdown(text=text):
            return draw_markdown(text)
        case ui.Quote(text=text):
            return [
                cards.Container(style="emphasis", items=[get_text_block(escape_markdown(text))])
            ]
        case ui.Callout():
            items = [get_text_block(escape_markdown(block.text)), *draw_all(block.controls)]
            return [
                cards.Container(
                    style=_CALLOUT_STYLES[block.tone], items=with_title(block.title, items)
                )
            ]
        case ui.EmptyState():
            elements = [get_heading(escape_markdown(block.title))]
            if block.description:
                elements.append(get_text_block(escape_markdown(block.description)))
            return [*elements, *draw_all(block.controls)]
        case ui.Facts(facts=items) | ui.Metrics(metrics=items) if items:
            facts = [
                cards.Fact(title=escape_markdown(item.label), value=get_value_text(item.value))
                for item in items
            ]
            return with_title(block.title, [cards.FactSet(facts=facts)])
        case ui.Divider():
            return [get_text_block("\u200b", separator=True)]
        case ui.Table(columns=columns, rows=rows, actions=[]) if block.is_flat and columns and rows:
            header = [
                get_text_block(escape_markdown(column.label), weight="Bolder") for column in columns
            ]
            body = [
                [
                    get_cell(cell, token, index, row_number, number)
                    for number, cell in enumerate(row.cells)
                ]
                for row_number, row in enumerate(rows)
            ]
            return with_title(block.title, [get_table([header, *body])])
        case ui.Chart():
            return [get_chart(block)]
        case ui.Progress(steps=steps) if steps:
            elements = [get_heading(escape_markdown(block.label))]
            for step in steps:
                text = f"{escape_markdown(step.label)}: {get_value_text(step.status)}"
                elements.append(get_text_block(text, color=_COLORS.get(step.status.tone)))
            return elements
        case ui.Timeline(items=items) if items:
            elements = []
            for item in items:
                text = f"{ui.TimeValue(item.when).to_markdown()}: {escape_markdown(item.title)}"
                if item.status:
                    text += f" — {get_value_text(item.status)}"
                if item.description:
                    text += f"\n\n{escape_markdown(item.description)}"
                elements.append(get_text_block(text))
            return with_title(block.title, elements)
        case ui.Image():
            url = images.get(block.url, "")
            address = _HTTPS_ADDRESS.match(block.url)
            if address and address["path"].lower().endswith(IMAGE_EXTENSIONS):
                url = get_absolute_url(block.url)
            if url:
                elements = [cards.Image(url=url, alt_text=block.alternative_text)]
                if block.caption:
                    elements.append(get_text_block(escape_markdown(block.caption)))
                return elements
        case ui.ImageGallery(images=gallery) if gallery:
            return with_title(block.title, draw_all(gallery))
        case ui.Link() if address := get_absolute_url(block.url):
            return [
                cards.ActionSet(
                    actions=[cards.OpenUrlAction(title=block.label or address, url=address)]
                )
            ]
        case ui.Card():
            items = []
            if block.title:
                items.append(get_heading(escape_markdown(block.title)))
            if block.description:
                items.append(get_text_block(escape_markdown(block.description)))
            items += draw_all(block.blocks)
            if block.link:
                label = block.title or block.link.label
                items += draw(block.link.model_copy(update={"label": label}), images)
            items += draw_all(block.controls)
            return [cards.Container(items=items)] if items else []
        case ui.Cards(cards=children) if children:
            items = draw_all([block.drop]) if block.drop else []
            return with_title(block.title, [*items, *draw_all(children)])
        case ui.Section():
            items = [*draw_all(block.controls), *draw_all(block.blocks)]
            if block.title:
                heading = get_heading(escape_markdown(block.title))
                return [cards.Container(items=[heading, *items])]
            return items
        case ui.Stack():
            return draw_all(block.blocks)
        case ui.Columns(blocks=children) if children:
            columns = [
                cards.Column(width="stretch", items=draw(child, images)) for child in children
            ]
            return [cards.ColumnSet(columns=columns)]
        case ui.Action() if token:
            buttons = [get_button(block, encode_action(token, index))]
            with contextlib.suppress(FormError):
                return get_form(block.fields, buttons, index)
        case ui.Form(submit="button") if token:
            buttons = [
                get_button(action, encode_action(token, index, number))
                for number, action in enumerate([block.action, *block.extra_actions])
            ]
            with contextlib.suppress(FormError):
                elements = get_form(block.inputs, buttons, index)
                if block.description:
                    elements.insert(0, get_text_block(escape_markdown(block.description)))
                return with_title(block.title, elements)
    return draw_markdown(block.to_markdown())


def get_question(
    question: str, fields: list[dict], actions: list[dict], token: str
) -> list[cards.CardElement]:
    """The question, in Markdown, with its inputs and buttons, or the question alone with no
    ``token``: an answer closed it."""
    elements = draw_markdown(question)
    if not token:
        return elements
    # Teams leaves an empty input out of a click. The click of an ``ask`` step thus names the
    # question that the card shows.
    data = {constants.SHOWN_FIELD_KEY: fields[0]["name"]} if fields else None
    if fields and not actions:
        actions = [notifications.SUBMIT_ACTION]
    buttons = [
        cards.ExecuteAction(
            title=action["label"], verb=encode_button(token, action["id"]), data=data
        )
        for action in actions
    ]
    return [*elements, *get_controls(fields, buttons)]


def pick_controls(block: ui.Block, parts: list[cards.CardElement]) -> list[cards.CardElement]:
    """The inputs and the buttons among ``parts``, the elements that show ``block``. They
    stay when text replaces the rest."""
    match block, parts:
        case ((ui.Action() | ui.Form()), [*_, cards.ActionSet()]):
            return parts
        case ui.Table(), [*_, cards.Table(rows=rows)]:
            controls = []
            for number, row in enumerate(rows[1:], start=1):
                buttons = [
                    item for cell in row.cells for item in cell.items if item.type == "ActionSet"
                ]
                if buttons:
                    controls += [get_text_block(f"Row {number}"), *buttons]
            return controls
    return []


def get_message_size(message: MessageActivityInput) -> int:
    """The bytes of the message as Teams counts them."""
    content = message.model_dump_json(by_alias=True, exclude_none=True)
    return len(_INLINE_IMAGE.sub('"url":""', content).encode("utf-16-le"))


async def get_personal_chat(user_id: str) -> str:
    """The ID of the personal chat of the bot with the Teams user ``user_id``. Teams gives
    the chat that the bot and the person already have."""
    try:
        card = await MicrosoftTeams.get()
        client = await MicrosoftTeams.get_bot_client()
        chat = await client.conversations.create(
            CreateConversationParams(
                members=[TeamsAccount(id=user_id)], tenant_id=card.identity["tenant_id"]
            )
        )
    except (httpx2.HTTPError, httpx.HTTPError, MicrosoftError) as error:
        raise DeliveryError(type(error).__name__) from None
    return chat.id


async def send_activity(chat_id: str, message: MessageActivityInput, activity_id: str = "") -> str:
    """Post ``message`` in the chat, or put it in place of the message ``activity_id``.
    Returns the source ID of the message."""
    try:
        client = await MicrosoftTeams.get_bot_client()
        if activity_id:
            await client.conversations.update_activity(chat_id, activity_id, message)
            return f"{chat_id}:{activity_id}"
        posted = await client.conversations.create_activity(chat_id, message)
    except httpx2.HTTPStatusError as error:
        code = error.response.status_code
        if code in (400, 413):
            raise BlocksRefusedError(f"Teams HTTP {code}") from None
        raise DeliveryError(f"Teams HTTP {code}") from None
    except (httpx2.HTTPError, httpx.HTTPError, MicrosoftError) as error:
        raise DeliveryError(type(error).__name__) from None
    return f"{chat_id}:{posted.id}"


async def post(chat_id: str, text: str) -> str:
    """Post ``text`` in the chat ``chat_id``, and return the source ID of the message."""
    return await send_activity(
        chat_id, MessageActivityInput(text=text, text_format="extendedmarkdown")
    )


async def deliver(
    session: AsyncSession,
    chat_id: str,
    body: str,
    *,
    account: Account,
    blocks: Sequence[ui.Block],
    controls: list[cards.CardElement],
    token: str = "",
    deep_link: str = "",
    activity_id: str = "",
) -> str:
    """Post one message, or edit ``activity_id``, and return its ID. ``body`` is the text form
    of ``blocks``. It replaces them once when they are too large or Teams refuses them.
    ``controls`` end the message and stay whole."""
    link = f"\n{deep_link}" if deep_link else ""
    if blocks:
        images = {}
        files = await get_image_files(session, blocks, account, limit=constants.IMAGE_BYTES_LIMIT)
        for url, record in files.items():
            with contextlib.suppress(FileNotFoundError):
                content = await asyncio.to_thread(get_file_storage().open, record.id)
                images[url] = (
                    f"data:{record.content_type};base64,{base64.b64encode(content).decode()}"
                )
        elements = []
        block_controls = []
        for index, block in enumerate(blocks):
            parts = draw(block, images, token=token, index=index)
            elements += parts
            if token:
                block_controls += pick_controls(block, parts)
        if deep_link:
            label = escape_markdown(deep_link)
            if is_druks_page(deep_link):
                label = "Open in Druks"
            elements.append(get_text_block(f"[{label}]({deep_link})"))
        message = MessageActivityInput(summary=body[: constants.SUMMARY_LIMIT])
        message.add_card(cards.AdaptiveCard(body=[*elements, *controls]))
        if get_message_size(message) <= constants.MESSAGE_BYTES_LIMIT:
            try:
                return await send_activity(chat_id, message, activity_id)
            except BlocksRefusedError as error:
                logger.warning(
                    "Teams refused the card of a message. Druks sends it as text. %s", error
                )
        controls = [*block_controls, *controls]
    message = MessageActivityInput(text=link, text_format="extendedmarkdown")
    if controls:
        message.add_card(cards.AdaptiveCard(body=controls))
    room = constants.MESSAGE_BYTES_LIMIT - get_message_size(message)
    if room < 0:
        raise DeliveryError("the inputs and buttons exceed the Teams message limit")
    # A character takes 4 bytes at most. Only the body loses its end to fit.
    message.text = cut_markdown(body, room // 4) + link or None
    return await send_activity(chat_id, message, activity_id)


async def deliver_notification(
    session: AsyncSession,
    notification: Notification,
    chat_id: str,
    *,
    activity_id: str = "",
    outcome: str = "",
    question: str | None = None,
) -> str:
    """Post the notification in the chat, or edit its message ``activity_id``, and return the
    source ID. ``outcome`` takes the place of the inputs and the buttons. ``question`` is the
    question of an ``ask`` step to show, or else its first."""
    if notification.is_acknowledged and not outcome:
        outcome = notifications.CLOSED_MESSAGE
    fields, actions = await notification.get_inputs(session, question=question)
    token = "" if outcome else notification.correlation_token
    offset = notification.question_offset
    body = notification.body[:offset]
    prompt = notification.body[len(body) :].lstrip("\n")
    controls = get_question(prompt, fields or [], actions or [], token)
    if outcome:
        outcome = cut_markdown(outcome, constants.MESSAGE_TEXT_LIMIT)
        controls.append(get_text_block(escape_markdown(outcome)))
    return await deliver(
        session,
        chat_id,
        body,
        account=await notification.get_account(session),
        blocks=ui.Stack(notification.blocks or []).blocks,
        controls=controls,
        token=token,
        deep_link=notification.deep_link or "",
        activity_id=activity_id,
    )
