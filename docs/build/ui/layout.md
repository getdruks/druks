---
title: "Text and layout"
---

Use these blocks in `ui.Page(blocks=[...])`. See [constructor examples](/build/ui/choose).

## Text

```python
class Text:
    block: Literal["text"] = "text"
    text: str
```

## Markdown

```python
class Markdown:
    block: Literal["markdown"] = "markdown"
    text: str
```

The shell renders the markdown. It strips raw HTML. When Markdown is the only block in an unlinked card, long text folds after about six lines. **Show more** reveals the rest.

## Quote

```python
class Quote:
    block: Literal["quote"] = "quote"
    text: str
```

Use `Quote` for verbatim messages. It preserves line breaks and ignores markup. `Text` joins lines into a paragraph. `Markdown` formats the content.

## Section

```python
class Section:
    block: Literal["section"] = "section"
    count: int | None = None
    title: str = ""
    name: str = ""
    controls: list[Action | Link] = []
    blocks: list[Block] = []
    follows: Follows | None = None
```

Set `count` to a nonnegative integer to show it beside the title, including zero. Omit it for a heading without a count.

Section controls appear beside the title. A link with the default tone shows as text. Use `tone="primary"` for a button. An action in `blocks` stays in the body.

The controls are inside the section region. A region refresh then replaces the
heading, the controls, and the body together.

## Card

```python
class Card:
    block: Literal["card"] = "card"
    title: str = ""
    description: str = ""
    blocks: list[Block] = []
    controls: list[Action | Link] = []
    link: Link | None = None
    drag: dict = {}
```

`link` is the card's destination. With no `controls`, the shell makes the whole
panel the control. With `controls`, the title carries the link. A button is then
never inside an anchor. A linked card must not hold other links in
`blocks`.

`drag` is what a [`Cards.drop`](#cards) action receives. An empty `drag` means the card
does not move.

## Cards

```python
class Cards:
    block: Literal["cards"] = "cards"
    title: str = ""
    cards: list[Card] = []
    empty: EmptyState | None = None
    layout: Literal["wrap", "stack", "tiles"] = "wrap"
    drop: Action | None = None
```

Use `Cards` for a collection. This example assumes a list of peers and two page routes.

```python
ui.Cards(
    title="Peers",
    cards=[
        ui.Card(
            title=peer.name,
            blocks=[ui.Text(peer.name)],
            link=ui.Link(peer.name, page="peer", arguments={"peer_id": peer.id}),
        )
        for peer in peers
    ],
    empty=ui.EmptyState("No peer yet", controls=[ui.Link("Add one", page="new_peer")]),
)
```

`wrap` (the default) puts as many cards in a row as the screen holds. `stack`
is one column, for a board of statuses. `tiles` is a wrap of squares. An image
fills each card. The dashboard crops the image to fill the card.

`drop` is the action that a card submits when a person drags it onto this list.
The shell merges the card's `drag` into the action arguments and runs the
operation. The drop is the submit. `drop` cannot set `fields` or `confirm`.

A drop onto the same list does nothing. A click on a linked card still opens it.
While the operator drags a card, the shell dims it and shows a placeholder in the
list under the pointer. The action runs only on drop.

With no cards, the shell shows the title and `empty` in their place. With no
cards and no `empty`, it shows nothing unless the list sets `drop`. An empty
column can then still receive a card. `Table` does the same for `empty`.

Use `EmptyState` to suggest a next action, such as adding the first card.

## Callout

```python
class Callout:
    block: Literal["callout"] = "callout"
    tone: Literal["info", "success", "warning", "danger"] = "info"
    title: str = ""
    text: str
    controls: list[Action | Link] = []
```

`controls` are the next step that the message points at. The shell shows them
under the text.

## Divider

```python
class Divider:
    block: Literal["divider"] = "divider"
```

## EmptyState

```python
class EmptyState:
    block: Literal["empty_state"] = "empty_state"
    title: str
    description: str = ""
    controls: list[Action | Link] = []
```

## Stack

```python
class Stack:
    block: Literal["stack"] = "stack"
    gap: Literal["small", "medium", "large"] = "medium"
    blocks: list[Block] = []
```

A `Stack` that holds no block is false. `if stack:` then asks whether it shows
something. Every other block is always true.

## Columns

```python
class Columns:
    block: Literal["columns"] = "columns"
    layout: Literal["even", "sidebar", "split"] = "even"
    blocks: list[Block] = []
```

Each child block is one column. `even` shares the width. `sidebar` keeps the
last column narrow. On a narrow screen, the columns stack.

`split` must be the only block on the page. Supply exactly two independently scrolling panes, a list and its detail view. Other layouts can contain `Stack` and `Columns` blocks.
