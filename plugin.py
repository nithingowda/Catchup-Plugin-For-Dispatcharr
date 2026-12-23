"""Add catch-up to Dispatcharr's M3U links and XC login.

Dispatcharr supports catch-up for Xtream providers, but not in /output/m3u. For
M3U providers it saves the catch-up tags with each stream and does not use them.
This plugin fills both gaps:

  /output/m3u     a catch-up address for each channel that has recordings
  get.php         the same, for M3U providers
  XC login        tv_archive in the channel list and has_archive in the guide,
                  for M3U providers

Every catch-up address points to Dispatcharr (/streaming/timeshift.php), so no
provider address is in a playlist. When it is opened, Dispatcharr's own catch-up
plays channels from Xtream providers, through its proxy. For M3U providers this
plugin sends the player to the provider's catch-up address.

Dispatcharr has no official hooks for these, so the plugin wraps five of its
functions (see HOOKS at the bottom). Nothing is written to the database. If the
plugin is stopped or disabled, or something goes wrong, players get
Dispatcharr's normal output.
"""
import json
import logging
import os
import re
import zlib
from datetime import datetime, timedelta, timezone
from functools import wraps
from types import SimpleNamespace
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from .catchup import (
    UnsupportedCatchup,
    build_url,
    contains_login,
    is_dash,
    read_catchup,
    tag,
)

logger = logging.getLogger(__name__)

PLUGIN_DIR = os.path.dirname(os.path.abspath(__file__))
PLUGIN_KEY = os.path.basename(PLUGIN_DIR).replace(" ", "_").lower()
STOPPED_FILE = "stopped"
MAX_CHANNEL_NAMES = 5  # channels to name in a message

# /output/m3u has no login, but a catch-up address needs one. The plugin uses this
# username with the channel's uuid as password. The uuid is already in the
# channel's live URL in that playlist, so this gives no extra access.
PLAIN_LINK_USERNAME = "m3u-catchup"

CATCHUP_TAGS = (
    "catchup", "catchup-type", "catchup-days", "catchup-source",
    "catchup-correction", "timeshift", "tvg-rec",
)
# Other tags to copy to the M3U links. Not here: the ones Dispatcharr writes
# itself (name, logo, number, group, tvg-id), and tvg-shift, which would move
# the times of Dispatcharr's own guide.
DETAIL_TAGS = (
    "tvg-language", "tvg-country", "tvg-type", "tvg-genre", "tvg-resolution",
    "audio-track", "aspect-ratio", "parent-code", "provider", "provider-type",
    "provider-countries", "provider-languages",
)

# Dispatcharr's own channel URLs, without the scheme and host:
#   /proxy/ts/stream/<channel uuid>             from /output/m3u
#   /live/<username>/<password>/<channel id>    from get.php
CHANNEL_PATH_RE = re.compile(
    r"^/(?:proxy/ts/stream/(?P<uuid>[0-9a-f-]{36})|live/[^/]+/[^/]+/(?P<id>\d+))(?:\?|$)"
)

SKIPPED_MESSAGES = {
    "profile": (
        "DRM catch-up skipped: not on Redirect",
        "DRM only works when the player opens the provider directly. To fix this, edit each of "
        "these channels on the Channels page and change its Stream Profile to Redirect.",
    ),
    "order": (
        "DRM catch-up skipped: DRM stream is not first",
        "A player cannot switch between DRM and normal streams for catch-up. To use it, move "
        "the DRM stream to the top of each of these channels and set the channel's Stream "
        "Profile to Redirect.",
    ),
    "login": (
        "Catch-up skipped: address contains a provider login",
        "Catch-up would show the login to the player, and these channels keep it hidden for "
        "live TV. If that is fine for you, change their Stream Profile to Redirect.",
    ),
    "type": (
        "Catch-up skipped: unsupported type",
        "The provider uses a kind of catch-up that this plugin does not support. "
        "Live TV is not affected.",
    ),
}


# --- Plugins page ------------------------------------------------------------


class Plugin:
    def __init__(self):
        with open(os.path.join(PLUGIN_DIR, "plugin.json"), encoding="utf-8") as file:
            manifest = json.load(file)
        self.name = manifest["name"]
        self.version = manifest["version"]
        self.description = manifest["description"]
        self.author = manifest["author"]
        self.fields = manifest["fields"]
        self.all_actions = manifest["actions"]
        self.actions = self.all_actions

        # Dispatcharr creates this object in every web and Celery worker, at
        # startup and after the plugin is enabled or updated.
        install_hooks()

    def get_fields(self, context):
        """Show the current state, and only the button that applies (Run or Stop).

        Dispatcharr calls this just before it reads self.actions.
        """
        if is_stopped(context["data_dir"]):
            status = "Stopped. Players get Dispatcharr's normal output. Press Run to start."
            messages = []
            hidden_button = "stop_hook"
        else:
            status, messages = running_status()
            hidden_button = "run_hook"
        self.actions = [a for a in self.all_actions if a["id"] != hidden_button]
        return [info_field("status", "Status", status), *messages, *self.fields]

    def run(self, action, params, context):
        stopped_file = os.path.join(context["data_dir"], STOPPED_FILE)
        if action == "run_hook":
            if os.path.exists(stopped_file):
                os.remove(stopped_file)
        elif action == "stop_hook":
            with open(stopped_file, "w", encoding="utf-8"):
                pass  # the file only needs to exist
        elif action != "check_channels":
            return {"status": "error", "message": f"Unknown action: {action}"}

        if is_stopped(context["data_dir"]):
            message = "Stopped. Players get Dispatcharr's normal output until you press Run."
        else:
            message, messages = running_status()
            if messages:
                message += " See the messages on the plugin's page."
        # Ask Dispatcharr to show the new status and button.
        return {"status": "ok", "message": message, "_dispatcharr": {"refresh": "plugin"}}

    def stop(self, context):
        # Dispatcharr calls this when the plugin is disabled, deleted or reloaded.
        # It is not the Stop button. Other workers stop at once too, because
        # every hook checks whether the plugin is enabled.
        disconnect_hooks()


def running_status():
    """Return the Status text and a list of message fields.

    Field text cannot have its own color, so a warning sign marks the warnings.
    """
    try:
        channels = find_channels()
        history_warning = guide_history_warning(channels)
    except Exception:
        logger.exception("Catch-up for Dispatcharr: could not check the channels")
        return "Running.", []

    with_catchup = [c for c in channels if c.catchup or c.native_days]
    dash = [c for c in with_catchup if c.is_dash]
    status = (
        f"Running. Channels with catch-up: {len(with_catchup)} of {len(channels)} in the "
        f"M3U links, {len(with_catchup) - len(dash)} with an XC login."
    )
    if dash:
        status += f" DRM (.mpd) channels, which only work in the M3U links: {len(dash)}."

    messages = []
    for reason, (title, how_to_fix) in SKIPPED_MESSAGES.items():
        skipped = [c for c in channels if c.skipped == reason]
        if skipped:
            messages.append(warning_field(reason, f"{title}: {describe(skipped)}", how_to_fix))
    if history_warning:
        messages.append(history_warning)
    without = [c for c in channels if c not in with_catchup and not c.skipped]
    if without:
        messages.append(
            info_field(
                "no_recordings",
                f"No recordings at the provider: {describe(without)}",
                "Catch-up plays the provider's recordings, and the streams in these channels "
                "have none. To get catch-up, add a stream from a provider that has it. "
                "A stream without DRM can go below the current one, and live TV stays as it is. "
                "A DRM stream must be first, with the Stream Profile set to Redirect.",
            )
        )
    return status, messages


def guide_history_warning(channels):
    """Players start catch-up from past programmes, so the guide must include them."""
    from apps.channels.utils import is_catchup_enabled
    from core.models import CoreSettings

    if not is_catchup_enabled():
        return warning_field(
            "catchup_off",
            "Catch-up is turned off in Dispatcharr",
            "Turn on Enable Catchup in Settings > System Settings, or no channel will have catch-up.",
        )
    # Dispatcharr keeps the history of channels with its own catch-up by itself.
    days_to_keep = max((c.catchup.days for c in channels if c.catchup), default=0)
    days_needed = max((c.native_days for c in channels), default=0)
    days_needed = max(days_needed, days_to_keep)
    policy = CoreSettings.get_epg_history_policy()
    if policy.min_days >= days_to_keep and policy.default_prev_days >= days_needed:
        return None
    return warning_field(
        "history",
        "The guide has too few past days for catch-up",
        f"In Settings > EPG Settings, set both Minimum guide history and Default days back to "
        f"{days_needed}. Dispatcharr then keeps past programmes as they end, so the guide "
        f"fills up over the next {days_needed} days.",
    )


def describe(channels):
    names = ", ".join(c.name for c in channels[:MAX_CHANNEL_NAMES])
    more = len(channels) - MAX_CHANNEL_NAMES
    return f"{len(channels)} ({names}{f' and {more} more' if more > 0 else ''})"


def info_field(field_id, label, text):
    return {"id": field_id, "label": label, "type": "info", "description": text}


def warning_field(field_id, label, text):
    return info_field(field_id, f"\u26a0\ufe0f {label}", text)


def is_stopped(data_dir):
    return os.path.exists(os.path.join(data_dir, STOPPED_FILE))


def is_running():
    """Checked on every request, so Stop and disable work in all workers at once."""
    from apps.plugins.loader import PluginManager
    from apps.plugins.models import PluginConfig

    if not PluginConfig.objects.filter(key=PLUGIN_KEY, enabled=True).exists():
        return False
    plugin = PluginManager.get().get_plugin(PLUGIN_KEY)
    return plugin is not None and not is_stopped(plugin.data_dir)


# --- Find the channels that have catch-up ------------------------------------


class ChannelInfo:
    def __init__(self, first_row):
        self.id = first_row["channel_id"]
        self.uuid = str(first_row["channel__uuid"])
        self.name = first_row["channel__override__name"] or first_row["channel__name"]
        self.live_url = first_row["stream__url"] or ""  # the stream that plays first
        self.live_tags = tags_of(first_row)
        self.catchup = None     # set when this plugin adds catch-up
        self.is_dash = False
        self.native_days = 0    # days of Dispatcharr's own catch-up
        self.skipped = None     # key in SKIPPED_MESSAGES


def find_channels(user=None, **channel_filter):
    """Return a ChannelInfo for each channel this user can play."""
    rows_by_channel = {}
    for row in read_stream_rows(user, channel_filter):
        rows_by_channel.setdefault(row["channel_id"], []).append(row)
    redirect_ids, default_profile_id = read_stream_profiles()

    channels = []
    for rows in rows_by_channel.values():
        channel = ChannelInfo(rows[0])
        profile_id = (
            rows[0]["channel__override__stream_profile_id"]
            or rows[0]["channel__stream_profile_id"]
            or default_profile_id
        )
        add_catchup(channel, rows, is_redirect=profile_id in redirect_ids)
        channels.append(channel)
    return channels


def find_channel(user, channel_id):
    return next(iter(find_channels(user, channel_id=channel_id)), None)


def read_stream_rows(user, channel_filter):
    """Read the streams a user can play, in the order Dispatcharr tries them."""
    from apps.channels.models import ChannelStream
    from apps.m3u.models import M3UAccountProfile
    from apps.m3u.utils import get_allowed_m3u_profiles

    allowed_profiles = get_allowed_m3u_profiles(user) if user else None
    if allowed_profiles is not None:
        accounts = [account for account, profiles in allowed_profiles.items() if profiles]
    else:
        accounts = M3UAccountProfile.objects.filter(
            is_active=True, is_default=True, m3u_account__is_active=True
        ).values("m3u_account_id")
    return (
        ChannelStream.objects.filter(stream__m3u_account_id__in=accounts, **channel_filter)
        .exclude(channel__hidden_from_output=True)
        .order_by("channel__channel_number", "channel_id", "order", "id")
        .values(
            "channel_id",
            "channel__uuid",
            "channel__name",
            "channel__override__name",
            "channel__stream_profile_id",
            "channel__override__stream_profile_id",
            "stream__url",
            "stream__is_catchup",
            "stream__catchup_days",
            "stream__custom_properties",
            "stream__m3u_account__account_type",
            "stream__m3u_account__username",
            "stream__m3u_account__password",
        )
    )


def read_stream_profiles():
    from core.models import CoreSettings, StreamProfile

    redirect_ids = {p.id for p in StreamProfile.objects.all() if p.is_redirect()}
    return redirect_ids, CoreSettings.get_default_stream_profile_id()


def is_xtream(row):
    from apps.m3u.models import M3UAccount

    return row["stream__m3u_account__account_type"] == M3UAccount.Types.XC


def tags_of(row):
    tags = row["stream__custom_properties"]
    return tags if isinstance(tags, dict) and not is_xtream(row) else {}


def add_catchup(channel, rows, is_redirect):
    """Use the first stream with catch-up, or note why the channel is skipped."""
    live_is_dash = is_dash(channel.live_url)
    native_days = [
        row["stream__catchup_days"] for row in rows if is_xtream(row) and row["stream__is_catchup"]
    ]
    if native_days:
        channel.native_days = 0 if live_is_dash else max(native_days)
        return  # Dispatcharr's own catch-up plays this channel

    for row in rows:
        url = row["stream__url"] or ""
        try:
            catchup = read_catchup(tags_of(row), url)
        except UnsupportedCatchup:
            channel.skipped = channel.skipped or "type"
            continue
        if catchup is None:
            continue
        stream_is_dash = is_dash(url) or is_dash(catchup.template)
        # A player uses the DRM keys of the live stream for catch-up as well, so
        # with DRM both must come from the same stream.
        if row is not rows[0] and (live_is_dash or stream_is_dash):
            channel.skipped = channel.skipped or "order"
            continue
        if not is_redirect:
            if stream_is_dash:
                channel.skipped = "profile"
                continue
            logins = (row["stream__m3u_account__username"], row["stream__m3u_account__password"])
            if contains_login(catchup.template, logins):
                channel.skipped = "login"
                continue
        channel.skipped = None
        channel.catchup = catchup
        channel.is_dash = stream_is_dash
        return


# --- M3U links ---------------------------------------------------------------


def generate_m3u(original, request, profile_name=None, user=None):
    response = original(request, profile_name, user)
    try:
        if response.status_code == 200 and is_running():
            add_tags_to_response(response, request, user)
    except Exception:
        logger.exception("Catch-up for Dispatcharr: returning the playlist unchanged")
    return response


def add_tags_to_response(response, request, user):
    from apps.channels.utils import is_catchup_enabled
    from core.utils import build_absolute_uri_with_port

    playlist = response.content.decode("utf-8")
    response.content = add_tags(
        playlist,
        find_channels(user),
        server_url=build_absolute_uri_with_port(request, ""),
        xc_login=urlencode(
            {
                "username": request.GET.get("username", ""),
                "password": request.GET.get("password", ""),
            }
        ),
        catchup_allowed=is_catchup_enabled(user=user),
    )


def add_tags(playlist, channels, server_url, xc_login, catchup_allowed):
    """Return the playlist with the extra tags in each channel's #EXTINF line."""
    by_id = {str(channel.id): channel for channel in channels}
    by_uuid = {channel.uuid: channel for channel in channels}
    by_live_url = {channel.live_url: channel for channel in channels}
    lines = playlist.split("\n")
    extinf_index = None
    for index, line in enumerate(lines):
        if line.startswith("#EXTINF"):
            extinf_index = index
            continue
        if not line or line.startswith("#") or extinf_index is None:
            continue

        path = line[len(server_url):] if line.startswith(f"{server_url}/") else ""
        match = CHANNEL_PATH_RE.match(path)
        if match and match["uuid"]:
            channel = by_uuid.get(match["uuid"])
            tags = plain_link_tags(channel, server_url)
        elif match:
            channel = by_id.get(match["id"])
            tags = get_php_tags(channel, server_url, xc_login)
        else:
            # direct=true: the player gets the provider's live URL, so the
            # provider's own tags work unchanged.
            channel = by_live_url.get(line)
            tags = {n: tag(channel.live_tags, n) for n in CATCHUP_TAGS} if channel else {}

        if channel:
            if not catchup_allowed or ' catchup="' in lines[extinf_index]:
                tags = {}
            details = {name: tag(channel.live_tags, name) for name in DETAIL_TAGS}
            lines[extinf_index] = insert_tags(lines[extinf_index], {**details, **tags})
        extinf_index = None
    return "\n".join(lines)


def plain_link_tags(channel, server_url):
    if not channel:
        return {}
    login = urlencode({"username": PLAIN_LINK_USERNAME, "password": channel.uuid})
    days = channel.catchup.days if channel.catchup else channel.native_days
    return catchup_tags(channel, days, server_url, login) if days else {}


def get_php_tags(channel, server_url, xc_login):
    # Dispatcharr adds its own catch-up here itself.
    if not channel or not channel.catchup:
        return {}
    return catchup_tags(channel, channel.catchup.days, server_url, xc_login)


def catchup_tags(channel, days, server_url, login):
    """The same tags as Dispatcharr writes for Xtream providers in get.php."""
    return {
        "catchup": "default",
        "catchup-days": days,
        "catchup-source": (
            f"{server_url}/streaming/timeshift.php?{login}&stream={channel.id}"
            "&utc={utc}&duration={duration:60}"
        ),
    }


def insert_tags(extinf, tags):
    """Add tags before group-title, except empty ones and ones already there."""
    text = "".join(
        f'{name}="{value}" '
        for name, value in tags.items()
        if value and f' {name}="' not in extinf
    )
    return extinf.replace(' group-title="', f' {text}group-title="', 1)


# --- XC login ----------------------------------------------------------------


def xc_live_streams_setup(original, request, user, category_id):
    result = original(request, user, category_id)
    try:
        if is_running():
            found = {channel.id: channel for channel in find_channels(user)}
            # These channel objects only exist for this response and are not
            # saved. Dispatcharr turns the two values into tv_archive and
            # tv_archive_duration, if the user may use catch-up.
            for channel in result[0]:
                info = found.get(channel.id)
                if info and info.catchup and not info.is_dash:
                    channel.is_catchup = True
                    channel.catchup_days = info.catchup.days
    except Exception:
        logger.exception("Catch-up for Dispatcharr: returning the channel list unchanged")
    return result


def xc_get_epg(original, request, user, short=False):
    guide = original(request, user, short)
    try:
        if is_running():
            mark_past_programmes(guide, request, user)
    except Exception:
        logger.exception("Catch-up for Dispatcharr: returning the guide unchanged")
    return guide


def mark_past_programmes(guide, request, user):
    from apps.channels.utils import is_catchup_enabled

    channel = find_channel(user, int(request.GET["stream_id"]))
    if not channel or not channel.catchup or channel.is_dash or not is_catchup_enabled(user=user):
        return
    now = datetime.now(timezone.utc)
    oldest = now - timedelta(days=channel.catchup.days)
    for programme in guide["epg_listings"]:
        if oldest.timestamp() < int(programme["stop_timestamp"]) < now.timestamp():
            programme["has_archive"] = 1


# --- Playing catch-up --------------------------------------------------------


def open_catchup_address(
    original, request, username, password, timestamp, channel_id, client_duration_hint=None
):
    """Accept the catch-up addresses from /output/m3u, which have no Dispatcharr login."""
    if username != PLAIN_LINK_USERNAME:
        return original(
            request, username, password, timestamp, channel_id,
            client_duration_hint=client_duration_hint,
        )

    from django.http import Http404, HttpResponseForbidden

    from apps.channels.models import Channel
    from apps.timeshift import views
    from dispatcharr.utils import network_access_allowed

    # Dispatcharr's own check would count these as wrong passwords and could lock
    # out the player, so they are answered here, also when the plugin is stopped.
    if not network_access_allowed(request, "STREAMS"):
        return HttpResponseForbidden("Forbidden")
    channel = None
    if is_running() and channel_id.isdecimal():
        channel = Channel.objects.filter(id=int(channel_id), hidden_from_output=False).first()
    if channel is None or str(channel.uuid) != password:
        raise Http404("Channel not found")
    return views._serve_catchup(
        request, plain_link_viewer(request), channel, timestamp,
        client_duration_hint=client_duration_hint,
    )


def plain_link_viewer(request):
    """Stand in for the user that Dispatcharr's catch-up expects.

    Dispatcharr keeps one catch-up position per user and channel. Each player gets
    its own number, so two players do not stop each other. It is negative, so it is
    never the id of a real user.
    """
    from dispatcharr.utils import get_client_ip

    player = f"{get_client_ip(request)} {request.META.get('HTTP_USER_AGENT', '')}"
    return SimpleNamespace(
        id=-1 - zlib.crc32(player.encode()),
        username=PLAIN_LINK_USERNAME,
        user_level=0,
        stream_limit=0,
        custom_properties={},
    )


def serve_catchup(original, request, user, channel, timestamp, client_duration_hint=None):
    """Runs after the login and channel access have been checked."""
    url = None
    try:
        if is_running():
            url = provider_catchup_url(user, channel, timestamp, client_duration_hint)
    except Exception:
        logger.exception("Catch-up for Dispatcharr: could not build the catch-up address")
    if url is None:
        if user.username == PLAIN_LINK_USERNAME:
            timestamp = xtream_time(timestamp)
        return original(
            request, user, channel, timestamp, client_duration_hint=client_duration_hint
        )

    from django.db import close_old_connections
    from django.http import HttpResponseRedirect

    logger.info("Catch-up for Dispatcharr: redirecting to the provider for %s", channel.name)
    close_old_connections()
    return HttpResponseRedirect(url)


def xtream_time(timestamp):
    """Write the start time as Xtream providers expect it.

    With the Redirect profile, Dispatcharr can pass on the time as the player sent
    it. That is a number of seconds here, which not every provider accepts.
    """
    from apps.timeshift.helpers import parse_catchup_timestamp

    start = parse_catchup_timestamp(timestamp)
    return start.strftime("%Y-%m-%d:%H-%M") if start else timestamp


def provider_catchup_url(user, channel, timestamp, client_duration_hint):
    from apps.channels.utils import is_catchup_enabled
    from apps.timeshift.helpers import parse_catchup_timestamp, resolve_catchup_duration
    from core.models import CoreSettings

    start = parse_catchup_timestamp(timestamp)
    if start is None or not is_catchup_enabled(user=user):
        return None  # Dispatcharr answers with the right error
    info = find_channel(user, channel.id)
    if info is None or info.catchup is None:
        return None
    return build_url(
        info.catchup,
        start=start.replace(tzinfo=timezone.utc),
        minutes=resolve_catchup_duration(channel, timestamp, client_hint=client_duration_hint),
        now=datetime.now(timezone.utc),
        local_zone=ZoneInfo(CoreSettings.get_system_time_zone()),
    )


# --- Hooks -------------------------------------------------------------------

# Dispatcharr's function: what this plugin runs in its place.
HOOKS = {
    ("apps.output.views", "generate_m3u"): generate_m3u,
    ("apps.output.views", "_xc_live_streams_setup"): xc_live_streams_setup,
    ("apps.output.views", "xc_get_epg"): xc_get_epg,
    ("apps.timeshift.views", "_timeshift_proxy_impl"): open_catchup_address,
    ("apps.timeshift.views", "_serve_catchup"): serve_catchup,
}
WRAPPERS_ATTRIBUTE = "_catchup_for_dispatcharr_wrappers"


def install_hooks():
    """Connect this version of the plugin to Dispatcharr's functions.

    Other plugins, such as Kodi DRM Passthrough, wrap generate_m3u too. Taking a
    wrapper out again could remove theirs, so each wrapper is added once and
    stays until Dispatcharr restarts. Reloading or disabling the plugin only
    changes what the wrapper calls.
    """
    from importlib import import_module

    for (module_name, function_name), handler in HOOKS.items():
        module = import_module(module_name)
        wrappers = module.__dict__.setdefault(WRAPPERS_ATTRIBUTE, {})
        current = getattr(module, function_name)
        wrapper = wrappers.get(function_name)
        if wrapper is None or not is_wrapped_by(current, wrapper):
            wrapper = make_wrapper(current)
            wrappers[function_name] = wrapper
            setattr(module, function_name, wrapper)
        wrapper.handler = handler


def disconnect_hooks():
    from importlib import import_module

    for module_name, function_name in HOOKS:
        wrappers = getattr(import_module(module_name), WRAPPERS_ATTRIBUTE, {})
        if function_name in wrappers:
            wrappers[function_name].handler = None


def make_wrapper(original):
    # updated=() leaves out the attributes of the wrapped function. Kodi DRM
    # Passthrough recognizes its own wrapper by such an attribute, and with a
    # copy of it here it would remove this wrapper too.
    @wraps(original, updated=())
    def wrapper(*args, **kwargs):
        if wrapper.handler is None:
            return original(*args, **kwargs)
        return wrapper.handler(original, *args, **kwargs)

    wrapper.handler = None
    return wrapper


def is_wrapped_by(function, wrapper):
    while function is not None:
        if function is wrapper:
            return True
        function = getattr(function, "__wrapped__", None)
    return False
