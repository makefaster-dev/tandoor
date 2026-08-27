import json
import os
import re
from gettext import gettext as _

import bleach
import markdown as md
from django import template
from django.db.models import Avg
from django.templatetags.static import static
from django.urls import NoReverseMatch, reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django_scopes import ScopeError
from markdown.extensions.tables import TableExtension
from rest_framework.authtoken.models import Token

from cookbook.helper.mdx_attributes import MarkdownFormatExtension
from cookbook.helper.mdx_urlize import UrlizeExtension
from cookbook.models import get_model_name
from recipes import settings
from recipes.settings import PLUGINS

register = template.Library()


@register.filter()
def get_class_name(value):
    return value.__class__.__name__


@register.filter()
def get_class(value):
    return value.__class__


@register.simple_tag
def class_name(value):
    return value.__class__.__name__


@register.simple_tag
def delete_url(model, pk):
    try:
        return reverse(f'delete_{get_model_name(model)}', args=[pk])
    except NoReverseMatch:
        return None


@register.filter()
def markdown(value):
    tags = {
        "h1", "h2", "h3", "h4", "h5", "h6",
        "b", "i", "strong", "em", "tt",
        "p", "br",
        "span", "div", "blockquote", "code", "pre", "hr",
        "ul", "ol", "li", "dd", "dt",
        "img",
        "a",
        "sub", "sup",
        'pre', 'table', 'td', 'tr', 'th', 'tbody', 'style', 'thead'
    }
    parsed_md = md.markdown(
        value,
        extensions=[
            'markdown.extensions.fenced_code', TableExtension(),
            UrlizeExtension(), MarkdownFormatExtension()
        ]
    )
    markdown_attrs = {
        "*": ["id", "class"],
        "img": ["src", "alt", "title"],
        "a": ["href", "alt", "title"],
    }

    parsed_md = parsed_md[3:]  # remove outer paragraph
    parsed_md = parsed_md[:len(parsed_md) - 4]
    return bleach.clean(parsed_md, tags, markdown_attrs)


@register.simple_tag
def recipe_rating(recipe, user):
    if not user.is_authenticated:
        return ''
    rating = recipe.cooklog_set \
        .filter(created_by=user, rating__gt=0) \
        .aggregate(Avg('rating'))
    if rating['rating__avg']:

        rating_stars = '<span style="display: inline-block;">'
        for i in range(int(rating['rating__avg'])):
            rating_stars = rating_stars + '<i class="fas fa-star fa-xs"></i>'

        if rating['rating__avg'] % 1 >= 0.5:
            rating_stars = rating_stars + '<i class="fas fa-star-half-alt fa-xs"></i>'

        rating_stars += '</span>'

        return rating_stars
    else:
        return ''


@register.simple_tag
def recipe_last(recipe, user):
    if not user.is_authenticated:
        return ''
    last = recipe.cooklog_set.filter(created_by=user).last()
    if last:
        return last.created_at
    else:
        return ''


@register.simple_tag
def page_help(page_name):
    help_pages = {
        'edit_storage': 'https://docs.tandoor.dev/features/external_recipes/',
        'list_connector_config': 'https://docs.tandoor.dev/features/connectors/',
        'new_connector_config': 'https://docs.tandoor.dev/features/connectors/',
        'edit_connector_config': 'https://docs.tandoor.dev/features/connectors/',
        'view_shopping': 'https://docs.tandoor.dev/features/shopping/',
        'view_import': 'https://docs.tandoor.dev/features/import_export/',
        'data_import_url': 'https://docs.tandoor.dev/features/import_export/',
        'view_export': 'https://docs.tandoor.dev/features/import_export/',
        'list_automation': 'https://docs.tandoor.dev/features/automation/',
    }

    link = help_pages.get(page_name, '')

    if link != '':
        return f'<li class="nav-item"><a class="nav-link" target="_blank" rel="nofollow noreferrer" href="{link}"><i class="far fa-question-circle"></i>&zwnj;<span class="d-lg-none"> {_("Help")}</span></a></li>'
    else:
        return None


@register.simple_tag
def message_of_the_day(request):
    try:
        if request.space.message:
            return request.space.message
    except (AttributeError, KeyError, ValueError):
        pass


@register.simple_tag
def is_debug():
    return settings.DEBUG


@register.simple_tag()
def markdown_link():
    return f"{_('You can use markdown to format this field. See the ')}<a target='_blank' href='{reverse('docs_markdown')}'>{_('docs here')}</a>"


@register.simple_tag
def plugin_dropdown_nav_templates():
    templates = []
    for p in PLUGINS:
        if p['nav_dropdown']:
            templates.append(p['nav_dropdown'])
    return templates


@register.simple_tag
def plugin_main_nav_templates():
    templates = []
    for p in PLUGINS:
        if p['nav_main']:
            templates.append(p['nav_main'])
    return templates


@register.simple_tag
def bookmarklet(request):
    if request.is_secure():
        protocol = "https://"
    else:
        protocol = "http://"
    server = protocol + request.get_host()
    prefix = settings.JS_REVERSE_SCRIPT_PREFIX
    # TODO is it safe to store the token in clear text in a bookmark?
    if (api_token := Token.objects.filter(user=request.user).first()) is None:
        api_token = Token.objects.create(user=request.user)

    bookmark = "<a href='javascript: \
    (function(){ \
        if(window.bookmarkletTandoor!==undefined){ \
            bookmarkletTandoor(); \
        } else { \
            localStorage.setItem('importURL', '" + server + reverse('api:bookmarkletimport-list') + "'); \
            localStorage.setItem('redirectURL', '" + server + reverse('data_import_url') + "'); \
            localStorage.setItem('token', '" + api_token.__str__() + "'); \
            document.body.appendChild(document.createElement(\'script\')).src=\'" \
               + server + prefix + static('js/bookmarklet_v3.js') + "? \
            r=\'+Math.floor(Math.random()*999999999);}})();'>Test</a>"
    return re.sub(r"[\n\t]*", "", bookmark)


# stylesheets up to this size are inlined into the document instead of linked,
# saving render-blocking round trips on the first paint
VITE_INLINE_CSS_MAX_BYTES = 32 * 1024

_vite_asset_cache = {}


def _vite_entry_html(entry):
    """
    Build the html for a vite entry: small css inlined, large css linked,
    followed by the module script tag. Cached per manifest mtime.
    """
    manifest_path = settings.DJANGO_VITE['default']['manifest_path']
    mtime = os.path.getmtime(manifest_path)
    cache_key = (entry, mtime)
    if cache_key in _vite_asset_cache:
        return _vite_asset_cache[cache_key]

    with open(manifest_path) as f:
        manifest = json.load(f)

    css_files = []
    seen = set()

    def walk(key):
        if key in seen or key not in manifest:
            return
        seen.add(key)
        chunk = manifest[key]
        for css in chunk.get('css', []):
            if css not in css_files:
                css_files.append(css)
        for imported in chunk.get('imports', []):
            walk(imported)

    walk(entry)

    parts = []
    assets_dir = os.path.dirname(manifest_path)
    for css in css_files:
        css_path = os.path.join(assets_dir, css)
        try:
            size = os.path.getsize(css_path)
        except OSError:
            size = None
        if size is not None and size <= VITE_INLINE_CSS_MAX_BYTES:
            with open(css_path, encoding='utf-8') as f:
                content = f.read()
            # relative url() references would break when inlined; keep those linked
            if 'url(' not in content:
                parts.append(f'<style>{content}</style>')
                continue
        parts.append(f'<link rel="stylesheet" href="{escape(static("vue3/" + css))}">')

    entry_file = manifest[entry]['file']
    parts.append(f'<script type="module" crossorigin src="{escape(static("vue3/" + entry_file))}"></script>')

    html = mark_safe('\n'.join(parts))
    _vite_asset_cache.clear()
    _vite_asset_cache[cache_key] = html
    return html


@register.simple_tag
def vite_asset_inline_css(entry):
    """
    Like django-vite's vite_asset, but inlines small render-blocking
    stylesheets directly into the document. Falls back to vite_asset in dev
    mode where assets come from the vite dev server.
    """
    if settings.DJANGO_VITE['default'].get('dev_mode'):
        from django_vite.templatetags.django_vite import vite_asset
        return vite_asset(entry)
    return _vite_entry_html(entry)


@register.simple_tag
def spa_boot_data(request):
    """
    The API payloads the SPA needs before it can render anything, embedded in
    the served document so the client skips those blocking round trips on boot.
    Shapes mirror the corresponding REST endpoints exactly.
    """
    if not request.user.is_authenticated or not getattr(request, 'space', None):
        return None
    try:
        from django_scopes import scopes_disabled

        from cookbook.models import Space, UserSpace
        from cookbook.serializer import SpaceSerializer, UserPreferenceSerializer, UserSpaceSerializer
        from cookbook.views.api import ServerSettingsViewSet

        ctx = {'request': request}
        with scopes_disabled():
            user_spaces = UserSpace.objects.filter(user=request.user)
            spaces = Space.objects.filter(id__in=user_spaces.values_list('space_id', flat=True))
            return {
                'user_preference': [UserPreferenceSerializer(request.user.userpreference, context=ctx).data],
                'server_settings': ServerSettingsViewSet().current(request).data,
                'space_current': SpaceSerializer(request.space, context=ctx).data,
                'user_space_all_personal': UserSpaceSerializer(user_spaces, many=True, context=ctx).data,
                'space_list': SpaceSerializer(spaces, many=True, context=ctx).data,
            }
    except Exception:
        # boot data is an optimization only — the SPA falls back to fetching
        return None


@register.simple_tag
def user_prefs(request):
    from cookbook.serializer import \
        UserPreferenceSerializer  # putting it with imports caused circular execution
    try:
        return UserPreferenceSerializer(request.user.userpreference, context={'request': request}).data
    except AttributeError:
        pass
    except ScopeError:  # there are pages without an active space that still need to load but don't require prefs
        pass
