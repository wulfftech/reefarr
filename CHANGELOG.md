# Changelog

Versions are [semantic](https://semver.org). Before 1.0 a minor version can change something you
have to act on, and its notes say what.

## [0.1.0]

The first release.

- Fetches episodes Sonarr is missing from iview, YouTube, CuriosityStream and 10, and hands them to
  Sonarr to import.
- A web UI on port 8600: tracked series, Manage shows, Add from Sonarr, Manual grab, Activity and
  Settings. It has no login, so keep it on the LAN.
- Off until turned on: the quality fallback, the download queue, stuck-file notifications, the
  episode splitter and episode verification.
- An image for amd64 and arm64, with everything but the speech-to-text service that episode
  verification can use. That one is built from `stt/`, on a machine with an NVIDIA GPU.

**Coming from a build of `main`:** nothing in `config/` changes. `docker compose up -d --build` goes
on working, and [Setup](https://github.com/wulfftech/reefarr/blob/main/docs/setup.md#from-the-published-image)
says how to change to the image.
