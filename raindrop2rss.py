#!/usr/bin/env python
"""Create rss feed for links saved to raindrop.io."""

import argparse
import configparser
import hashlib
import html
import logging
import os
import re
import shutil
import sqlite3
import sys
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import NoReturn
from urllib.parse import quote

import requests
from feedgen.entry import FeedEntry
from feedgen.feed import FeedGenerator
from pydantic import HttpUrl
from raindropiopy import API, Collection, CollectionRef, Raindrop
from requests.exceptions import HTTPError, RequestException

import feedgen_atom_patch

feedgen_atom_patch.apply()


RESOURCES = Path(__file__).resolve().parent / "resources"


def read_configuration(config_file: str) -> configparser.RawConfigParser:
    """Read configuration file."""
    config: configparser.RawConfigParser = configparser.RawConfigParser()
    config.read(filenames=config_file)
    if not config.sections():
        print(f"Can't find configuration file {config_file}.")
        sys.exit(1)
    return config


DEFAULT_IMAGE_MIME_TYPE = "image/jpeg"

# Cover images are scaled down (never up) to fit within this box, keeping the
# aspect ratio. The plain max-width comes first as a fallback for readers that
# don't understand min().
MAX_IMAGE_WIDTH = 1000
MAX_IMAGE_HEIGHT = 600
COVER_IMAGE_STYLE = (
    f"width:auto;height:auto;max-width:{MAX_IMAGE_WIDTH}px;"
    f"max-width:min(100%,{MAX_IMAGE_WIDTH}px);max-height:{MAX_IMAGE_HEIGHT}px;"
)


def get_image_mime_type(url: str) -> str | None:
    """Determine an image's real mime type from the server's Content-Type header.

    The URL's file extension can't be trusted (e.g. a raindrop cover URL
    ending in .pdf can actually serve a .webp image), so this inspects the
    HTTP response instead. Tries HEAD first and falls back to GET since some
    servers don't return Content-Type on HEAD requests.
    """
    for method in (requests.head, requests.get):
        kwargs = {"allow_redirects": True, "timeout": 10}
        if method is requests.get:
            kwargs["stream"] = True
        try:
            response = method(url, **kwargs)
            with response:
                if response.ok:
                    content_type = (
                        response.headers.get("Content-Type", "").split(";")[0].strip()
                    )
                    if content_type.startswith("image/"):
                        return content_type
        except RequestException:
            continue
    return None


def init_db(arguments) -> sqlite3.Connection:
    """Init SQLite3 database for articles."""
    try:
        con: sqlite3.Connection = sqlite3.connect(database=arguments.db_path)
        with con:
            con.execute(
                """CREATE TABLE IF NOT EXISTS articles(
                    id INTEGER PRIMARY KEY,
                    date VARCHAR,
                    article_link VARCHAR UNIQUE,
                    article_title VARCHAR,
                    note VARCHAR,
                    cover VARCHAR,
                    cover_type VARCHAR,
                    updated VARCHAR
                )"""
            )
            # Migrate existing databases that don't have the later columns
            existing = {row[1] for row in con.execute("PRAGMA table_info(articles)")}
            for column in ("cover", "cover_type", "updated"):
                if column not in existing:
                    con.execute(f"ALTER TABLE articles ADD COLUMN {column} VARCHAR")
    except sqlite3.Error as e:
        print(f"Can't connect to or update database {arguments.db_path}: {e}")
        sys.exit(1)
    return con


logger = logging.getLogger("raindrop2rss")


@dataclass
class Article:
    """A raindrop item destined for the articles table."""

    date: datetime
    link: str
    title: str | None
    note: str
    cover: str | None


def add_article_to_db(con, article: Article) -> bool:
    """Add an article, or update it if its title, note or cover has changed."""
    stored = con.execute(
        "SELECT article_title, note, cover, cover_type FROM articles WHERE article_link=?",
        (article.link,),
    ).fetchone()

    if stored is None:
        cover_type = get_image_mime_type(article.cover) if article.cover else None
        date = article.date.isoformat()
        with con:
            con.execute(
                "INSERT INTO articles(date, article_link, article_title, note, cover, cover_type, updated) VALUES(?, ?, ?, ?, ?, ?, ?)",
                (
                    date,
                    article.link,
                    article.title,
                    article.note,
                    article.cover,
                    cover_type,
                    date,
                ),
            )
        return True

    stored_title, stored_note, stored_cover, cover_type = stored
    # Keep the stored cover if the item no longer has one
    cover = article.cover or stored_cover
    if (article.title, article.note, cover) == (
        stored_title,
        stored_note,
        stored_cover,
    ):
        return False
    if cover != stored_cover:
        cover_type = get_image_mime_type(cover)
    with con:
        con.execute(
            "UPDATE articles SET date=?, article_title=?, note=?, cover=?, cover_type=?, updated=? WHERE article_link=?",
            (
                article.date.isoformat(),
                article.title,
                article.note,
                cover,
                cover_type,
                datetime.now(tz=UTC).isoformat(),
                article.link,
            ),
        )
    return True


HTTP_UNAUTHORIZED = 401
HTTP_SERVER_ERROR = 500


def _print_connection_error(e: RequestException) -> None:
    print(
        f"Network error: Unable to connect to Raindrop API. Please check your internet connection. Error: {e}"
    )


def _print_http_error(e: HTTPError, context: str = "") -> None:
    """Print a message for an HTTPError raised while talking to the Raindrop API."""
    status = e.response.status_code if e.response is not None else None
    if status == HTTP_UNAUTHORIZED:
        print(
            "Authentication error: Invalid Raindrop API token. Please check your client_secret in the config."
        )
    elif status is not None and status >= HTTP_SERVER_ERROR:
        print(
            f"Server error: Raindrop API is currently unavailable (status {status}). Please try again later."
        )
    elif status is not None:
        print(f"HTTP error{context}: {status} - {e}")
    else:
        print(f"HTTP error{context}: {e}")


def _get_done_collection_id(arguments) -> int | None:
    """Get or create the "done" collection. Returns 0 if not needed, None on failure."""
    if not (arguments.raindrop_handled_collection and not arguments.all):
        return 0
    try:
        with API(token=arguments.client_secret) as api:
            return Collection.get_or_create(
                api=api, title=arguments.raindrop_handled_collection
            ).id
    except HTTPError as e:
        _print_http_error(e, " while setting up collection")
        return None
    except RequestException as e:
        _print_connection_error(e)
        return None


def _process_raindrop_item(con, api, item, arguments, done_id: int) -> None:
    """Add a single raindrop item to the database and mark it as handled."""
    try:
        notetext: str = item.other["note"]
    except KeyError:
        notetext = ""
    url: HttpUrl | None = item.link
    # Convert HttpUrl to string for database storage
    url_str: str = str(url) if url else ""
    article = Article(
        date=item.created,
        link=url_str,
        title=item.title,
        note=notetext,
        cover=item.cover,
    )
    if add_article_to_db(con=con, article=article):
        logger.info("Saved %s", url_str)
    # Add the tag "rss" only when processing unsorted items (not when using --all)
    if arguments.raindrop_handled_collection and not arguments.all:
        # The API replaces the whole list of tags, so send the existing ones too
        tags = list(item.tags or [])
        if "rss" not in tags:
            tags.append("rss")
        Raindrop.update(
            api=api, id=item.id, collection=done_id, link=url_str, tags=tags
        )


def check_for_new_articles(con, arguments) -> bool:
    """Add new articles in Raindrop to the database. Returns False on API errors."""
    done_id = _get_done_collection_id(arguments)
    if done_id is None:
        return False

    try:
        with API(token=arguments.client_secret) as api:
            # Fetch all raindrops if --all flag is set, otherwise only unsorted
            if arguments.all:
                items = Raindrop.search(api=api)  # type: ignore
            else:
                items = Raindrop.search(api=api, collection=CollectionRef.Unsorted)  # type: ignore

            logger.info("Fetched %d bookmarks", len(items))
            for item in items:
                _process_raindrop_item(
                    con=con, api=api, item=item, arguments=arguments, done_id=done_id
                )
    except HTTPError as e:
        _print_http_error(e)
        return False
    except RequestException as e:
        _print_connection_error(e)
        return False
    return True


# Characters that are not allowed in XML 1.0, not even in escaped form
INVALID_XML_CHARS = re.compile(
    r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]"
)


def _clean(text: str | None) -> str:
    """Remove characters that can't be part of an XML document."""
    return INVALID_XML_CHARS.sub("", text or "").strip()


def create_rss_feed(con, arguments):
    """Create an RSS feed from links in the database."""
    feed_description: str = arguments.feed_description

    # Create the RSS feed
    fg = FeedGenerator()
    fg.id(id=arguments.url)
    fg.author(author={"name": arguments.name, "email": arguments.email})
    fg.title(title=arguments.title)
    fg.description(description=feed_description)
    fg.link(href=arguments.url, rel="alternate")
    if arguments.feed_url:
        fg.link(href=arguments.feed_url, rel="self", type="application/atom+xml")
    fg.language(language=arguments.language)

    # Add entries to the RSS feed (newest first)
    # Articles without a link can't be part of an Atom feed.
    rows = con.execute(
        """
        SELECT date, article_link, article_title, note, cover, cover_type, COALESCE(updated, date)
        FROM articles WHERE article_link != '' ORDER BY date DESC, id DESC LIMIT ?
        """,
        (arguments.max_entries or -1,),  # -1 is no limit
    ).fetchall()
    rows.reverse()  # feedgen puts the last added entry first
    # feedgen defaults to the current time, which would change the feed on every run
    fg.updated(
        max(
            (datetime.fromisoformat(row[-1]) for row in rows),
            default=datetime.fromtimestamp(0, tz=UTC),
        )
    )
    for date, article_link, title, raw_note, raw_cover, cover_type, updated in rows:
        note = html.escape(_clean(raw_note))
        cover = _clean(raw_cover)
        fe: FeedEntry = fg.add_entry()
        fe.link(href=article_link)
        fe.id(article_link)
        fe.title(_clean(title) or article_link)
        fe.published(published=date)
        fe.updated(updated)
        if cover:
            # Never fetch here: cover_type is only looked up when an article is
            # added, so building the feed makes no requests to cover URLs.
            fe.enclosure(cover, 0, cover_type or DEFAULT_IMAGE_MIME_TYPE)
            summary = f'<img src="{html.escape(cover)}" alt="" style="{COVER_IMAGE_STYLE}"/><br/>{note}'
        else:
            summary = note
        fe.summary(summary, type="html")

    return fg.atom_str(pretty=True).decode("utf-8")


def install(arguments) -> NoReturn:
    """Install css, JavaScript, svg, and favicon resources."""
    if not arguments.web_root or not arguments.web_path:
        print("No web_root or web_path in config.")
        sys.exit(1)
    if not Path(arguments.web_root + arguments.web_path).is_dir():
        Path(arguments.web_root + arguments.web_path).mkdir(parents=True, exist_ok=True)

    # Copy css, svg, JavaScript, and favicon
    for dst_name in ("rss.js", "styles.css", "rss.svg", "favicon.svg"):
        src = RESOURCES / dst_name
        if not src.is_file():
            print(f"No file {src}")
            sys.exit(1)
        dst = arguments.web_root + arguments.web_path + dst_name
        shutil.copy(src=src, dst=dst)

    install_path = arguments.web_root + arguments.web_path
    print(f"Installed css, svg, JavaScript, and favicon to {install_path}")
    sys.exit(0)


def set_variables(config, input_args):
    """Set arguments."""
    input_args.web_root = config.get("feed", "web_root")
    input_args.web_path = config.get("feed", "web_path")
    input_args.filename = config.get("feed", "filename")
    input_args.name = config.get("feed", "author_name")
    input_args.email = config.get("feed", "author_email")
    input_args.title = config.get("feed", "contact_title")
    input_args.url = config.get("feed", "contact_url")
    input_args.feed_url = config.get("feed", "feed_url", fallback="")
    input_args.feed_description = config.get("feed", "feed_description")
    input_args.client_secret = config.get("raindrop", "client_secret")
    input_args.raindrop_handled_collection = config.get(
        "raindrop", "raindrop_handled_collection"
    )
    # A relative db_path is relative to the configuration file
    input_args.db_path = str(
        Path(input_args.config).parent / config.get("feed", "db_path")
    )
    input_args.language = config.get("feed", "language")
    input_args.cloudflare = None
    if config.has_section("cloudflare"):
        input_args.cloudflare = {
            option: config.get("cloudflare", option)
            for option in ("account_id", "namespace_id", "api_token")
        }
    try:
        input_args.max_entries = config.getint("feed", "max_entries", fallback=0)
    except ValueError:
        input_args.max_entries = -1
    if input_args.max_entries < 0:
        print("max_entries in the config must be a whole number, 0 or higher.")
        sys.exit(1)
    return input_args


def generate_rss_feed(con, arguments) -> str:
    """Generate RSS feed with JavaScript reference for browser rendering."""
    feed_str: str = create_rss_feed(con=con, arguments=arguments)

    # Add CSS stylesheet reference
    stylesheet = (
        f"<?xml version='1.0' encoding='UTF-8'?>\n"
        f"<?xml-stylesheet href='{arguments.web_path}styles.css' type='text/css'?>"
    )
    feed_str = feed_str.replace("<?xml version='1.0' encoding='UTF-8'?>", stylesheet)

    # Add external JavaScript reference with XHTML namespace
    # Using Jake Archibald's technique:
    # https://jakearchibald.com/2025/making-xml-human-readable-without-xslt/
    # The script replaces the XML document with HTML when viewed in a browser
    script_tag = (
        f'\n  <script xmlns="http://www.w3.org/1999/xhtml" '
        f'src="{arguments.web_path}rss.js" defer="" />'
    )

    # Insert script after the opening feed tag
    # Handle both single and double quotes
    feed_str = re.sub(r"(<feed[^>]*>)", r"\1" + script_tag, feed_str, count=1)

    return feed_str


def upload_feed(con, arguments) -> bool:
    """Upload the feed file to Cloudflare Workers KV if it has changed.

    Does nothing without a [cloudflare] section in the configuration. The
    checksum of the last upload is stored in the database, so a failed upload
    is tried again on the next run. Returns False if the upload failed.
    """
    if not arguments.cloudflare:
        return True
    feed: bytes = Path(
        arguments.web_root + arguments.web_path + arguments.filename
    ).read_bytes()
    # The target is part of the checksum: a new namespace gets the feed too.
    url = (
        f"https://api.cloudflare.com/client/v4/accounts/{arguments.cloudflare['account_id']}"
        f"/storage/kv/namespaces/{arguments.cloudflare['namespace_id']}"
        f"/values/{quote(arguments.filename, safe='')}"
    )
    checksum = hashlib.sha256(url.encode() + b"\0" + feed).hexdigest()
    with con:
        con.execute(
            "CREATE TABLE IF NOT EXISTS uploads(filename VARCHAR PRIMARY KEY, checksum VARCHAR)"
        )
    row = con.execute(
        "SELECT checksum FROM uploads WHERE filename=?", (arguments.filename,)
    ).fetchone()
    if row and row[0] == checksum:
        return True

    try:
        response = requests.put(
            url,
            data=feed,
            headers={
                "Authorization": f"Bearer {arguments.cloudflare['api_token']}",
                "Content-Type": "application/octet-stream",
            },
            timeout=30,
        )
        response.raise_for_status()
    except RequestException as e:
        status = e.response.status_code if e.response is not None else type(e).__name__
        print(f"Upload to Cloudflare failed ({status}), trying again on the next run.")
        return False
    with con:
        con.execute(
            "INSERT OR REPLACE INTO uploads(filename, checksum) VALUES(?, ?)",
            (arguments.filename, checksum),
        )
    logger.info("Uploaded %s to Cloudflare", arguments.filename)
    return True


def write_feed(feed_file: Path, feed: bytes) -> None:
    """Replace the feed file in one step, so readers never get a partial feed."""
    target = feed_file.resolve()  # keep a symlink and replace what it points to
    temporary = target.with_name(f".{target.name}.tmp")
    try:
        temporary.write_bytes(feed)
        if target.exists():
            shutil.copymode(target, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def run_raindrop2rss(args) -> bool:
    """Run raindrop2rss. Returns False if fetching or uploading failed."""
    # Init database
    db: sqlite3.Connection = init_db(arguments=args)

    # Check for new articles
    fetched = check_for_new_articles(con=db, arguments=args)

    # Create the RSS feed string
    feed: str = generate_rss_feed(con=db, arguments=args)

    # Print the feed if debug
    if args.stdout:
        print(feed)

    # Write the feed if it differs from the file. Comparing the content also
    # picks up articles saved by an earlier run that failed halfway.
    feed_file = Path(args.web_root + args.web_path + args.filename)
    feed_bytes = feed.encode("utf-8")
    if not feed_file.is_file() or feed_file.read_bytes() != feed_bytes:
        if not feed_file.parent.is_dir():
            print("First run the command with the --install flag.")
            sys.exit(1)
        write_feed(feed_file, feed_bytes)
        logger.info("Wrote %s", feed_file)
    else:
        logger.info("No changes to %s", feed_file)

    uploaded = upload_feed(con=db, arguments=args)

    # Close database
    db.close()

    return fetched and uploaded


def preview_feed(args) -> bool:
    """Print the feed a normal run would create, without changing anything.

    Works on a temporary copy of the database, and leaves the bookmarks, the
    feed file and Cloudflare alone. Returns False if fetching failed.
    """
    with tempfile.TemporaryDirectory() as directory:
        db_path = Path(directory) / "articles.db"
        if Path(args.db_path).is_file():
            shutil.copyfile(args.db_path, db_path)
        # Without a "done" collection no bookmarks are moved or tagged
        preview_args = argparse.Namespace(
            **vars(args) | {"db_path": str(db_path), "raindrop_handled_collection": ""}
        )
        db = init_db(arguments=preview_args)
        try:
            fetched = check_for_new_articles(con=db, arguments=preview_args)
            print(generate_rss_feed(con=db, arguments=preview_args))
        finally:
            db.close()
    return fetched


def main() -> NoReturn:
    """Main function."""
    parser = argparse.ArgumentParser(
        prog="raindrop2rss",
        description="""Tool to get links from raindrop.io and publish them as an RSS feed.""",
        epilog="""Program made by peter@reuteras.net.
            If you find a bug please let me know.""",
    )
    parser.add_argument(
        "-v", "--verbose", action="store_true", help="Print progress to stderr"
    )
    parser.add_argument(
        "-o", "--stdout", action="store_true", help="Dump rss to stdout"
    )
    parser.add_argument(
        "-c",
        "--config",
        default="raindrop2rss.cfg",
        help="Configuration file (default: %(default)s in the current directory)",
    )
    parser.add_argument(
        "-i",
        "--install",
        action="store_true",
        help="Install css, JavaScript, and svg resources",
    )
    parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Download all raindrops (not just unsorted)",
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help="Print the feed to stdout without changing anything",
    )
    input_args: argparse.Namespace = parser.parse_args()
    if input_args.install and input_args.dry_run:
        parser.error("--install can't be used with --dry-run")

    # Read configuration and set variables
    configuration: configparser.RawConfigParser = read_configuration(
        config_file=input_args.config
    )

    logging.basicConfig(format="%(message)s")
    if input_args.verbose:
        logger.setLevel(logging.INFO)

    # Set configuration variables
    args: argparse.Namespace = set_variables(
        config=configuration, input_args=input_args
    )

    if args.install:
        install(arguments=args)

    if args.dry_run:
        sys.exit(0 if preview_feed(args=args) else 1)

    sys.exit(0 if run_raindrop2rss(args=args) else 1)


if __name__ == "__main__":
    main()
