"""Plain-text views of sanitized HTML, for snippets.

    {% load text_tags %}
    {{ update.body_html|as_text|truncatewords:30 }}

`striptags` alone removes the tags but keeps the entities, and auto-escaping
then escapes them again: "A & B" would show as "A &amp; B". `as_text` strips
the tags *and* decodes the entities, returning plain text that auto-escaping
escapes exactly once. The result is never marked safe (hard rule 6).
"""

import html

from django import template
from django.utils.html import strip_tags

register = template.Library()


@register.filter
def as_text(value):
    return html.unescape(strip_tags(value or ""))
