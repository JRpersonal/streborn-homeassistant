# ST Reborn for Home Assistant

Your SoundTouch speakers running [ST Reborn (STR)](https://github.com/JRpersonal/streborn) as media players in Home Assistant, set up without YAML.

## What you get

One media player per speaker, found from a single address: STR speakers know each other, and a speaker added later turns up within ten minutes.

- **Presets.** All twelve keys (the speaker's six plus the second row) appear in the player's source list and in the media browser, with their logos.
- **What plays.** The station, the song the station sends, the cover or station logo, and for music the track, artist, album and position.
- **Control.** On and off, volume, mute, play, pause, stop, next and previous, and the speaker's own inputs (AUX, Bluetooth, a soundbar's TV input).
- **Your own stations.** Play anything from Home Assistant's Radio Browser or local media, or any stream address. The `streborn.add_favourite` action puts a stream of your own into the STR favourites of every speaker and the app.
- **Announcements.** Home Assistant's text to speech is spoken on the speaker, and what played before comes back afterwards.
- **Groups.** Home Assistant's Join and Unjoin form and dissolve SoundTouch groups.
- **Actions.** `streborn.save_preset` keeps what plays on a preset key, `streborn.play_url` plays a stream with a name and codec.

## Install

1. In HACS, add this repository as a custom repository of type "Integration", then install "ST Reborn". Or copy `custom_components/streborn` into your Home Assistant's `custom_components` folder.
2. Restart Home Assistant.
3. Settings, Devices and services, Add integration, "ST Reborn". Enter the address of one speaker (the ST Reborn app shows it under Settings). A SoundTouch speaker on your network can also be offered for setup automatically.

Needs STR on the speakers. A speaker without STR is not added.

## Polling and standby

A speaker that plays is read every five seconds. A speaker in standby, or one that does not answer, is read once a minute, and then only what it plays, so the integration does not keep it awake.

## Not affiliated with Bose

STR is an unofficial, community-built project. "SoundTouch" and "Bose" are registered trademarks of Bose Corporation. STR is not affiliated with, endorsed by, or authorized by Bose.

## License

Apache License 2.0, like STR.
