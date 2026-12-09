import html
import json

from django import template
from django.urls import reverse
from django.utils.safestring import mark_safe

from inventory.asset_filters import split_header_url

try:
    import markdown as markdown_lib
except ImportError:  # pragma: no cover
    markdown_lib = None

register = template.Library()


@register.filter(name="render_markdown")
def render_markdown(value):
    text = (value or "").strip()
    if not text:
        return ""
    safe_source = html.escape(text)
    if markdown_lib is None:
        return mark_safe(safe_source.replace("\n", "<br>"))
    rendered = markdown_lib.markdown(
        safe_source,
        extensions=["extra", "sane_lists"],
        output_format="html5",
    )
    return mark_safe(rendered)


@register.filter(name="pretty_json")
def pretty_json(value):
    try:
        return json.dumps(value or {}, indent=2, ensure_ascii=False, sort_keys=True)
    except TypeError:
        return "{}"


@register.simple_tag(takes_context=True)
def on_asset_list(context):
    """True while rendering for the asset list page (the page itself or a row re-rendered by HTMX there).

    The asset table is also shown on other pages; only on the list can a click be answered
    with the re-rendered list region (#asset-browser) instead of a page load.
    """
    request = context.get("request")
    if request is None:
        return False
    list_path = reverse("inventory:asset-list")
    if request.path == list_path:
        return True
    return split_header_url(request.headers.get("HX-Current-URL", ""))[0] == list_path
