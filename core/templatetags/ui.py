from django import template
from django.templatetags.static import static
from django.utils.html import format_html

register = template.Library()


@register.simple_tag
def icon(name, size=19):
    return format_html(
        '<svg aria-hidden="true" class="icon" width="{0}" height="{0}" viewBox="0 0 24 24">'
        '<use href="{1}#{2}"></use></svg>', size, static('img/icons.svg'), name,
    )


@register.filter
def percent(value):
    return f'{value:.0%}'


@register.filter
def words(value):
    return value.replace('_', ' ').capitalize()
