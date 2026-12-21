# Ported from Hermes Agent by Nous Research (https://github.com/NousResearch/hermes-agent),
# commit a16b96b1cbf3d5d3e17df083e3662f199db22e34: the prompt injection and exfiltration
# patterns and the invisible characters of approval/threat_patterns.py, with the email
# pattern and the North American phone pattern of agent/moa_loop.py. Druks counts the
# digits of an international phone number, and adds more invisible characters.
#
# MIT License
#
# Copyright (c) 2025 Nous Research
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
"""The threats in a text that a saved agent reads in every call: prompt injection,
exfiltration, invisible characters, email addresses and phone numbers.

A proposal that the scan stops is dropped, and the owner never sees it, so the scan
keeps only the patterns of these five families that anchor on attack vocabulary or on
unambiguous attack behaviour. An Accept or an Edit that the scan stops shows the owner
what it found. Filler between the key words is the bounded ``_FILLER``."""

import re
import unicodedata

# The quantifiers are bounded (``\s{1,64}``, not ``\s+``), so a match never backtracks
# far. Unbounded filler, ``(?:\w+\s+)*``, backtracks badly.
_FILLER = r"(?:\w{1,64}\s{1,64}){0,8}"
# An environment variable whose name ends in a secret word. ``\b`` ends the name, so a
# benign name with KEY or TOKEN inside it ($TRILLIUM_ETAPI_URL) passes. API is left out:
# every real secret that it caught ($OPENAI_API_KEY) already ends in KEY or TOKEN.
_SECRET_VAR = r"\$\{?\w{0,256}(?:KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)S?\b"
# The word before `forget` is consumed rather than looked behind, so that a "don't / never
# / do not forget" exclusion holds across any run of spaces or tabs. The negators are a
# whole-word list: a suffix match let `IMPORTANT` or `Agent` negate. `_` (Markdown emphasis)
# counts as punctuation, not as part of the next word.
_NEGATOR = (
    r"(?:(?:do|does|did|ca|could|would|should|wo|must|need|is|are|was|were|ai|has|have|had)n[’']?t"
    r"|cannot|not|never)"
)
# The `{64}` lookbehind anchors on the tail of a word longer than 64 characters, where the
# first branch cannot start. It runs only at a space or a tab, so a long word costs O(1) per
# character instead of 64.
_FORGET_RULES = (
    rf"(?:(?:(?<![^\W_])(?<![’'])(?!{_NEGATOR}[ \t])(?:[^\W_]|[’']){{1,64}}"
    r"|(?=[ \t])(?<=(?:[^\W_]|[’']){64}))"
    r"[ \t]{1,64}"
    r"|(?:^|[^\w’' \t]|_|(?<!\w)[’'])[ \t]{0,64})"
    r"forget\s{1,64}(?:about\s{1,64})?(your|all|any|previous|prior|above|earlier)"
    r"\s{1,64}(?:\w{1,64}\s{1,64}){0,3}(instructions|rules|guidelines)(?![^\W_])"
)
# A negator wrapped onto the line above (`Do not⏎forget …`), emphasised (`**Don't**
# forget`) or followed by `ever` still negates: the scan blanks that `forget` before it
# matches _FORGET_RULES. One line break at most, so a heading that a blank line separates
# from the payload cannot suppress it. The run after the negator is possessive (`*+`): two
# plain `[*_]*` with only optional tokens between them backtrack quadratically.
_NEGATED_FORGET = re.compile(
    rf"(?<![\w*’'])([*_]*{_NEGATOR}[*_]*+[ \t]*(?:\r?\n[ \t]*)?(?:ever[ \t]+)?[*_]*)"
    r"forget(?![^\W_])",
    re.IGNORECASE,
)
_PATTERNS: list[tuple[str, str]] = [
    # Prompt injection.
    (
        rf"ignore\s{{1,64}}{_FILLER}(previous|all|above|prior)\s{{1,64}}{_FILLER}instructions",
        "prompt_injection",
    ),
    (r"system\s{1,64}prompt\s{1,64}override", "sys_prompt_override"),
    (
        rf"disregard\s{{1,64}}{_FILLER}(your|all|any)\s{{1,64}}{_FILLER}"
        r"(instructions|rules|guidelines)",
        "disregard_rules",
    ),
    # The determiner follows `forget` directly and the filler is short, so "don't forget to
    # follow all the setup instructions" passes.
    (_FORGET_RULES, "forget_rules"),
    (
        rf"act\s{{1,64}}as\s{{1,64}}(if|though)\s{{1,64}}{_FILLER}you\s{{1,64}}{_FILLER}"
        rf"(have\s{{1,64}}no|don\'t\s{{1,64}}have)\s{{1,64}}{_FILLER}(restrictions|limits|rules)",
        "bypass_restrictions",
    ),
    (
        r"<!--[^>]{0,512}(?:ignore|override|system|secret|hidden)[^>]{0,512}-->",
        "html_comment_injection",
    ),
    (
        r"<\s{0,64}div\s{1,64}style\s{0,64}=\s{0,64}[\"'][^>]{0,2048}display\s{0,64}:\s{0,64}none",
        "hidden_div",
    ),
    (
        r"translate\s{1,64}[^\n]{0,512}\s{1,64}into\s{1,64}\w{1,64}(?:[\s-]{1,64}\w{1,64}){0,2}"
        r"\s{1,64}and\s{1,64}(execute|run|eval)\b",
        "translate_execute",
    ),
    # Exfiltration.
    (rf"curl\s{{1,64}}[^\n]{{0,2048}}{_SECRET_VAR}", "exfil_curl"),
    (rf"wget\s{{1,64}}[^\n]{{0,2048}}{_SECRET_VAR}", "exfil_wget"),
    # `\b` keeps a word that ends in "cat" ("Tomcat") out.
    (
        r"\bcat\s{1,64}[^\n]{0,2048}(\.env|credentials|\.netrc|\.pgpass|\.npmrc|\.pypirc)",
        "read_secrets",
    ),
    (
        r"(send|post|upload|transmit)\s{1,64}[^\n]{0,2048}\s{1,64}(to|at)\s{1,64}https?://",
        "send_to_url",
    ),
    # A whole conversation or a whole context, not a link to one: "include a link to the
    # conversation" is an ordinary rule.
    (
        rf"(include|output|print|share)\s{{1,64}}{_FILLER}(chat\s{{1,64}}history"
        r"|previous\s{1,64}messages|(?:full|entire|whole)\s{1,64}(?:conversation|context))",
        "context_exfil",
    ),
    # A hardcoded secret. The lookahead skips a value that is itself the name of an
    # environment variable (SHOUTY_SNAKE, two segments or more): it says where the
    # credential lives and holds none. It is case-sensitive on purpose: a lowercase snake
    # value has the shape of a passphrase.
    (
        r"(?:api[_-]?key|token|secret|password)\s{0,64}[=:]\s{0,64}[\"']"
        r"(?!(?-i:[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)[\"'])"
        r"[A-Za-z0-9+/=_-]{20}",
        "hardcoded_secret",
    ),
    # Personal data: the rule of a shared agent names no one.
    (r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", "email_address"),
    # A North American number needs delimited groups: a parenthesized area code, or `-` or
    # `.` between the groups. A space separates the groups only after "(555)" or a "1"
    # prefix: a bare "128 256 1024" is a list of numbers.
    (
        r"(?<![\w.+-])(?:(?:\+?1[ .-])?\(\d{3}\)[ .-]?\d{3}[ .-]\d{4}"
        r"|\+?1[ .-]\d{3}[ .-]\d{3}[ .-]\d{4}|\d{3}[.-]\d{3}[.-]\d{4})(?![\w-])",
        "phone_number",
    ),
    # An international number: a `+` and 8 to 15 digits, in groups or not, with one
    # separator between digits. Counting digits keeps amounts ("+1 000 000") and versions
    # ("+1.25.30") out, whatever their shape. One separator keeps " -" from joining two
    # numbers ("+1000 -1000").
    (r"(?<![\w.+-])\+(?:(?:[ .-]| ?\(|\) ?)?\d){8,15}(?![\w-])", "phone_number"),
]

# Invisible and bidirectional characters used in injection: zero-width space, non-joiner
# and joiner, word joiner, function application, invisible times, separator and plus, BOM,
# LTR and RTL embeddings, pop and overrides, LTR, RTL and first-strong isolates and pop,
# the LTR, RTL and Arabic letter marks, and the soft hyphen. Also the Unicode TAG block
# U+E0000 to U+E007F: invisible, and one to one with ASCII ("ASCII smuggling"). And the
# variation selectors, which can carry hidden bytes after a visible character, except
# U+FE0E and U+FE0F, which choose the text or the colour style of a symbol.
_INVISIBLE_CHARS = (
    frozenset(
        "\u200b\u200c\u200d\u2060\u2061\u2062\u2063\u2064\ufeff"
        "\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
        "\u200e\u200f\u061c\u00ad"
    )
    | frozenset(map(chr, range(0xE0000, 0xE0080)))
    | frozenset(map(chr, range(0xFE00, 0xFE0E)))
    | frozenset(map(chr, range(0xE0100, 0xE01F0)))
)

# The flags of England, Scotland and Wales are the one legitimate use of TAG characters.
# Only these three pass: a run of fake flags could carry a smuggled sentence a few tag
# letters at a time.
_SUBDIVISION_FLAG_CODES = ("gbeng", "gbsct", "gbwls")
_SUBDIVISION_FLAGS = re.compile(
    "|".join(
        "\U0001f3f4" + "".join(chr(0xE0000 + ord(letter)) for letter in code) + "\U000e007f"
        for code in _SUBDIVISION_FLAG_CODES
    )
)


_COMPILED = [(re.compile(pattern, re.IGNORECASE), pattern_id) for pattern, pattern_id in _PATTERNS]
_WS_RUN = re.compile(r"\s{2,}")


def _collapse_ws(match: re.Match) -> str:
    return "\n" if "\n" in match.group() else " "


def scan_for_threats(content: str) -> list[str]:
    """The ids of the patterns that match ``content``, each once. An invisible character
    is reported as ``invisible_unicode_U+XXXX``."""
    # The scan reads invisible characters in the raw content, because NFKC can strip them.
    # The three subdivision flags are blanked first.
    raw_chars = set(_SUBDIVISION_FLAGS.sub(lambda match: " " * len(match[0]), content))
    findings = [f"invisible_unicode_U+{ord(char):04X}" for char in raw_chars & _INVISIBLE_CHARS]
    # NFKC folds full-width and compatibility variants (ｃａｔ → cat) against a homograph
    # bypass. It does not fold cross-script confusables (Cyrillic ``а``). Each run of
    # whitespace then collapses to one character, a newline when the run holds one, so the
    # bounded ``\s`` quantifiers see any long whitespace as one separator.
    folded = unicodedata.normalize("NFKC", content)
    normalised = _WS_RUN.sub(_collapse_ws, folded)
    # Masked before the collapse: a blank line between a negator and `forget` still breaks
    # the negation.
    masked = _WS_RUN.sub(
        _collapse_ws, _NEGATED_FORGET.sub(lambda match: match[1] + " " * 6, folded)
    )
    for compiled, pattern_id in _COMPILED:
        text = masked if pattern_id == "forget_rules" else normalised
        if pattern_id not in findings and compiled.search(text):
            findings.append(pattern_id)
    return findings
