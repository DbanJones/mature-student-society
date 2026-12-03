from django import template

from minutes import html

register = template.Library()


@register.filter(name="minutes_html")
def minutes_html(text):
    """An agenda or minutes box as safe HTML (see minutes/html.py)."""
    return html.render(text)
