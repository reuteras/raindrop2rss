# Changelog

Notable changes to this project. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses [Semantic Versioning](https://semver.org/). Routine dependency updates are left out.

Each entry is kept on one line, since GitHub shows line breaks in release notes.

## [Unreleased]

## [0.2.0] - 2027-01-02

The first release. It lists the changes since the middle of December 2026; see the commit history for older ones.

### Upgrading

- Run `--install` again to update `rss.js`. The old version shows escaped characters in notes literally. If a Cloudflare Worker serves the file, update it there too.
- The user running the script now needs write access to the feed directory, not only to the feed file.
- Cron jobs and monitoring will now report failed runs that used to look successful.
- Feed readers may show all entries as updated one last time.

### Added

- Optional upload of the feed to Cloudflare Workers KV, with a `[cloudflare]` section in the configuration (#122)
- `max_entries` setting that limits the feed to the newest articles (#130)
- `--dry-run` (`-n`) prints the feed without saving, moving, writing or uploading anything (#130)
- `--config` (`-c`) selects the configuration file, so cron jobs no longer need `cd` (#131)
- `feed_url` setting that adds a link to the feed's own address (#132)

### Changed

- The script exits with 1 when the Raindrop.io API fails. Articles that are already saved are still published first (#129)
- A relative `db_path` is relative to the configuration file, and `--install` finds its files next to the script (#131)
- HTML typed in a note is shown as text in feed readers, as in the browser view (#128)
- Requests to Raindrop.io give up after 30 seconds without a response (#134)

### Removed

- The unused `resources/rss.xsl` (#133)

### Fixed

- Articles saved before an API error are published on the next run instead of being left out of the feed (#128)
- Titles that are empty or contain characters not allowed in XML no longer stop the feed (#128)
- Entries no longer look updated every time the feed is written (#128)
- The `rss` tag is added to a bookmark's tags instead of replacing them (#128)
- Changed titles and covers are detected, and a missing cover no longer erases the stored one (#128)
- A cover without a note is shown as an image in the browser view (#128)
- Feed readers never get a partly written feed (#129)
- Database errors, such as a locked database, are reported instead of ignored (#129)
- `--verbose` prints progress; before, it did nothing (#133)

[Unreleased]: https://github.com/reuteras/raindrop2rss/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/reuteras/raindrop2rss/releases/tag/v0.2.0
