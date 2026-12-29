"""Tests for raindrop2rss. No test uses the network."""

import argparse
import configparser
import sqlite3
from datetime import UTC, datetime
from types import SimpleNamespace
from xml.etree import ElementTree as ET

import pytest
from requests import Response
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import HTTPError, ReadTimeout

import raindrop2rss

ATOM = "{http://www.w3.org/2005/Atom}"
CREATED = datetime(2024, 1, 1, tzinfo=UTC)
COVER = "https://img.example/a.png"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(raindrop2rss, "get_image_mime_type", lambda _url: "image/png")


@pytest.fixture(name="args")
def _args(tmp_path):
    (tmp_path / "feeds").mkdir()
    return argparse.Namespace(
        web_root=str(tmp_path),
        web_path="/feeds/",
        filename="it.xml",
        db_path=str(tmp_path / "articles.db"),
        name="Name",
        email="me@example.com",
        title="Title",
        url="https://example.com",
        feed_url="",
        feed_description="Description",
        language="en",
        client_secret="secret",
        raindrop_handled_collection="Done",
        cloudflare=None,
        stdout=False,
        max_entries=0,
        all=False,
    )


@pytest.fixture(name="con")
def _con(args):
    con = raindrop2rss.init_db(args)
    yield con
    con.close()


@pytest.fixture(name="raindrop")
def _raindrop(monkeypatch):
    """Fake Raindrop API: set items, read updates, set fail_on to an item id."""
    fake = SimpleNamespace(items=[], updates=[], fail_on=None)

    def update(**kwargs):
        if kwargs["id"] == fake.fail_on:
            raise RequestsConnectionError("down")
        fake.updates.append(kwargs)
        fake.items = [item for item in fake.items if item.id != kwargs["id"]]

    monkeypatch.setattr(
        raindrop2rss.Collection, "get_or_create", lambda **_: SimpleNamespace(id=7)
    )
    monkeypatch.setattr(raindrop2rss.Raindrop, "search", lambda **_: list(fake.items))
    monkeypatch.setattr(raindrop2rss.Raindrop, "update", update)
    return fake


def make_item(number, tags=None):
    """Create a Raindrop item."""
    return SimpleNamespace(
        id=number,
        link=f"https://example.com/{number}",
        title=f"Title {number}",
        created=CREATED,
        cover=None,
        tags=tags,
        other={},
    )


def add(con, **kwargs):
    """Add an article with default values to the database."""
    values = {
        "date": CREATED,
        "link": "https://example.com/1",
        "title": "Title",
        "note": "Note",
        "cover": None,
    }
    return raindrop2rss.add_article_to_db(con, raindrop2rss.Article(**values | kwargs))


def entries(feed):
    """Parse a feed and return its entries."""
    return ET.fromstring(feed.encode()).findall(f"{ATOM}entry")


def test_failure_halfway_still_publishes_saved_articles(args, raindrop):
    """Articles saved before an API failure are written in the same run."""
    raindrop2rss.run_raindrop2rss(args)
    raindrop.items = [make_item(1), make_item(2)]
    raindrop.fail_on = 2
    raindrop2rss.run_raindrop2rss(args)
    with open(args.web_root + "/feeds/it.xml", encoding="utf-8") as feed:
        assert "https://example.com/1" in feed.read()


def test_stale_feed_is_repaired_without_new_articles(args, con, raindrop):
    """An article missing from the file is published even if nothing is new."""
    raindrop2rss.run_raindrop2rss(args)
    add(con)
    assert not raindrop.items
    raindrop2rss.run_raindrop2rss(args)
    with open(args.web_root + "/feeds/it.xml", encoding="utf-8") as feed:
        assert "https://example.com/1" in feed.read()


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (None, "https://example.com/1"),
        ("", "https://example.com/1"),
        (" \x0b", "https://example.com/1"),
        ("bad\x0bchar \U0001f600", "badchar \U0001f600"),
    ],
)
def test_bad_titles(args, con, title, expected):
    """Titles that Atom doesn't allow don't stop the feed."""
    add(con, title=title, note="no\x00te")
    (entry,) = entries(raindrop2rss.generate_rss_feed(con, args))
    assert entry.findtext(f"{ATOM}title") == expected
    assert entry.findtext(f"{ATOM}summary") == "note"


def test_article_without_link_is_left_out(args, con):
    """An empty link doesn't stop the feed."""
    add(con, link="")
    assert not entries(raindrop2rss.generate_rss_feed(con, args))


def test_updated_only_changes_with_the_article(args, con):
    """The feed is identical between runs until an article is edited."""
    add(con)
    add(con, link="https://example.com/2")
    first = raindrop2rss.generate_rss_feed(con, args)
    assert raindrop2rss.generate_rss_feed(con, args) == first
    assert {e.findtext(f"{ATOM}updated") for e in entries(first)} == {
        CREATED.isoformat()
    }

    add(con, note="Edited")
    root = ET.fromstring(raindrop2rss.generate_rss_feed(con, args).encode())
    updated = {
        e.findtext(f"{ATOM}id"): e.findtext(f"{ATOM}updated")
        for e in root.findall(f"{ATOM}entry")
    }
    assert updated["https://example.com/2"] == CREATED.isoformat()
    assert updated["https://example.com/1"] > CREATED.isoformat()
    assert root.findtext(f"{ATOM}updated") == updated["https://example.com/1"]


def test_empty_feed_is_stable(args, con):
    """A feed without articles doesn't change between runs either."""
    assert raindrop2rss.generate_rss_feed(con, args) == raindrop2rss.generate_rss_feed(
        con, args
    )


def test_max_entries_keeps_the_newest(args, con):
    """Only the newest articles are in the feed, newest first."""
    for day in (2, 3, 1):
        add(con, link=f"https://example.com/{day}", date=CREATED.replace(day=day))

    def links():
        feed = raindrop2rss.generate_rss_feed(con, args)
        return [entry.findtext(f"{ATOM}id")[-1] for entry in entries(feed)]

    assert links() == ["3", "2", "1"]
    args.max_entries = 2
    assert links() == ["3", "2"]


def read_max_entries(value):
    """Read max_entries from the default configuration with another value."""
    config = configparser.RawConfigParser()
    config.read("default-raindrop2rss.cfg")
    config.remove_option("feed", "max_entries")
    if value is not None:
        config.set("feed", "max_entries", value)
    args = argparse.Namespace(config="raindrop2rss.cfg")
    return raindrop2rss.set_variables(config, args).max_entries


def test_max_entries_setting():
    """The setting is optional, for configurations from before it existed."""
    assert read_max_entries(None) == 0
    assert read_max_entries("50") == int("50")


@pytest.mark.parametrize("value", ["-1", "many", ""])
def test_bad_max_entries_setting(value):
    """A value that makes no sense stops the run."""
    with pytest.raises(SystemExit):
        read_max_entries(value)


def test_dry_run_changes_nothing(args, con, raindrop, capsys, monkeypatch):
    """The preview has old and new articles, but nothing is stored or moved."""
    add(con)
    raindrop.items = [make_item(2)]
    args.cloudflare = {"account_id": "a", "namespace_id": "n", "api_token": "t"}

    def fail(**_):
        raise AssertionError("must not be called")

    monkeypatch.setattr(raindrop2rss.Collection, "get_or_create", fail)
    monkeypatch.setattr(raindrop2rss.requests, "put", fail)
    database = raindrop2rss.Path(args.db_path)
    before = database.read_bytes()

    assert raindrop2rss.preview_feed(args)

    ids = [e.findtext(f"{ATOM}id") for e in entries(capsys.readouterr().out)]
    assert sorted(ids) == ["https://example.com/1", "https://example.com/2"]
    assert not raindrop.updates
    assert database.read_bytes() == before
    assert not (raindrop2rss.Path(args.web_root) / "feeds/it.xml").exists()


def test_dry_run_does_not_create_a_database(args, raindrop, tmp_path):
    """A preview before the first run leaves no files behind."""
    raindrop.items = [make_item(1)]
    assert raindrop2rss.preview_feed(args)
    assert [path.name for path in tmp_path.iterdir()] == ["feeds"]


def test_old_database_is_migrated(args, con):
    """Rows from before the updated column use the article's date."""
    add(con)
    con.execute("ALTER TABLE articles DROP COLUMN updated")
    con.close()
    con = raindrop2rss.init_db(args)
    (entry,) = entries(raindrop2rss.generate_rss_feed(con, args))
    con.close()
    assert entry.findtext(f"{ATOM}updated") == CREATED.isoformat()


def test_summary_is_escaped_html(args, con):
    """The summary is marked as HTML, with note and cover URL escaped."""
    add(con, note="1 < 2 <b>&", cover=COVER + '?a="b&c')
    (entry,) = entries(raindrop2rss.generate_rss_feed(con, args))
    summary = entry.find(f"{ATOM}summary")
    assert summary.get("type") == "html"
    assert f'src="{COVER}?a=&quot;b&amp;c"' in summary.text
    assert summary.text.endswith("<br/>1 &lt; 2 &lt;b&gt;&amp;")


def test_self_link(args, con):
    """The feed links to itself if feed_url is set."""

    def self_links():
        root = ET.fromstring(raindrop2rss.generate_rss_feed(con, args).encode())
        links = root.findall(f"{ATOM}link")
        return [link.attrib for link in links if link.get("rel") == "self"]

    assert not self_links()
    args.feed_url = "https://example.com/feeds/it.xml"
    assert self_links() == [
        {"href": args.feed_url, "rel": "self", "type": "application/atom+xml"}
    ]


@pytest.mark.parametrize(
    ("tags", "expected"),
    [(None, ["rss"]), (["a", "b"], ["a", "b", "rss"]), (["rss", "a"], ["rss", "a"])],
)
def test_existing_tags_are_kept(args, con, raindrop, tags, expected):
    """The rss tag is added to the item's own tags."""
    raindrop.items = [make_item(1, tags=tags)]
    raindrop2rss.check_for_new_articles(con, args)
    assert raindrop.updates[0]["tags"] == expected


def test_edits(con):
    """Every kind of edit is stored, and a missing cover keeps the old one."""

    def stored():
        return con.execute(
            "SELECT article_title, note, cover, cover_type FROM articles"
        ).fetchone()

    assert add(con, cover=COVER)
    assert not add(con, cover=COVER)
    assert add(con, title="New", cover=COVER)
    assert stored() == ("New", "Note", COVER, "image/png")
    assert add(con, title="New", note="New note", cover=None)
    assert stored() == ("New", "New note", COVER, "image/png")
    assert not add(con, title="New", note="New note", cover=None)
    assert add(con, title="New", note="New note", cover=COVER + "2")
    assert stored() == ("New", "New note", COVER + "2", "image/png")


def test_success_is_reported(args, raindrop):
    """A run without errors returns True."""
    raindrop.items = [make_item(1)]
    assert raindrop2rss.run_raindrop2rss(args)


@pytest.mark.parametrize("method", ["get_or_create", "search"])
@pytest.mark.parametrize("error", ["connection", "timeout", "unauthorized"])
@pytest.mark.usefixtures("raindrop")
def test_api_errors_are_reported(args, monkeypatch, method, error):
    """API errors make the run fail, but the saved articles are published."""
    response = Response()
    response.status_code = 401
    exception = {
        "connection": RequestsConnectionError("down"),
        "timeout": ReadTimeout("slow"),
        "unauthorized": HTTPError(response=response),
    }[error]

    def fail(**_):
        raise exception

    owner = (
        raindrop2rss.Collection if method == "get_or_create" else raindrop2rss.Raindrop
    )
    monkeypatch.setattr(owner, method, fail)
    assert not raindrop2rss.run_raindrop2rss(args)
    assert (raindrop2rss.Path(args.web_root) / "feeds/it.xml").is_file()


def test_write_feed_keeps_mode_and_symlink(tmp_path):
    """The feed is replaced without changing its mode or a symlink to it."""
    target = tmp_path / "real.xml"
    target.write_bytes(b"old")
    mode = 0o640
    target.chmod(mode)
    link = tmp_path / "it.xml"
    link.symlink_to(target)
    raindrop2rss.write_feed(link, b"new")
    assert link.is_symlink()
    assert target.read_bytes() == b"new"
    assert target.stat().st_mode & 0o777 == mode
    assert {path.name for path in tmp_path.iterdir()} == {"real.xml", "it.xml"}


def test_failed_write_keeps_old_feed(tmp_path, monkeypatch):
    """The old feed is untouched if writing the new one fails."""
    feed = tmp_path / "it.xml"
    feed.write_bytes(b"old")

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(raindrop2rss.os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        raindrop2rss.write_feed(feed, b"new")
    assert feed.read_bytes() == b"old"
    assert list(tmp_path.iterdir()) == [feed]


@pytest.mark.parametrize("explicit", [True, False])
def test_config_option(tmp_path, monkeypatch, explicit):
    """The database is next to the configuration, whatever the directory is."""
    home = tmp_path / "home"
    elsewhere = tmp_path / "elsewhere"
    home.mkdir()
    elsewhere.mkdir()
    default = raindrop2rss.RESOURCES.parent / "default-raindrop2rss.cfg"
    (home / "raindrop2rss.cfg").write_text(default.read_text(encoding="utf-8"))
    monkeypatch.chdir(elsewhere if explicit else home)
    option = ["--config", str(home / "raindrop2rss.cfg")] if explicit else []
    monkeypatch.setattr("sys.argv", ["raindrop2rss.py", *option])
    seen = []
    monkeypatch.setattr(
        raindrop2rss, "run_raindrop2rss", lambda args: seen.append(args) or True
    )
    with pytest.raises(SystemExit) as result:
        raindrop2rss.main()
    assert result.value.code == 0
    database = raindrop2rss.Path(seen[0].db_path).resolve()
    assert database == (home / "articles.db").resolve()


def test_absolute_db_path_is_kept(tmp_path):
    """An absolute db_path doesn't depend on the configuration file."""
    config = raindrop2rss.read_configuration(
        str(raindrop2rss.RESOURCES.parent / "default-raindrop2rss.cfg")
    )
    config.set("feed", "db_path", str(tmp_path / "other.db"))
    args = raindrop2rss.set_variables(config, argparse.Namespace(config="/x/a.cfg"))
    assert args.db_path == str(tmp_path / "other.db")


def test_missing_config_is_named(capsys):
    """The message says which file is missing."""
    with pytest.raises(SystemExit):
        raindrop2rss.read_configuration("/missing/my.cfg")
    assert "/missing/my.cfg" in capsys.readouterr().out


def test_install_works_from_any_directory(args, tmp_path, monkeypatch):
    """The resources are found next to the script."""
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as result:
        raindrop2rss.install(args)
    assert result.value.code == 0
    installed = {path.name for path in (tmp_path / "feeds").iterdir()}
    assert installed == {"rss.js", "styles.css", "rss.svg", "favicon.svg"}


def test_database_errors_are_reported(args, capsys):
    """A file that isn't a database stops the run with the reason."""
    raindrop2rss.Path(args.db_path).write_bytes(b"not a database" * 100)
    with pytest.raises(SystemExit) as error:
        raindrop2rss.init_db(args)
    assert error.value.code == 1
    assert "not a database" in capsys.readouterr().out


def test_first_database_version_is_migrated(args):
    """Databases from before covers get all the later columns."""
    con = sqlite3.connect(args.db_path)
    con.execute(
        "CREATE TABLE articles(id INTEGER PRIMARY KEY, date VARCHAR, article_link VARCHAR UNIQUE, article_title VARCHAR, note VARCHAR)"
    )
    con.close()
    con = raindrop2rss.init_db(args)
    assert add(con, cover=COVER)
    con.close()


def test_verbose_messages(args, raindrop, caplog):
    """Progress is logged, and only as info."""
    caplog.set_level("INFO", logger="raindrop2rss")
    raindrop.items = [make_item(1)]
    feed_file = f"{args.web_root}/feeds/it.xml"
    raindrop2rss.run_raindrop2rss(args)
    assert caplog.messages == [
        "Fetched 1 bookmarks",
        "Saved https://example.com/1",
        f"Wrote {feed_file}",
    ]
    caplog.clear()
    raindrop2rss.run_raindrop2rss(args)
    assert caplog.messages == ["Fetched 0 bookmarks", f"No changes to {feed_file}"]
    assert {record.levelname for record in caplog.records} == {"INFO"}
