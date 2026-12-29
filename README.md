# ST Reborn for Home Assistant

Your SoundTouch speakers running [ST Reborn (STR)](https://github.com/JRpersonal/streborn) as media players in Home Assistant, set up without YAML.

## Before you start: ST Reborn on the speakers

This integration only talks to speakers that already run ST Reborn. Install it first with the free ST Reborn app from [st-reborn.de](https://st-reborn.de) on a computer in the same network as your speakers; the app finds them and puts ST Reborn on each one. Then add the integration here.

A SoundTouch speaker without ST Reborn still shows up under Discovered, as "needs ST Reborn first", with these steps. Choose Ignore on it if you don't want ST Reborn on that speaker.

## What you get

One media player per speaker, found from a single address: STR speakers know each other, and a speaker added later turns up within ten minutes.

- **Presets.** All twelve keys (the speaker's six plus the second row) appear in the player's source list and in the media browser, with their logos.
- **What plays.** The station, the song the station sends, the cover or station logo, and for music the track, artist, album and position.
- **Control.** On and off, volume, mute, play, pause, stop, next and previous, and the speaker's own inputs (AUX, Bluetooth, a soundbar's TV input).
- **Your own stations.** Play anything from Home Assistant's Radio Browser or local media, or any stream address. The `streborn.add_favourite` action puts a stream of your own into the STR favourites of every speaker and the app.
- **Announcements.** Home Assistant's text to speech is spoken on the speaker, and what played before comes back afterwards.
- **Groups.** Home Assistant's Join and Unjoin form and dissolve SoundTouch groups.
- **Actions.** `streborn.save_preset` keeps what plays on a preset key, `streborn.play_url` plays a stream with a name and codec.
- **Remote keys** (since 0.2.0). The keys of the speakers' remotes as automation triggers, see below. Since 0.3.0 a preset key can be handed over to Home Assistant completely, for example to start a Music Assistant playlist.

## Remote keys

Settings, Devices and services, ST Reborn, **Configure**: pick the keys whose presses should reach Home Assistant. Thumbs up and down, previous, next, play/pause, the six preset keys, AUX and power can be picked. Every speaker then gets a **Remote** entity, an event entity that fires on each press with the key as its event type. Use it as the trigger of an automation ("Remote" of the speaker, event type "Thumbs up").

The speaker still does what the key does: a preset plays, Next skips, AUX switches over. The event comes on top.

What the integration does on the speakers: it points the picked keys at a webhook of your Home Assistant, in STR's own webhook settings. It never overwrites what is already there:

- A key with a webhook of your own (set in the ST Reborn app) stays as it is.
- A key STR already gives another job (a group key, or a sleep, bass or snooze key action) stays as it is too.

Such keys are listed with the reason in the Remote entity's `not_linked` attribute. Keys you take out of the selection, and all keys when you remove the integration, are taken off the speakers again.

Each key the integration links carries a note in ST Reborn's webhook settings ("Home Assistant: fires the thumbs_up event of Living Room for automations", or for a key Home Assistant takes over, "Home Assistant takes over this key"), so the ST Reborn app shows where that webhook comes from. Notes need an ST Reborn release that has them; older releases ignore the note. A note you write over it in the app stays.

A thumbs key with nothing on it saves the playing Spotify song to your Liked Songs (thumbs down removes it). Linking it to Home Assistant replaces that on the speaker.

The speakers have to reach Home Assistant on your network: the integration uses its local address (Settings, System, Network).

## Play a Music Assistant playlist from a preset key

A preset key can start anything Home Assistant can play, such as a playlist from Music Assistant (Apple Music, Tidal, your own library or any other source Music Assistant has). The stream and the service account stay with Music Assistant; ST Reborn only reports the press.

1. Settings, Devices and services, ST Reborn, **Configure**. Under **Preset keys Home Assistant takes over**, pick the key, for example Preset 3. A press of that key then plays nothing on the speaker by itself, and the Remote entity fires the event. A station saved on the key stays in ST Reborn and comes back when you take the key out of the list.
2. In Music Assistant, the speaker has to be one of its players (Music Assistant's own SoundTouch or DLNA player). The Music Assistant integration shows it in Home Assistant as a media player of its own.
3. Add an automation:

```yaml
alias: Preset 3 plays my playlist
triggers:
  - trigger: state
    entity_id: event.living_room_remote
    not_from: unavailable
conditions:
  - condition: state
    entity_id: event.living_room_remote
    attribute: event_type
    state: preset3
actions:
  - action: music_assistant.play_media
    target:
      entity_id: media_player.living_room_music_assistant
    data:
      media_id: My playlist
      media_type: playlist
```

Use your speaker's Remote entity and its Music Assistant player in place of the two example names. The trigger reacts to every press, and the condition picks the key, so pressing the same key twice in a row works too.

This needs an ST Reborn release newer than v1.17.3 on the speakers. With v1.17.3 or older, the speaker still starts what the key holds by itself: a station saved on the key plays, and the speaker's own start can stop what the automation plays right after the press.

## Preset keys on a touch screen

The community plugin [tessera-str-presets](https://github.com/andyrichter/tessera-str-presets) puts the preset keys of a speaker on a touch screen running [Tessera](https://github.com/MaxGramser/tessera-plugins), with volume and play/pause below. It uses the media player this integration creates. Questions and screenshots: [discussion #2787](https://github.com/JRpersonal/streborn/discussions/2787).

## Install

1. Open HACS, search for "ST Reborn" and download it. If you added this repository by hand as a custom repository before, nothing changes for you, updates keep coming. Without HACS, copy `custom_components/streborn` into your Home Assistant's `custom_components` folder.
2. Restart Home Assistant.
3. Settings, Devices and services, Add integration, "ST Reborn". Enter the address of one speaker (the ST Reborn app shows it under Settings). A SoundTouch speaker on your network can also be offered for setup automatically.

Needs STR on the speakers. A speaker without STR is not added.

## Polling and standby

A speaker that plays is read every five seconds. A speaker in standby, or one that does not answer, is read once a minute, and then only what it plays, so the integration does not keep it awake.

## Not affiliated with Bose

STR is an unofficial, community-built project. "SoundTouch" and "Bose" are registered trademarks of Bose Corporation. STR is not affiliated with, endorsed by, or authorized by Bose.

## License

Apache License 2.0, like STR.
