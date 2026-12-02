"""Form widgets shared across apps."""

from django import forms
from django.urls import reverse_lazy


class MarkdownTextarea(forms.Textarea):
    """A textarea that static/js/editor.js upgrades to the EasyMDE editor.

    Still a plain <textarea> without JS. Pages that use it must include
    partials/_editor_assets.html in their `extra_head` block.
    """

    def __init__(self, attrs=None):
        base = {
            "rows": 8,
            "data-markdown-editor": "",
            "data-preview-url": reverse_lazy("tasks:markdown_preview"),
        }
        super().__init__({**base, **(attrs or {})})
