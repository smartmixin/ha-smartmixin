# Changelog

All notable changes to this integration are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Versions before 1.0.0 are betas.

## [Unreleased]

### Fixed

- On a slow internet connection, sending what the recorder kept during an outage could be cut
  short and start again without end.

## [0.1.0-beta.1] - 2026-12-24

First beta.

### Added

- Set up a station with its upload key, and replace that key. English and French.
- Choose the devices, the place of their sensors and the rain gauge, with a summary of what
  will be public.
- Live uploads, and what the recorder kept during a restart or an outage. What needs the user
  is in Settings → Repairs.
