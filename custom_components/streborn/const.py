"""Constants for the ST Reborn integration."""

from datetime import timedelta

DOMAIN = "streborn"

CONF_PORT = "port"
CONF_KEYS = "keys"
CONF_TAKEOVER = "takeover"

# The remote keys STR can fire a webhook for (internal/webhooks in STR), in the
# order the options list them, by the names Home Assistant uses for them (event
# types and translation keys must be lower case). Thumbs, previous, next and
# play/pause come from the speaker's own key trace; the preset keys, AUX and
# power from the speaker's key and source events.
KEYS = (
    "thumbs_up",
    "thumbs_down",
    "prev",
    "next",
    "play_pause",
    "preset1",
    "preset2",
    "preset3",
    "preset4",
    "preset5",
    "preset6",
    "aux",
    "power",
)

# The keys Home Assistant can take over completely: a press of one of them no
# longer plays what the key holds, only the event fires (STR's replace mode).
# STR offers that for the preset keys alone; on every other key the speaker's
# own reaction always runs.
TAKEOVER_KEYS = ("preset1", "preset2", "preset3", "preset4", "preset5", "preset6")

# STR's id for a key where it differs from the name here.
STR_KEY = {"thumbs_up": "thumbsUp", "thumbs_down": "thumbsDown", "play_pause": "playPause"}

# The agent always listens on :8888, but the BCO/whitelisted chassis (Portable,
# some SoundTouch 20 and 30) refuse that port from the LAN and are reached on
# :17008 instead. Same API on both. :17008 first, as STR's own docs advise.
PORTS = (17008, 8888)

# Polling. A speaker that plays is read every few seconds so the card follows
# the track. A speaker in standby is read once a minute, and only its
# now-playing: STR's rule is that nothing it ships may keep a speaker out of
# deep standby, and traffic to the speaker is still a suspect for exactly that.
SCAN_ACTIVE = timedelta(seconds=5)
SCAN_STANDBY = timedelta(seconds=60)

# How often the household is re-read from a speaker's peer list, so a speaker
# added later shows up without touching the integration.
PEER_REFRESH = timedelta(minutes=10)

# Polls (at the active rate) between reads of things that rarely change.
ZONE_EVERY = 6  # 30 s
PRESETS_EVERY = 60  # 5 min
INPUTS_EVERY = 360  # 30 min

ATTR_PRESET_SLOT = "preset_slot"
ATTR_STATION = "station"

SERVICE_SAVE_PRESET = "save_preset"
SERVICE_ADD_FAVOURITE = "add_favourite"
SERVICE_PLAY_URL = "play_url"

RADIO_BROWSER_API = "https://all.api.radio-browser.info/json/stations/byuuid/"

# Where ST Reborn itself comes from: the speakers need it before this
# integration can add them.
STR_URL = "https://st-reborn.de"
