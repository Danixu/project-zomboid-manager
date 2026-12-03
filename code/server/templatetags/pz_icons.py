"""Small templatetag for the app's inline SVG icons."""

from django import template

register = template.Library()


@register.inclusion_tag('server/_icon.html')
def icon(name):
    """Render one inline SVG from the shared stroke-icon set."""
    return {'name': name}
