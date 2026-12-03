"""Where a request came from, the address emails should link to, and a
simple limit on how often something may happen."""

from django.conf import settings
from django.core.cache import cache


def client_ip(request):
    """The visitor's address. Behind the SRCF's Apache, REMOTE_ADDR is the
    proxy's own; Apache appends the address it saw to X-Forwarded-For, so
    the last entry is the one that can't be forged (anything before it was
    sent by the client)."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
    if forwarded:
        return forwarded.rsplit(",", 1)[-1].strip() or None
    return request.META.get("REMOTE_ADDR") or None


def absolute_url(request, path):
    """A full address for a link in an email. With DJANGO_SITE_URL set it is
    built from that, so a visitor's forged Host header can't bend it;
    otherwise from the request."""
    base = settings.SITE_URL
    return f"{base}{path}" if base else request.build_absolute_uri(path)


def allow(key, limit, seconds):
    """A simple counter in the cache: True while ``key`` has been used fewer
    than ``limit`` times in the last ``seconds``. Each gunicorn worker keeps
    its own cache, so the limit is per worker: enough to stop a flood."""
    cache.add(key, 0, seconds)
    try:
        return cache.incr(key) <= limit
    except ValueError:  # the window ended between the two calls
        cache.set(key, 1, seconds)
        return True
