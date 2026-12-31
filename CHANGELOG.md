# Changelog

All notable changes to this integration are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Versions before 1.0.0 are betas.

## [0.1.0-beta.2] - 2026-12-31

### Added

- Past readings: what Home Assistant's recorder has in detail, and before that one average an
  hour from its long-term statistics, as far back as they go. For a new station and for one that
  already has readings, whose past is sent between the live uploads. The summary asks for it; a
  station added with the first beta gets it from "Configure".

### Changed

- An outage longer than what the recorder keeps is filled with hourly averages.
- A station that was already used on SmartMixin before it is added here goes on from now, unless
  you send its past readings too.

### Fixed

- The first rain after a dry spell longer than what the recorder keeps was not counted when it
  fell while Home Assistant or SmartMixin was away.
- On a slow internet connection, sending what the recorder kept during an outage could be cut
  short and start again without end.
- A rain gauge that showed 0 for a moment, just when Home Assistant or SmartMixin came back, could
  have its whole total counted as rain.

## [0.1.0-beta.1] - 2026-12-24

First beta.

### Added

- Set up a station with its upload key, and replace that key. English and French.
- Choose the devices, the place of their sensors and the rain gauge, with a summary of what
  will be public.
- Live uploads, and what the recorder kept during a restart or an outage. What needs the user
  is in Settings → Repairs.
