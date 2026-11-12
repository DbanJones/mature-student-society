"""The names of the site's own menu links.

Every built-in link in the header menus, the Menu page and the footer has
a key and a built-in name here. An admin can give any of them another
name on Admin → Content → Navigation; the new name is kept on
``SiteConfig.nav_labels`` under the same key, and clearing it brings the
built-in name back. Templates read the names as ``{{ nav_labels.key }}``
(see ``core.context_processors.navigation``); Python asks ``label(key)``.

The emoji beside a link belongs to the template, not the name. Pages an
admin adds themselves (``SitePage``) carry their own ``nav_label``.
"""

LABEL_MAX = 40

# (key, built-in name, where it shows — for the admin form)
NAV_LINKS = [
    ("calendar", "Event Calendar", "Top bar and footer"),
    ("guide_menu", "Guide", "Top bar: the Guide menu itself"),
    ("guide", "The Guide", "Guide menu"),
    ("contacts", "Who to contact", "Guide menu and footer"),
    ("colleges", "Colleges", "Guide menu"),
    ("departments", "Departments", "Guide menu"),
    ("about_menu", "About", "Top bar: the About menu itself"),
    ("about", "About MSS", "About menu"),
    ("ball", "Bridgemas Formal", "About menu, footer, and wherever the page is named"),
    ("wellbeing", "Wellbeing", "About menu and footer"),
    ("testimonials", "Testimonials", "About menu and footer"),
    ("polls", "Polls", "About menu"),
    ("policies", "Community policies", "About menu and footer"),
    ("groups", "Groups", "About menu and footer"),
    ("portal_menu", "Members portal", "Top bar: the members' menu itself"),
    ("formals", "Formal Exchange", "Members portal menu"),
    ("dashboard", "Dashboard", "Members portal menu"),
    ("members", "Members", "Members portal menu"),
    ("messages", "Messages", "Members portal menu"),
    ("surveys", "Surveys", "Members portal menu"),
    ("minutes", "Committee minutes", "Members portal menu"),
    ("invite", "Invite a member", "Members portal menu"),
    ("profile", "My profile", "Members portal menu"),
    ("guide_footer", "Mature Students Guide", "Footer"),
    ("terms", "Terms and conditions", "Footer and Menu page"),
    ("waitlist", "Join without a CRSid", "Footer"),
]
DEFAULTS = {key: default for key, default, _where in NAV_LINKS}


def _config(config):
    if config is None:
        from .models import SiteConfig

        config = SiteConfig.get()
    return config


def clean(value):
    """A typed name as it is stored: one line, trimmed, not too long."""
    return " ".join(str(value or "").split())[:LABEL_MAX]


def custom(key, config=None):
    """The admin's own name for a link, or "" while it has the built-in one."""
    stored = _config(config).nav_labels or {}
    return clean(stored.get(key, "")) if key in DEFAULTS else ""


def labels(config=None):
    """Every link's current name, by key."""
    stored = _config(config).nav_labels or {}
    return {key: clean(stored.get(key, "")) or default for key, default in DEFAULTS.items()}


def label(key, config=None):
    """One link's current name."""
    return custom(key, config) or DEFAULTS[key]


def title_for(key, fallback, config=None):
    """The name for something listed under its own title elsewhere (the
    Pages panel, the visibility form): the admin's name for the link if
    they gave one, else that list's own title."""
    return custom(key, config) or fallback
