"""The remote's keys as Home Assistant events.

STR fires a webhook when a key on a speaker's remote is pressed: thumbs up and
down, previous, next and play/pause from the speaker's own key trace, and the
six preset keys, AUX and power (POST /api/webhooks, internal/webhooks in STR).
This module registers one Home Assistant webhook for the config entry and
points the keys the user picked in the options at it, on every speaker. A press
then arrives here and becomes an event of that speaker's remote entity
(event.py), usable as an automation trigger.

Rules, because the speaker's webhook settings belong to the user first:
  - A key that already has a webhook of somebody else's (set in the ST Reborn
    app, or the older shared thumbs webhook) is never overwritten. It is
    reported as not linked instead.
  - A key that STR already gives another job (a group key, or a sleep, bass,
    snooze, shuffle or repeat key action) is left alone too: STR does that job
    and does not fire a webhook for it.
  - Only bindings that point at this entry's webhook are ever changed or
    removed, and removing the integration removes them from every speaker.
  - A binding is additional: the speaker still does what the key does (a
    preset plays, AUX switches over), and the event comes on top. The
    exception is a preset key the user hands over to Home Assistant in the
    options (CONF_TAKEOVER): that one is bound in STR's replace mode, so the
    press plays nothing and only the event fires, for an automation that
    starts something else on the speaker (a Music Assistant playlist, #2523
    in STR). A key that still holds a station keeps it in STR; STR releases
    after v1.17.3 also stop the speaker from starting that station by itself.

A thumbs key with nothing on it saves or removes the playing Spotify song in
Liked Songs. Linking it to Home Assistant replaces that, on that speaker.

Every binding carries a note that says what it is for (STR shows it beside the
key in the app's webhook overview), so the user knows where a webhook they did
not set up comes from. A note the user wrote over it in the app is kept. STR
releases from before notes ignore the field; to spare them a write on every
pass, a binding that differs only in its missing note is written once per
Home Assistant start.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import unicodedata
from typing import Any
from urllib.parse import urlparse, urlunparse

from aiohttp import web

from homeassistant.components import webhook
from homeassistant.components.network import async_get_source_ip
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_WEBHOOK_ID
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.network import NoURLAvailableError, get_url

from .api import StrClient, StrError
from .const import CONF_KEYS, CONF_TAKEOVER, DOMAIN, KEYS, STR_KEY, TAKEOVER_KEYS

_LOGGER = logging.getLogger(__name__)

# Why a chosen key is not linked on a speaker, as shown on its remote entity.
NOT_LINKED_WEBHOOK = "has_other_webhook"
NOT_LINKED_KEY_ACTION = "has_key_action"
NOT_LINKED_GROUP_KEY = "is_group_key"
NOT_LINKED_UNREACHABLE = "speaker_unreachable"
NOT_LINKED_NO_URL = "no_home_assistant_address"


def signal_key(device_id: str) -> str:
    """Dispatcher signal for a key press on one speaker."""
    return f"{DOMAIN}_key_{device_id.upper()}"


def signal_linked(device_id: str) -> str:
    """Dispatcher signal for a finished link pass on one speaker."""
    return f"{DOMAIN}_keys_linked_{device_id.upper()}"


# STR keeps at most this many characters of a note (webhooks.NoteMaxRunes).
NOTE_MAX = 120
NOTE_TAKEOVER = "Home Assistant takes over this key (plays nothing itself)"
_NOTE_EVENT_PREFIX = "Home Assistant: fires the "


def sanitize_note(text: str) -> str:
    """STR's SanitizeNote: the note exactly as the speaker will keep it.

    Comparing with what the speaker answers only works on the cleaned text: a
    speaker name with a line break or an angle bracket would otherwise look
    changed on every pass.
    """
    out: list[str] = []
    space = False
    for ch in text:
        if ch in "<>":
            continue
        cat = unicodedata.category(ch)
        if ch.isspace() or cat == "Cc":
            space = True
            continue
        if cat == "Cf":
            continue
        if space and out:
            if len(out) + 1 >= NOTE_MAX:
                break
            out.append(" ")
        space = False
        if len(out) >= NOTE_MAX:
            break
        out.append(ch)
    return "".join(out)


def _own_note(note: str) -> bool:
    """Whether a note on a binding is one this integration wrote."""
    return note == NOTE_TAKEOVER or note.startswith(_NOTE_EVENT_PREFIX)


def _without_note(action: Any) -> Any:
    if not isinstance(action, dict):
        return action
    return {k: v for k, v in action.items() if k != "note"}


def _configured(action: Any) -> bool:
    """Whether a webhook entry on the speaker holds somebody's setting."""
    if not isinstance(action, dict):
        return False
    return bool(action.get("url") or action.get("host") or action.get("mac"))


class KeyLink:
    """The webhook and the key bindings of one config entry."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.webhook_id: str = entry.data[CONF_WEBHOOK_ID]
        self.keys: list[str] = [k for k in entry.options.get(CONF_KEYS, []) if k in KEYS]
        # Preset keys whose press only reaches Home Assistant (replace mode).
        self.takeover: set[str] = {
            k for k in entry.options.get(CONF_TAKEOVER, []) if k in TAKEOVER_KEYS and k in self.keys
        }
        # Per speaker (device ID): the keys that are linked, and why the others
        # the user picked are not.
        self.linked: dict[str, list[str]] = {}
        self.not_linked: dict[str, dict[str, str]] = {}
        # (device ID, STR key id) whose note was written since this start. A
        # speaker that answers without the note is asked once, not every pass:
        # an STR release from before notes never keeps one.
        self._note_written: set[tuple[str, str]] = set()

    @property
    def marker(self) -> str:
        """What every binding of this entry has in its address."""
        return f"/api/webhook/{self.webhook_id}"

    @callback
    def register(self) -> None:
        webhook.async_register(
            self.hass,
            DOMAIN,
            "ST Reborn remote keys",
            self.webhook_id,
            self._handle,
            local_only=True,
            allowed_methods=["POST"],
        )

    @callback
    def unregister(self) -> None:
        webhook.async_unregister(self.hass, self.webhook_id)

    async def _handle(self, hass: HomeAssistant, webhook_id: str, request: web.Request) -> None:
        raw = await request.text()
        _LOGGER.debug("remote key webhook: %r", raw[:300])
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        if not isinstance(data, dict):
            return None
        key, speaker = data.get("key"), data.get("speaker")
        if key in KEYS and isinstance(speaker, str) and speaker:
            async_dispatcher_send(hass, signal_key(speaker), key)
        return None

    async def hook_url(self) -> str | None:
        """The address the speakers send key presses to.

        Home Assistant's own internal address, but with the host as an IP: a
        name such as homeassistant.local may not resolve on the speaker.
        """
        try:
            base = get_url(self.hass, allow_external=False, allow_cloud=False, prefer_external=False)
        except NoURLAvailableError:
            return None
        parsed = urlparse(base)
        host = parsed.hostname or ""
        try:
            ipaddress.ip_address(host)
        except ValueError:
            ip = await async_get_source_ip(self.hass)
            if not ip:
                return None
            netloc = ip + (f":{parsed.port}" if parsed.port else "")
            parsed = parsed._replace(netloc=netloc)
        return urlunparse(parsed._replace(path=self.marker, params="", query="", fragment=""))

    def _note(self, key: str, name: str) -> str:
        """What the binding of key says it does, in STR's webhook overview."""
        if key in self.takeover:
            return NOTE_TAKEOVER
        return sanitize_note(f"{_NOTE_EVENT_PREFIX}{key} event of {name or 'this speaker'} for automations")

    def _action(self, url: str, key: str, device_id: str, name: str = "") -> dict[str, Any]:
        return {
            "enabled": True,
            "type": "http",
            "method": "POST",
            "url": url,
            "body": json.dumps({"key": key, "speaker": device_id}, separators=(",", ":")),
            "content_type": "application/json",
            "mode": "replace" if key in self.takeover else "additional",
            "note": self._note(key, name),
        }

    async def async_link(self, client: StrClient, device_id: str, name: str = "") -> None:
        """Bring one speaker's key bindings in line with the options."""
        url = await self.hook_url() if self.keys else None
        try:
            cfg = await client.get("/api/webhooks")
            if not isinstance(cfg, dict):
                cfg = {}
            taken_by_action: dict[str, Any] = {}
            taken_by_group: dict[str, Any] = {}
            if self.keys:
                actions = await client.get("/api/keyactions")
                if isinstance(actions, dict):
                    taken_by_action = actions.get("keys") or {}
                groups = await client.get("/api/groupkeys")
                if isinstance(groups, dict):
                    taken_by_group = groups.get("bindings") or {}
        except StrError as err:
            _LOGGER.debug("remote keys: %s not reachable: %s", device_id, err)
            self.linked[device_id] = []
            self.not_linked[device_id] = {k: NOT_LINKED_UNREACHABLE for k in self.keys}
            async_dispatcher_send(self.hass, signal_linked(device_id))
            return

        buttons: dict[str, Any] = dict(cfg.get("buttons") or {})
        legacy_thumbs = bool((cfg.get("thumb") or {}).get("enabled")) and _configured(cfg.get("thumb"))
        linked: list[str] = []
        not_linked: dict[str, str] = {}
        changed = False
        notes: list[tuple[str, str]] = []

        for key in KEYS:
            sid = STR_KEY.get(key, key)
            cur = buttons.get(sid)
            ours = isinstance(cur, dict) and self.marker in (cur.get("url") or "")
            reason = None
            if key in self.keys:
                if url is None:
                    reason = NOT_LINKED_NO_URL
                elif _configured(cur) and not ours:
                    reason = NOT_LINKED_WEBHOOK
                elif sid in ("thumbsUp", "thumbsDown") and legacy_thumbs:
                    reason = NOT_LINKED_WEBHOOK
                elif taken_by_group.get(sid):
                    reason = NOT_LINKED_GROUP_KEY
                elif taken_by_action.get(sid):
                    reason = NOT_LINKED_KEY_ACTION
            if key in self.keys and reason is None:
                want = self._action(url, key, device_id, name)
                cur_note = (cur.get("note") or "") if isinstance(cur, dict) else ""
                if cur_note and not _own_note(cur_note):
                    # The user wrote over it in the ST Reborn app: theirs.
                    want["note"] = cur_note
                if _without_note(cur) != _without_note(want):
                    buttons[sid] = want
                    changed = True
                elif cur_note != want["note"] and (cur_note or (device_id, sid) not in self._note_written):
                    buttons[sid] = want
                    changed = True
                if buttons.get(sid) is want:
                    notes.append((device_id, sid))
                linked.append(key)
                continue
            if reason:
                not_linked[key] = reason
            if ours and reason != NOT_LINKED_NO_URL:
                # Not wanted any more, or now taken by something STR does
                # itself: a binding of ours that would never fire goes.
                del buttons[sid]
                changed = True

        if changed:
            cfg["buttons"] = buttons
            try:
                await client.put("/api/webhooks", cfg)
            except StrError as err:
                _LOGGER.warning("remote keys: could not save the keys on %s: %s", device_id, err)
                linked = []
                not_linked = {k: NOT_LINKED_UNREACHABLE for k in self.keys}
            else:
                self._note_written.update(notes)
        self.linked[device_id] = linked
        self.not_linked[device_id] = not_linked
        async_dispatcher_send(self.hass, signal_linked(device_id))


async def async_unlink_everywhere(hass: HomeAssistant, entry: ConfigEntry, clients: list[StrClient]) -> None:
    """Remove this entry's key bindings from every speaker given."""
    if CONF_WEBHOOK_ID not in entry.data:
        return
    marker = f"/api/webhook/{entry.data[CONF_WEBHOOK_ID]}"
    for client in clients:
        try:
            cfg = await client.get("/api/webhooks")
            if not isinstance(cfg, dict):
                continue
            buttons = dict(cfg.get("buttons") or {})
            mine = [k for k, v in buttons.items() if isinstance(v, dict) and marker in (v.get("url") or "")]
            if not mine:
                continue
            for k in mine:
                del buttons[k]
            cfg["buttons"] = buttons
            await client.put("/api/webhooks", cfg)
        except StrError as err:
            _LOGGER.warning("remote keys: could not remove the keys from %s: %s", client.host, err)
