# raindrop2rss

<img src="assets/logo.png" alt="raindrop2rss icon" width="96">

A tool to get links from [raindrop.io](https://raindrop.io) and create a RSS feed with the links and titles. My use case is to share links to colleagues and friends.

## Installation

1. Clone the repository:

```bash
git clone https://github.com/reuteras/raindrop2rss.git
cd raindrop2rss
```

1. Install using uv (recommended):

```bash
uv sync
```

Or using pip:

```bash
pip install -e .
```

## Configuration

1. Copy the default configuration file:

```bash
cp default-raindrop2rss.cfg raindrop2rss.cfg
```

1. Edit `raindrop2rss.cfg` with your settings:

```ini
[raindrop]
client_secret=<your Raindrop.io API token>
raindrop_handled_collection=Done

[feed]
web_path=/feeds/
web_root=/var/www/html
filename=it.xml
author_name=Your Name
author_email=your@email.com
contact_url=https://yourwebsite.com
feed_url=https://yourwebsite.com/feeds/it.xml
contact_title=Your Feed Title
feed_description=Your feed description
db_path=articles.db
language=en
max_entries=100
```

`feed_url` is the public address of the feed. It is optional, and lets feed
readers find the feed again from a saved copy.

### Getting a Raindrop.io API Token

1. Go to [Raindrop.io App Settings](https://app.raindrop.io/settings/integrations)
2. Click "Create new app"
3. Once created, click on your app to get the test token
4. Copy the token to `client_secret` in your config file

### Limit the size of the feed (optional)

`max_entries` limits the feed to the newest articles. Leave it out, or set it to
0, to include all of them. Older articles stay in the database.

### Upload to Cloudflare (optional)

If the feed is served by a Cloudflare Worker instead of a local web server, add
this section. The feed is then uploaded to a Workers KV namespace, with
`filename` as the key, every time it has changed. If an upload fails, the
script exits with an error and tries again on the next run.

```ini
[cloudflare]
account_id=<account ID>
namespace_id=<KV namespace ID>
api_token=<API token with the permission Workers KV Storage: Edit>
```

The file now holds two secrets, so make it readable only for you:
`chmod 600 raindrop2rss.cfg`. The Worker in
[static-sites](https://github.com/reuteras/static-sites) (`rwx.pw`) is an
example. The files from `--install` are not uploaded.

## Usage

### First-time Setup

Install the required CSS, JavaScript, and SVG resources to your web directory:

```bash
uv run python raindrop2rss.py --install
```

This will copy the necessary files to the `web_root` + `web_path` location specified in your config.

### Generate the RSS Feed

Run the script to check for new articles in your Raindrop.io unsorted collection and generate the RSS feed:

```bash
uv run python raindrop2rss.py
```

The script will:

1. Connect to Raindrop.io and fetch unsorted bookmarks
2. Add new bookmarks to the local SQLite database
3. Generate an RSS feed at `web_root/web_path/filename`
4. Optionally move processed bookmarks to the collection specified in `raindrop_handled_collection`

If Raindrop.io can't be reached, the script still publishes the articles it has
saved but exits with an error, so that cron jobs and monitoring can notice it.

### Command-line Options

- `-o, --stdout` - Output the RSS feed to stdout during a normal run
- `-n, --dry-run` - Print the feed without saving, moving, writing or uploading anything
- `-i, --install` - Install CSS, JavaScript, and SVG resources
- `-a, --all` - Download all raindrops from all collections (not just unsorted)
- `-v, --verbose` - Print progress to stderr
- `-h, --help` - Show help message
- `-c, --config FILE` - Configuration file (default: `raindrop2rss.cfg` in the current directory). A relative `db_path` is relative to this file

### Examples

Preview the feed without changing anything:

```bash
uv run python raindrop2rss.py --dry-run
```

Initial setup or migration - download ALL raindrops from all collections:

```bash
uv run python raindrop2rss.py --all
```

This is useful when:

- Setting up the feed on a new server
- Rebuilding your feed database from scratch
- Migrating your RSS feed setup

Note: When using `--all`, items won't be moved to the "done" collection since they're already organized.

Run as a cron job to automatically update the feed:

```bash
# Add to crontab to run every hour
0 * * * * uv run --project /path/to/raindrop2rss python /path/to/raindrop2rss/raindrop2rss.py --config /path/to/raindrop2rss.cfg
```

## Updates

New versions are published as [GitHub releases](https://github.com/reuteras/raindrop2rss/releases), with notes about what has changed. To hear about them, choose **Watch → Custom → Releases** on GitHub or follow the [release feed](https://github.com/reuteras/raindrop2rss/releases.atom).

To update, read the release notes and then run:

```bash
git pull
uv sync
```

## Tips

If you need to update the SQLite3 database you can use the following command:

```bash
uvx litecli articles.db
```

## Browser-Friendly Feed Rendering

The RSS feed includes a JavaScript-based renderer that makes it human-readable when viewed in a browser, while remaining fully compatible with RSS readers. Previously this used XSLT, but browser support for XSLT is being phased out. The new JavaScript approach provides the same functionality with better long-term browser support.

When you view the feed in a browser, the JavaScript transforms the XML into a styled HTML page. RSS readers ignore this and parse the feed normally.

## Tests

```bash
uv run pytest
```

## Thanks to

- [raindrop.io](https://raindrop.io) - the site I use to store links to share
- I use [feedgen](https://feedgen.kiesow.be/) to create the RSS feed
- I currently use [raindrop-io-py](https://github.com/PBorocz/raindrop-io-py) to access raindrop.io
- Tips on styling the feed from [Darek Kay](https://darekkay.com/blog/rss-styling/)
