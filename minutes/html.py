"""The text of agendas and minutes, which is HTML.

The meeting page edits each box (background notes, minutes, decision) in
a small what-you-see editor (static/js/rich-editor.js) that posts HTML, so
the committee can use headings, lists, links and tables, or paste a table
from Excel or Word. ``clean`` is what is stored: the HTML rebuilt with only
the tags on the allow-list (no pictures, scripts, styles or frames), so a
pasted Word document keeps its table and loses its styling.

Text that isn't HTML (typed without JavaScript, or written before the
editor) is read as Markdown, so a pipe table works there too.

``plain_text`` gives the words alone, for search snippets and the history.
"""

import html as html_lib
import re

import markdown as md_lib
from django.utils.html import escape
from django.utils.safestring import mark_safe

from core.richtext import richtext_problem
from core.templatetags.md import ALLOWED_TAGS, sanitize_html

# The site's allow-list, less pictures and the page-sized heading.
TAGS = ALLOWED_TAGS - {"img", "h1"}
MAX_HTML = 200_000  # characters in one box: a long table fits easily
HTML_START = re.compile(
    r"^\s*<(p|br|h[1-6]|ul|ol|li|table|thead|tbody|tr|blockquote|div|pre|hr|strong|b|em|i|u|a|span|s|del)\b",
    re.I,
)
BLOCK_END = re.compile(r"</(p|h[1-6]|li|tr|table|blockquote|pre|div|caption)\s*>|<br\s*/?>", re.I)
CELL_END = re.compile(r"</t[dh]\s*>", re.I)
TAG = re.compile(r"<[^>]*>")


def is_html(text):
    return bool(HTML_START.match(text or ""))


def _from_markdown(text):
    return sanitize_html(md_lib.markdown(
        escape(text), extensions=["tables", "sane_lists", "nl2br"], output_format="html",
    ), TAGS)


def problem(text):
    """Why a box's text can't be saved, or None."""
    if is_html(text):
        if len(text) > MAX_HTML:
            return f"it is too long ({len(text):,} characters; the limit is {MAX_HTML:,})"
        return None
    return richtext_problem(text)


def clean(text):
    """The HTML to store for what was posted: allow-listed HTML as it is,
    anything else read as Markdown. An empty box stays empty."""
    text = (text or "").strip()
    if not text:
        return ""
    cleaned = sanitize_html(text, TAGS) if is_html(text) else _from_markdown(text)
    return "" if not plain_text(cleaned) and "<table" not in cleaned else cleaned.strip()


def render(text):
    """Safe HTML to show."""
    text = text or ""
    if not text.strip():
        return mark_safe("")
    return mark_safe(sanitize_html(text, TAGS) if is_html(text) else _from_markdown(text))


def plain_text(text):
    """The words alone: a line for each paragraph, list item or table row,
    with " | " between cells."""
    text = text or ""
    if is_html(text):
        text = CELL_END.sub(" | ", text)
        text = BLOCK_END.sub("\n", text)
        text = html_lib.unescape(TAG.sub("", text))
    lines = [" ".join(line.split()).strip(" |") for line in text.splitlines()]
    return "\n".join(line for line in lines if line)
