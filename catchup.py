"""Read a provider's catch-up tags and build catch-up URLs from them.

This file only works with text and dates. It does not use Dispatcharr.

Providers describe catch-up in a few ways, and all of them become one full URL
with placeholders for the time, called the template here:

  catchup="default" catchup-source="https://.../5.m3u8?utc={utc}"   used as it is
  catchup="append"  catchup-source="?utc={utc}"      added to the live URL
  catchup="shift", timeshift="7" or tvg-rec="7"      live URL + ?utc={utc}&lutc={lutc}

The placeholders are the ones Kodi's IPTV Simple client supports:
https://github.com/kodi-pvr/pvr.iptvsimple#catchup-format-specifiers
"""
import re
from collections import namedtuple
from datetime import timedelta
from urllib.parse import parse_qsl, urljoin, urlsplit

DEFAULT_DAYS = 5  # used when a provider gives no number of days, same as Kodi
OFF_VALUES = {"0", "false", "no", "none", "off", "disabled"}
UNSUPPORTED_TYPES = {"flussonic", "flussonic-hls", "flussonic-ts", "fs", "xc", "vod"}

START_NAMES = {"utc", "start"}
END_NAMES = {"utcend", "end"}
NOW_NAMES = {"lutc", "now", "timestamp"}
LENGTH_NAMES = {"duration", "offset"}
DATE_LETTERS = "YmdHMS"
PLACEHOLDER_RE = re.compile(r"\$?\{([A-Za-z][\w-]*)(?::([^{}]*))?\}")

LOGIN_PARAMETERS = {
    "username", "user", "login", "password", "pass", "pwd", "token", "auth",
    "key", "apikey", "api_key", "access_token", "signature", "sig",
}
# Xtream addresses: /live/<username>/<password>/<id> and /timeshift/<username>/<password>/...
LOGIN_PATH_RE = re.compile(r"^/(?:live/[^/]+/[^/]+/\d+(?:\.\w+)?$|timeshift/[^/]+/[^/]+/)")

Catchup = namedtuple("Catchup", "template days correction_hours")


class UnsupportedCatchup(Exception):
    """The provider has catch-up, but of a kind this plugin cannot build URLs for."""


def read_catchup(tags, live_url):
    """Return a Catchup for a stream's M3U tags, or None if it has no catch-up."""
    kind = tag(tags, "catchup", "catchup-type").lower()
    source = tag(tags, "catchup-source")
    old_style_days = to_int(tag(tags, "timeshift")) or to_int(tag(tags, "tvg-rec"))

    if kind in OFF_VALUES or not (kind or source or old_style_days):
        return None
    days = to_int(tag(tags, "catchup-days"))
    if days is None:
        days = old_style_days or DEFAULT_DAYS
    if days <= 0:
        return None
    if kind in UNSUPPORTED_TYPES:
        raise UnsupportedCatchup(kind)

    if kind == "shift" or not (kind or source):
        template = append_query(live_url, "?utc={utc}&lutc={lutc}")
    elif not source:
        raise UnsupportedCatchup("catchup-source is missing")
    elif source.lower().startswith(("http://", "https://")):
        template = source
    elif source.startswith(("?", "&")):
        template = append_query(live_url, source)
    elif kind == "append":
        template = live_url + source
    else:
        template = urljoin(live_url, source)

    check_template(template)
    return Catchup(template, days, to_float(tag(tags, "catchup-correction")))


def append_query(url, query):
    return url + ("&" if "?" in url else "?") + query[1:]


def check_template(template):
    if not template.lower().startswith(("http://", "https://")):
        raise UnsupportedCatchup("the address is not http or https")
    has_start = False
    for match in PLACEHOLDER_RE.finditer(template):
        name, argument = match.groups()
        if name in START_NAMES or name == "offset" or name in DATE_LETTERS:
            has_start = True
        elif name not in END_NAMES | NOW_NAMES | LENGTH_NAMES:
            raise UnsupportedCatchup(f"unknown placeholder {match[0]}")
        if name in LENGTH_NAMES and argument is not None and not to_int(argument):
            raise UnsupportedCatchup(f"unknown placeholder {match[0]}")
    if not has_start:
        raise UnsupportedCatchup("the address has no start time")


def build_url(catchup, start, minutes, now, local_zone):
    """Fill in the template. start and now are datetimes with a time zone."""
    start = (start - timedelta(hours=catchup.correction_hours)).astimezone(local_zone)
    end = start + timedelta(minutes=minutes)
    now = now.astimezone(local_zone)
    lengths = {"duration": minutes * 60, "offset": int((now - start).total_seconds())}

    def fill(match):
        name, argument = match.groups()
        if name in DATE_LETTERS:
            return start.strftime(f"%{name}")
        if name in lengths:
            return str(lengths[name] // int(argument or 1))
        moment = start if name in START_NAMES else end if name in END_NAMES else now
        if not argument:
            return str(int(moment.timestamp()))
        return "".join(moment.strftime(f"%{c}") if c in DATE_LETTERS else c for c in argument)

    # Kodi allows "|User-Agent=..." after a URL. A redirect cannot send that.
    return PLACEHOLDER_RE.sub(fill, catchup.template.split("|")[0])


def is_dash(url):
    """Is this a DASH (.mpd) address? DRM channels use these."""
    return urlsplit(url.split("|")[0]).path.lower().endswith(".mpd")


def contains_login(template, account_logins=()):
    """Does the address contain something that looks like a provider login?"""
    parts = urlsplit(template)
    words = set(re.split(r"[/?&=|]", template))
    parameters = {name.lower() for name, _ in parse_qsl(parts.query, keep_blank_values=True)}
    return bool(
        "@" in parts.netloc
        or parameters & LOGIN_PARAMETERS
        or LOGIN_PATH_RE.match(parts.path)
        or words & {login for login in account_logins if login}
    )


def tag(tags, *names):
    """Return the first tag that has a value, without characters that break an M3U line."""
    for name in names:
        value = tags.get(name)
        if value is not None:
            value = re.sub(r'["\r\n]', "", str(value)).strip()
            if value:
                return value
    return ""


def to_int(text):
    try:
        return int(text)
    except ValueError:
        return None


def to_float(text):
    try:
        return float(text)
    except ValueError:
        return 0.0
