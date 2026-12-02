import base64
import html as html_lib
import re
import time
from datetime import datetime, timedelta, timezone

import pytest

from dero import create_app
from dero.db import get_db, get_setting
from dero.display import highlight_slug, target_box
from dero.forms import ALPHABETS, random_slug
from dero.passwd import main as passwd_main
from dero.passwd import make_line

USER = {"Remote-User": "alice", "Remote-Groups": "dero-users"}
USER2 = {"Remote-User": "bob", "Remote-Groups": "dero-users"}
ADMIN = {"Remote-User": "root", "Remote-Groups": "dero-admins,other"}


def js_source(client):
    """All the page's own scripts as one text: they are plain scripts listed in the base template."""
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    paths = re.findall(r'<script src="(/static/js/[^"]+)"', html)
    assert paths, "no scripts found in the page"
    return "\n".join(client.get(path).get_data(as_text=True) for path in paths)


def flat_css(css):
    """The stylesheet on one line per rule, whatever its formatting, for assertions about exact declarations."""
    return re.sub(r"\s+", " ", css)


def css_rule(css, selector):
    """The declarations the rules with exactly this selector give together, as {property: value} (later rules win)."""
    flat = re.sub(r"\s+", " ", css)
    found = {}

    for m in re.finditer(r"(?:^|[}/]) ?" + re.escape(selector) + r" ?\{([^{}]*)\}", flat):
        pairs = (d.split(":", 1) for d in m.group(1).split(";") if ":" in d)
        found.update({name.strip(): value.strip().replace(" / ", "/") for name, value in pairs})
    assert found, f"no rule for {selector}"

    return found


def flat_js(js):
    """The scripts with line breaks and indentation collapsed, for assertions about exact statements."""
    return re.sub(r"\s+", " ", js)


def flat(html):
    """Page markup with the template's line breaks and indentation removed, for assertions about exact tags."""
    return re.sub(r">\s+<", "><", re.sub(r"\s+", " ", html))


@pytest.fixture
def app(tmp_path):
    return create_app({"DATABASE": str(tmp_path / "t.db"), "SECRET_KEY": "test", "TESTING": True, "AUTH_MODE": "proxy"})


@pytest.fixture
def client(app):
    return app.test_client()


def token(client, headers):
    html = client.get("/admin/", headers=headers).get_data(as_text=True)
    return re.search(r'name="csrf" value="([^"]+)"', html).group(1)


def post(client, path, headers, **data):
    return client.post(path, headers=headers, data={"csrf": token(client, headers), **data})


def visits(client, headers):
    html = client.get("/admin/", headers=headers).get_data(as_text=True)
    return html


def test_access_control(client):
    assert client.get("/admin/").status_code == 403
    assert client.get("/admin/", headers={"Remote-User": "eve"}).status_code == 403
    assert client.get("/admin/", headers={"Remote-User": "eve", "Remote-Groups": "nope"}).status_code == 403
    assert client.get("/admin/", headers=USER).status_code == 200


def test_proxy_secret(app):
    app.config["PROXY_SECRET"] = "s3"
    c = app.test_client()
    assert c.get("/admin/", headers=USER).status_code == 403
    assert c.get("/admin/", headers={**USER, "X-Proxy-Secret": "s3"}).status_code == 200


def test_csrf_required(client):
    r = client.post("/admin/links", headers=USER, data={"target": "https://example.com"})
    assert r.status_code == 400


def test_create_and_redirect_counts_visits(client, app):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="abc")
    r = client.get("/abc")
    assert r.status_code == 302 and r.headers["Location"] == "https://example.com/a"
    assert r.headers["Cache-Control"] == "no-store"
    client.get("/abc")
    client.get("/abc/")
    with app.app_context():
        row = get_db().execute("SELECT visits, created_by FROM links WHERE slug='abc'").fetchone()
        assert (row["visits"], row["created_by"]) == (3, "alice")


BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36"


def counters(app, slug="abc"):
    with app.app_context():
        row = get_db().execute("SELECT visits, bot_visits FROM links WHERE slug = ?", (slug,)).fetchone()
        return row["visits"], row["bot_visits"]


def test_robots_have_their_own_counter_and_nothing_of_the_request_is_kept(client, app):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="abc")
    ua = {"User-Agent": BROWSER}
    assert client.get("/abc", headers=ua).status_code == 302
    for agent in (
        "Slackbot-LinkExpanding 1.0 (+https://api.slack.com/robots)",
        "facebookexternalhit/1.1",
        "curl/8.5.0",
        "python-requests/2.32",
        "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)",
        "WhatsApp/2.24.1",
        "",  # no user agent at all
    ):
        r = client.get("/abc", headers={"User-Agent": agent})
        assert r.status_code == 302 and r.headers["Location"] == "https://example.com/a", (
            agent
        )  # they still get through
    assert client.head("/abc", headers=ua).status_code == 302  # a request for the headers only is not a visit
    assert counters(app) == (1, 8)
    # nothing but the two numbers is stored: no column could hold a user agent or an address
    with app.app_context():
        columns = {r["name"] for r in get_db().execute("PRAGMA table_info(links)")}
    assert columns == {
        "id",
        "slug",
        "target",
        "enabled",
        "visits",
        "bot_visits",
        "created_by",
        "created_at",
        "expires_at",
    }


def test_people_in_the_apps_of_social_networks_still_count(client, app):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="abc")
    for agent in (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 [FBAN/FBIOS]",
        "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 Chrome/130.0 Mobile Safari/537.36 Instagram 330.0",
        "Mozilla/5.0 (iPhone) AppleWebKit/605.1.15 Mobile/15E148 Twitter for iPhone",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:132.0) Gecko/20100101 Firefox/132.0",
    ):
        client.get("/abc", headers={"User-Agent": agent})
    assert counters(app) == (4, 0)


def test_rules_count_robots_apart_too(client, app):
    post(client, "/admin/rules", ADMIN, pattern="gh/*", target="https://github.com/{1}")
    client.get("/gh/x", headers={"User-Agent": BROWSER})
    client.get("/gh/x", headers={"User-Agent": "Pingdom.com_bot_version_1.4"})
    with app.app_context():
        row = get_db().execute("SELECT visits, bot_visits FROM rules").fetchone()
    assert (row["visits"], row["bot_visits"]) == (1, 1)


def test_an_older_database_gets_the_robot_column(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE links(id INTEGER PRIMARY KEY, slug TEXT, target TEXT, visits INTEGER NOT NULL DEFAULT 0);"
        "CREATE TABLE rules(id INTEGER PRIMARY KEY, pattern TEXT, visits INTEGER NOT NULL DEFAULT 0);"
        "INSERT INTO links(slug, target, visits) VALUES('a', 'https://e.com', 7);"
    )
    old.commit()
    old.close()
    create_app({"DATABASE": str(path), "SECRET_KEY": "t", "AUTH_MODE": "proxy"})
    after = sqlite3.connect(path)
    assert after.execute("SELECT visits, bot_visits FROM links").fetchone() == (7, 0)  # what was counted stays visits
    assert after.execute("SELECT bot_visits FROM rules").fetchall() == []
    after.close()


def test_the_bots_column_the_search_and_the_sort(client, app):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="aaa")
    post(client, "/admin/links", USER, target="https://example.com/b", slug="bbb")
    for _ in range(3):
        client.get("/bbb", headers={"User-Agent": "curl/8"})
    client.get("/aaa", headers={"User-Agent": BROWSER})
    assert slugs(client, USER, "?q=bots>0") == ["bbb"] and slugs(client, USER, "?q=bots=0") == ["aaa"]
    assert slugs(client, USER, "?q=sort_by=bots")[0] == "bbb"
    client.set_cookie("dero_cols", "slug,visits,bots")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert '<td class="col-visits num mono">1</td>' in html and '<td class="col-bots num mono">3</td>' in html
    assert re.search(r"Total visits</td><td class=\"num mono\">1</td><td class=\"num mono\">3</td>", flat(html))


def test_random_slug_and_duplicate(client):
    post(client, "/admin/links", USER, target="https://example.com")
    post(client, "/admin/links", USER, target="https://example.com/x", slug="dup")
    r = post(client, "/admin/links", USER, target="https://example.com/y", slug="dup")
    assert client.get("/dup").headers["Location"] == "https://example.com/x"
    assert r.status_code == 400 and "already taken" in r.get_data(as_text=True)


@pytest.mark.parametrize("bad", ["javascript:alert(1)", "ftp://x.y/z", "notaurl", "https://"])
def test_rejects_bad_urls(client, bad):
    post(client, "/admin/links", USER, target=bad, slug="bad")
    assert client.get("/bad").status_code == 404


def expire(app, slug):
    """Make an existing link expired (the form refuses to create one that already is)."""

    with app.app_context():
        conn = get_db()
        conn.execute("UPDATE links SET expires_at = '2000-01-01T23:59:59Z' WHERE slug = ?", (slug,))
        conn.commit()


def test_disable_and_expiry(client, app):
    post(client, "/admin/links", USER, target="https://example.com", slug="gone")
    assert client.get("/gone").status_code == 302
    expire(app, "gone")
    assert client.get("/gone").status_code == 404
    post(client, "/admin/links", USER, target="https://example.com", slug="off")
    assert client.get("/off").status_code == 302
    post(client, "/admin/links/2/toggle", USER)
    assert client.get("/off").status_code == 404


def test_ownership(client):
    post(client, "/admin/links", USER, target="https://example.com", slug="mine")
    assert post(client, "/admin/links/1/delete", USER2).status_code == 404
    assert client.get("/mine").status_code == 302
    assert post(client, "/admin/links/1/delete", ADMIN).status_code == 302
    assert client.get("/mine").status_code == 404


def test_nobody_reaches_other_peoples_links_or_settings(client, app):
    post(client, "/admin/links", USER, target="https://secret.example/private", slug="mine")
    link = link_row(app, "mine")["id"]
    for action in ("toggle", "delete", "update"):
        r = post(client, f"/admin/links/{link}/{action}", USER2, target="https://evil.example/", slug="stolen")
        assert r.status_code == 404, action
    row = link_row(app, "mine")
    assert row["target"] == "https://secret.example/private" and row["enabled"] == 1
    assert "mine" not in slugs(client, USER2) and "mine" not in slugs(client, USER2, "?q=created_by=alice")
    assert "https://secret.example/private" not in client.get("/admin/", headers=USER2).get_data(as_text=True)
    # the rules, the fallback and their forms are for admins only; nothing changes
    for path in (
        "/admin/rules/1/priority",
        "/admin/rules/1/toggle",
        "/admin/rules/1/delete",
        "/admin/settings/fallback",
    ):
        assert post(client, path, USER2, priority="1", fallback_url="https://evil.example/").status_code == 403, path
    with app.app_context():
        assert get_setting("fallback_url") in (None, "")


def test_pages_cannot_be_framed_and_only_load_their_own_files(client):
    for r in (client.get("/admin/", headers=USER), client.get("/nothing")):
        assert r.headers["X-Frame-Options"] == "DENY"
        csp = r.headers["Content-Security-Policy"]
        assert "default-src 'self'" in csp and "frame-ancestors 'none'" in csp and "script-src" not in csp


def test_rules_admin_only(client):
    assert client.get("/admin/rules", headers=USER).status_code == 403
    assert post(client, "/admin/rules", USER, pattern="x", target="https://e.com").status_code == 403


def test_glob_rules_priority_and_fallback(client):
    post(client, "/admin/rules", ADMIN, pattern="gh/*", target="https://github.com/{1}", priority="50")
    post(client, "/admin/rules", ADMIN, pattern="gh/**", target="https://example.com/all/{1}", priority="10")
    assert client.get("/gh/foo").headers["Location"] == "https://example.com/all/foo"  # lower number wins
    post(client, "/admin/rules/1/priority", ADMIN, priority="1")
    assert client.get("/gh/foo").headers["Location"] == "https://github.com/foo"
    assert client.get("/gh/foo/bar").headers["Location"] == "https://example.com/all/foo/bar"
    assert client.get("/nothing").status_code == 404
    post(client, "/admin/settings/fallback", ADMIN, fallback_url="https://example.com/rick")
    assert client.get("/nothing").headers["Location"] == "https://example.com/rick"
    assert client.get("/").headers["Location"] == "https://example.com/rick"


def test_exact_link_beats_rule(client):
    post(client, "/admin/rules", ADMIN, pattern="**", target="https://example.com/{1}")
    post(client, "/admin/links", USER, target="https://real.example", slug="abc")
    assert client.get("/abc").headers["Location"] == "https://real.example"


def test_regex_rule_and_timeout(client):
    post(client, "/admin/rules", ADMIN, pattern=r"v(\d+)", match_type="regex", target="https://e.com/ver/{1}")
    assert client.get("/v42").headers["Location"] == "https://e.com/ver/42"
    post(
        client, "/admin/rules", ADMIN, pattern=r"(a+)+$", match_type="regex", target="https://e.com/evil", priority="1"
    )

    t = time.time()
    assert client.get("/" + "a" * 40 + "!").status_code == 404  # catastrophic pattern is cut off
    assert time.time() - t < 2


def test_rule_validation(client):
    post(client, "/admin/rules", ADMIN, pattern="a/*", target="https://e.com/{2}")  # placeholder > groups
    post(client, "/admin/rules", ADMIN, pattern="(", match_type="regex", target="https://e.com")
    post(client, "/admin/rules", ADMIN, pattern="b", target="javascript:alert(1)")
    assert client.get("/a/x").status_code == 404 and client.get("/b").status_code == 404


def test_target_placeholder_is_escaped(client):
    post(client, "/admin/rules", ADMIN, pattern="q/*", target="https://e.com/s?q={1}")
    assert client.get("/q/a b").headers["Location"] == "https://e.com/s?q=a%20b"


def test_admin_slug_reserved(client):
    r = post(client, "/admin/links", USER, target="https://example.com", slug="admin")
    assert r.status_code == 400 and '<code class="slug">admin</code> is reserved by dero.' in r.get_data(as_text=True)
    assert client.get("/admin").status_code in (301, 308, 404)  # the UI, never a short link


def test_custom_admin_path(tmp_path):
    app = create_app(
        {"DATABASE": str(tmp_path / "c.db"), "SECRET_KEY": "t", "ADMIN_PATH": "manage", "AUTH_MODE": "proxy"}
    )
    c = app.test_client()
    assert c.get("/manage/", headers=USER).status_code == 200
    assert c.get("/admin/", headers=USER).status_code == 404


# ---------------------------------------------------------------- basic auth


def basic(user, pw):
    return {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}


@pytest.fixture
def bclient(tmp_path):
    users = tmp_path / "users.txt"
    users.write_text(
        "# comment\n"
        + make_line("alice", "user", "alice-password")
        + "\n"
        + make_line("root", "admin", "root-password")
        + "\n"
        + "garbage line\n"
    )
    app = create_app({"DATABASE": str(tmp_path / "b.db"), "SECRET_KEY": "t", "USERS_FILE": str(users)})
    return app.test_client()


def test_basic_requires_credentials(bclient):
    r = bclient.get("/admin/")
    assert r.status_code == 401 and "Basic" in r.headers["WWW-Authenticate"]
    assert bclient.get("/admin/", headers=basic("alice", "wrong-password")).status_code == 401
    assert bclient.get("/admin/", headers=basic("nobody", "alice-password")).status_code == 401
    assert bclient.get("/admin/", headers=basic("alice", "alice-password")).status_code == 200


def test_basic_roles_and_creator(bclient):
    a, r = basic("alice", "alice-password"), basic("root", "root-password")
    post(bclient, "/admin/links", a, target="https://example.com", slug="x")
    assert bclient.get("/x").status_code == 302  # short links stay public
    assert bclient.get("/admin/rules", headers=a).status_code == 403  # users can't manage rules
    assert bclient.get("/admin/rules", headers=r).status_code == 200
    assert "alice" in bclient.get("/admin/", headers=r).get_data(as_text=True)


def test_basic_csrf_still_enforced(bclient):
    h = basic("alice", "alice-password")
    assert bclient.post("/admin/links", headers=h, data={"target": "https://example.com"}).status_code == 400


def test_basic_no_users_file_denies_everyone(tmp_path):
    app = create_app({"DATABASE": str(tmp_path / "n.db"), "SECRET_KEY": "t", "USERS_FILE": str(tmp_path / "none")})
    assert app.test_client().get("/admin/", headers=basic("a", "b")).status_code == 401


def test_passwd_cli(tmp_path, monkeypatch):
    f = tmp_path / "u.txt"
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("a-long-password\n"))
    assert passwd_main(["bob", "--role", "admin", "--password-stdin", "--file", str(f)]) == 0
    name, role, pwhash = f.read_text().strip().split(":", 2)
    assert (name, role) == ("bob", "admin") and pwhash.startswith("scrypt:")
    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("short\n"))
    assert passwd_main(["bob", "--password-stdin"]) == 1


def test_auth_none_everyone_is_admin(tmp_path):
    app = create_app({"DATABASE": str(tmp_path / "x.db"), "SECRET_KEY": "t", "AUTH_MODE": "none", "NONE_USER": "me"})
    c = app.test_client()
    assert c.get("/admin/").status_code == 200 and c.get("/admin/rules").status_code == 200
    post(c, "/admin/links", {}, target="https://example.com", slug="n")
    assert c.get("/n").status_code == 302
    assert "me" in c.get("/admin/").get_data(as_text=True)
    assert c.post("/admin/links", data={"target": "https://example.com"}).status_code == 400  # CSRF still on


def test_unknown_auth_mode_rejected(tmp_path):
    with pytest.raises(RuntimeError):
        create_app({"DATABASE": str(tmp_path / "y.db"), "SECRET_KEY": "t", "AUTH_MODE": "magic"})


def test_static_slug_reserved_and_assets_served(client):
    post(client, "/admin/links", USER, target="https://example.com", slug="static")
    assert client.get("/static").status_code == 404
    assert client.get("/static/style.css").status_code == 200


# ---------------------------------------------------------------- sorting / filtering
def seed_links(client, app):
    post(client, "/admin/links", USER, target="https://example.com/apple", slug="aaa")
    post(client, "/admin/links", USER, target="https://example.com/banana", slug="bbb")
    post(client, "/admin/links", USER2, target="https://other.org/cherry", slug="ccc")
    post(client, "/admin/links", USER, target="https://example.com/old", slug="old")
    expire(app, "old")
    for _ in range(3):
        client.get("/bbb")
    client.get("/aaa")
    post(client, "/admin/links/1/toggle", USER)  # disable "aaa"


def slugs(client, headers, query=""):
    html = client.get("/admin/" + query, headers=headers).get_data(as_text=True)
    html = html[html.index('id="links-results"') :]  # not the slug boxes of a notice above the table
    return re.findall(r'class="slug">([a-z0-9]+)</code>', html)


def test_sorting(client, app):
    seed_links(client, app)
    assert slugs(client, ADMIN, "?sort=slug&dir=asc") == ["aaa", "bbb", "ccc", "old"]
    assert slugs(client, ADMIN, "?sort=slug&dir=desc") == ["old", "ccc", "bbb", "aaa"]
    assert slugs(client, ADMIN, "?sort=visits&dir=desc")[0] == "bbb"
    assert slugs(client, ADMIN, "?sort=expires&dir=asc")[0] == "old"  # rows without expiry come last
    assert slugs(client, ADMIN, "?sort=bogus; DROP TABLE links&dir=sideways")  # invalid values fall back to the default
    assert slugs(client, ADMIN, "?order=slug:desc") == ["old", "ccc", "bbb", "aaa"]  # the dropdown
    assert slugs(client, ADMIN, "?order=nonsense")


def test_filtering(client, app):
    seed_links(client, app)
    assert slugs(client, ADMIN, "?q=cherry") == ["ccc"]
    assert slugs(client, ADMIN, "?q=BOB") == ["ccc"]  # creator, case-insensitive
    assert slugs(client, ADMIN, "?status=disabled") == ["aaa"]
    assert slugs(client, ADMIN, "?status=expired") == ["old"]
    assert sorted(slugs(client, ADMIN, "?status=active")) == ["bbb", "ccc"]
    assert slugs(client, ADMIN, "?owner=bob") == ["ccc"]
    assert slugs(client, ADMIN, "?q=%25") == []  # % is literal, not a wildcard
    assert "No links match." in client.get("/admin/?q=zzz", headers=ADMIN).get_data(as_text=True)


def test_filters_never_expose_other_users_links(client, app):
    seed_links(client, app)
    assert "ccc" not in slugs(client, USER)
    assert "ccc" not in slugs(client, USER, "?owner=bob&q=cherry")
    assert slugs(client, USER2, "?owner=alice") == ["ccc"]


def test_toggle_returns_to_same_view_only(client, app):
    seed_links(client, app)
    r = post(client, "/admin/links/2/toggle", USER, back="/admin/?status=active&sort=slug")
    assert r.headers["Location"] == "/admin/?status=active&sort=slug"
    for evil in ("https://evil.example/", "//evil.example/", "/other", "/admin\\evil"):
        assert post(client, "/admin/links/2/toggle", USER, back=evil).headers["Location"] == "/admin/"


# ---------------------------------------------------------------- form errors stay in the form
def test_failed_create_keeps_input_and_shows_error_in_the_card(client):
    post(client, "/admin/links", USER, target="https://example.com/x", slug="taken")
    r = post(
        client, "/admin/links", USER, target="https://example.com/mine?a=1&b=2", slug="taken", expires_at="2031-05-06"
    )
    html = r.get_data(as_text=True)
    assert r.status_code == 400
    # what was typed is still in the fields
    assert 'value="https://example.com/mine?a=1&amp;b=2"' in html
    assert (
        re.search(r'<input name="slug"[^>]*class="url-input"[^>]*value="taken"', html)
        and '<option value="slug" selected>' in html
    )  # "Custom slug" restored
    assert 'value="2031-05-06"' in html
    # the message is inside the "New link" card (before the "links" card), next to the offending field
    card = html[html.index("New link") : html.index("Slugs are served from")]
    assert '<code class="slug">taken</code> is already taken. Choose another slug.' in card and 'role="alert"' in card
    assert re.search(r'name="slug"[^>]*aria-invalid="true"', html) and 'name="target"' in html
    assert not re.search(r'name="target"[^>]*aria-invalid', html)
    # ... and not in the page-level flash area
    assert 'class="flash' not in html


def test_each_field_error_is_tagged_and_nothing_is_created(client):
    for data, field in [
        ({"target": "javascript:alert(1)"}, "target"),
        ({"target": "https://example.com", "slug": "bad slug!"}, "slug"),
        ({"target": "https://example.com", "slug": "static"}, "slug"),
        ({"target": "https://example.com", "expires_at": "31/12/2030"}, "expires_at"),
    ]:
        r = post(client, "/admin/links", USER, **data)
        html = r.get_data(as_text=True)
        assert r.status_code == 400
        assert re.search(rf'name="{field}"[^>]*aria-invalid="true"', html), data
        for key, value in data.items():  # input is preserved
            assert f'value="{value}"' in html, (data, key)
    assert "No links yet." in client.get("/admin/", headers=USER).get_data(as_text=True)


def test_success_message_is_shown_in_the_card_and_cleared_form(client):
    r = post(client, "/admin/links", USER, target="https://example.com", slug="fine")
    assert r.status_code == 302
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    card = html[html.index("New link") : html.index("Slugs are served from")]
    assert "Link created" in card and 'class="form-ok"' in card and 'class="flash' not in html
    assert "form-ok" not in client.get("/admin/", headers=USER).get_data(as_text=True)  # shown once


def test_row_actions_after_failed_create_still_work(client):
    post(client, "/admin/links", USER, target="https://example.com", slug="one")
    html = post(client, "/admin/links", USER, target="nope").get_data(as_text=True)
    assert 'name="back" value="/admin/"' in html  # not "/admin/links", which has no GET route


# ---------------------------------------------------------------- base URL, row layout
def test_base_url_is_used_for_display_and_copy(tmp_path):
    app = create_app(
        {
            "DATABASE": str(tmp_path / "u.db"),
            "SECRET_KEY": "t",
            "AUTH_MODE": "proxy",
            "BASE_URL": "https://s.example.com/",
        }
    )
    c = app.test_client()
    post(c, "/admin/links", USER, target="https://example.com", slug="abc")
    html = c.get("/admin/", headers=USER).get_data(as_text=True)
    assert 'data-copy="https://s.example.com/abc"' in html and 'href="https://s.example.com/abc"' in html
    assert (
        "<code>s.example.com</code>" in html
        and 'Link created <code class="urlbox"><span class="base">s.example.com/</span><code class="slug">abc</code>'
        in html
    )
    assert "localhost" not in html


@pytest.mark.parametrize(
    "bad", ["s.example.com", "ftp://s.example.com", "https://s.example.com/x", "https://s.example.com/?a=1"]
)
def test_invalid_base_url_is_rejected(tmp_path, bad):
    with pytest.raises(RuntimeError):
        create_app({"DATABASE": str(tmp_path / "u.db"), "SECRET_KEY": "t", "AUTH_MODE": "proxy", "BASE_URL": bad})


def test_base_url_defaults_to_request_host(client):
    post(client, "/admin/links", USER, target="https://example.com", slug="abc")
    assert 'data-copy="http://localhost/abc"' in client.get("/admin/", headers=USER).get_data(as_text=True)


def test_row_layout_copy_beside_link_delete_in_details(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    row = html[html.index('<tr class="item') : html.index('<tr class="detail"')]
    detail = html[html.index('<tr class="detail"') : html.index("</tbody>")]
    assert row.count("data-copy") == 2 and 'class="actions"' not in row and "/delete" not in row
    # every link gets "open" first, then "copy"
    for what in ("slug", "target"):
        assert row.count(f'aria-label="Open {what}"') == 1 and row.count(f'aria-label="Copy {what}"') == 1
        assert row.index(f'aria-label="Open {what}"') < row.index(f'aria-label="Copy {what}"')
    assert "/delete" in detail and "</svg>Delete</button>" in detail
    assert 'id="links-results"' in html and 'id="live-toggle"' in html and 'id="filter-live"' not in html


def test_an_already_expired_link_can_be_created(client):
    """The form warns about a past expiry date; the server lets it through."""

    yesterday = (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat()
    r = post(client, "/admin/links", USER, target="https://example.com/x", slug="late", expires_at=yesterday)
    assert r.status_code == 302
    assert client.get("/late").status_code == 404  # expired, so it doesn't redirect
    html = flat(client.get("/admin/", headers=USER).get_data(as_text=True))
    assert (
        re.search(
            r'<span class="expired-mark" data-expired="[^"]+" role="img" aria-label="Expired on \d{4}-\d\d-\d\d"', html
        )
        and 'class="badge"' not in html
    )
    assert not any(
        " min=" in tag for tag in re.findall(r'<input[^>]*type="date"[^>]*>', html)
    )  # past days are selectable


# ---------------------------------------------------------------- regressions: Clear button / swapped fragment
def test_swapped_fragment_contains_no_style(client):
    """The page JS swaps #links-results into the live page; a <noscript><style> in it would open every details row."""
    post(client, "/admin/links", USER, target="https://example.com", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    fragment = html[html.index('id="links-results"') : html.index("</section>", html.index('id="links-results"'))]
    assert "<style" not in fragment
    assert "tr.detail[hidden]" in html and html.index("<noscript><style>") < html.index('id="links-results"')


def test_reset_button_is_disabled_not_hidden(client):
    post(client, "/admin/links", USER, target="https://example.com", slug="abc")
    plain = client.get("/admin/", headers=USER).get_data(as_text=True)
    filtered = client.get("/admin/?q=abc", headers=USER).get_data(as_text=True)
    for html, state in ((plain, "true"), (filtered, "false")):
        tag = re.search(r'<a class="btn reset-right" id="reset-filters"[^>]*>', html).group(0)
        assert f'aria-disabled="{state}"' in tag and " hidden" not in tag


def test_delete_uses_the_custom_dialog_not_window_confirm(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    post(client, "/admin/rules", ADMIN, pattern="gh/*", target="https://github.com/{1}")
    links = client.get("/admin/", headers=USER).get_data(as_text=True)
    rules = client.get("/admin/rules", headers=ADMIN).get_data(as_text=True)
    for html in (links, rules):
        assert "confirm(" not in html and "onsubmit" not in html
        assert '<dialog id="confirm"' in html and html.index('id="confirm-yes"') < html.index(
            'value="no"'
        )  # accept first (left)
    assert 'data-confirm-name="http://localhost/abc"' in links and 'data-confirm-name="gh/*"' in rules


# ---------------------------------------------------------------- open + copy icons everywhere, expiry editing
def test_every_link_has_open_then_copy(tmp_path):
    app = create_app(
        {
            "DATABASE": str(tmp_path / "l.db"),
            "SECRET_KEY": "t",
            "AUTH_MODE": "proxy",
            "BASE_URL": "https://s.example.com",
        }
    )
    c = app.test_client()
    post(c, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = c.get("/admin/", headers=USER).get_data(as_text=True)
    # the "created" notification, the row, and the details panel
    notice = html[html.index('class="form-ok"') : html.index("</p>", html.index('class="form-ok"'))]
    assert '<span class="base">s.example.com/</span><code class="slug">abc</code>' in notice
    sections = {
        "notice": notice,
        "row": html[html.index('<tr class="item') : html.index('<tr class="detail"')],
        "details": html[html.index('<tr class="detail"') : html.index("</tbody>")],
    }
    for name, part in sections.items():
        opens = [m.start() for m in re.finditer(r'class="mini" href="[^"]+" target="_blank"', part)]
        copies = [m.start() for m in re.finditer(r'class="mini copy" data-copy="', part)]
        assert opens and len(opens) == len(copies), name
        assert all(o < c_ for o, c_ in zip(opens, copies)), name  # open, then copy
        assert all(c_ - o < 400 for o, c_ in zip(opens, copies)), name  # directly next to each other
    assert len(re.findall(r'data-copy="', sections["notice"])) == 1
    assert (
        len(re.findall(r'data-copy="', sections["row"])) == 2
        and len(re.findall(r'data-copy="', sections["details"])) == 2
    )


def edit(client, app, which, headers=USER, **over):
    """POST the edit form of the link `which` (by slug) the way the browser does:
    target, slug and expiry are always sent."""
    row = link_row(app, which)
    data = {"target": row["target"], "slug": row["slug"], "expires_at": (row["expires_at"] or "")[:10]}
    data.update(over)
    return post(client, f"/admin/links/{row['id']}/update", headers, **data)


def link_row(app, slug):

    with app.app_context():
        return get_db().execute("SELECT * FROM links WHERE slug = ?", (slug,)).fetchone()


def test_change_expiry_of_an_existing_link(client, app):

    today = datetime.now(timezone.utc).date()
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    day = (today + timedelta(days=10)).isoformat()
    r = edit(client, app, "abc", expires_at=day, back="/admin/?status=active")
    assert r.status_code == 302 and r.headers["Location"] == "/admin/?status=active"
    assert link_row(app, "abc")["expires_at"] == f"{day}T23:59:59Z"
    assert day in client.get("/admin/", headers=USER).get_data(as_text=True)
    # empty value removes the expiry again
    edit(client, app, "abc", expires_at="")
    assert link_row(app, "abc")["expires_at"] is None


def test_expiry_edit_reactivates_an_expired_link(client, app):

    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    expire(app, "abc")
    assert client.get("/abc").status_code == 404
    day = (datetime.now(timezone.utc).date() + timedelta(days=3)).isoformat()
    edit(client, app, "abc", expires_at=day)
    assert client.get("/abc").status_code == 302


def test_expiry_edit_rejects_bad_dates_and_other_users(client, app):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    before = link_row(app, "abc")["expires_at"]
    for bad, message in (("31/12/2030", "as a date"), ("tomorrow", "as a date")):
        r = edit(client, app, "abc", expires_at=bad)
        assert r.status_code == 302
        assert link_row(app, "abc")["expires_at"] == before
        assert message in client.get("/admin/", headers=USER).get_data(as_text=True)  # shown once, then gone
    assert edit(client, app, "abc", headers=USER2, expires_at="2099-01-01").status_code == 404
    assert edit(client, app, "abc", headers=ADMIN, expires_at="2099-01-01").status_code == 302
    assert link_row(app, "abc")["expires_at"] == "2099-01-01T23:59:59Z"


# ---------------------------------------------------------------- details layout, brand, icon spacing
def test_details_order_full_url_and_expiry_switch(client, app):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="plain")
    post(client, "/admin/links", USER, target="https://example.com/u", slug="dated", expires_at="2099-01-01")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    details = {m.group(1): m.group(0) for m in re.finditer(r'<tr class="detail" id="d(\d+)".*?</tr>', html, re.S)}
    plain, dated = details["1"], details["2"]
    order = [plain.index(f"<dt>{t}</dt>") for t in ("Created by", "Created", "Expires", "Target", "Short link")]
    assert order == sorted(order)  # what the collapsed row doesn't show comes first
    assert (
        '<span class="slug-prefix">localhost/</span>' in plain
    )  # the address without its protocol, then the editable slug
    assert re.search(r'name="slug" form="x1"[^>]*value="plain"', plain) and re.search(
        r'name="target" form="x1"[^>]*value="https://example.com/t"', plain
    )
    assert "hint-inline" not in plain and "Never expires" not in plain  # no explanation text any more
    # the switch controls the date field: off = disabled (and therefore not sent), on = required
    assert 'class="expiry-switch"' in plain and re.search(r'name="expires_at"[^>]*\bdisabled\b', plain)
    assert (
        'class="expiry-switch"' in dated
        and "checked" in dated
        and re.search(r'name="expires_at"[^>]*\brequired\b', dated)
    )


def test_collapsed_row_shows_slug_without_slash_as_code(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    row = client.get("/admin/", headers=USER).get_data(as_text=True)
    row = row[row.index('<tr class="item') : row.index('<tr class="detail"')]
    assert '<code class="slug">abc</code>' in row and '<span class="url truncate"' in row
    assert ">/abc<" not in row


def test_disabled_date_clears_the_expiry(client, app):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc", expires_at="2099-01-01")
    link_id = link_row(app, "abc")["id"]
    assert link_row(app, "abc")["expires_at"]
    post(
        client, f"/admin/links/{link_id}/update", USER, target="https://example.com/t", slug="abc"
    )  # a disabled date is not submitted at all
    assert link_row(app, "abc")["expires_at"] is None


def test_icons_share_one_wrapper_and_header_has_tagline(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    copies = html.count('data-copy="') - 1  # (the share button next to Search copies too, outside a link's actions)
    assert html.count('class="link-actions"') == copies >= 4
    assert '<span class="tagline">URL Shortener</span>' in html
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert (
        css_rule(css, ".tagline")["font"] == "600 0.625rem/1 var(--font-text)"
    )  # 10px Geist (at the root size of 16px)


# ---------------------------------------------------------------- column order, no-reload hooks
def test_row_columns_chevron_switch_slug(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    head = html[html.index("<thead>") : html.index("</thead>")]
    assert re.match(r"<thead><tr>\s*<th></th><th></th>\s*<th", head)  # two empty headers, then "Short link"
    assert len(re.findall(r"<th[ >]", head)) == 5
    row = html[html.index('<tr class="item') : html.index('<tr class="detail"')]
    assert re.findall(r"<td class=\"([^\"]*)\">", row) == [
        "narrow lead",
        "narrow",
        "col-slug nowrap",
        "col-target target",
        "col-visits num mono",
    ]
    cells = row.split("</td>")
    assert 'class="mini expand"' in cells[0] and 'class="slug"' not in cells[0]  # chevron alone, first
    assert 'class="row-switch"' in cells[1] and "toggle" in cells[1]  # enable switch second
    assert 'class="slug"' in cells[2]  # then the short link


def test_forms_are_wired_for_updates_without_reloads(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    post(client, "/admin/rules", ADMIN, pattern="gh/*", target="https://github.com/{1}")
    links = client.get("/admin/", headers=USER).get_data(as_text=True)
    rules = client.get("/admin/rules", headers=ADMIN).get_data(as_text=True)
    for html in (links, rules):
        assert 'id="flashes"' not in html and ".submit()" not in html and "onchange" not in html
    assert 'id="links-results"' in links and 'id="new-link-notices"' in links and 'id="new-link-error"' in links
    assert 'id="rules-results"' in rules and "data-reset-on-success" in rules
    app_js = js_source(client)
    assert "requestSubmit" in app_js and "swapRegion" in app_js and "form.submit()" not in app_js


# ---------------------------------------------------------------- notices live in their own card
def notice_box(html, scope):
    start = html.index(f'id="{scope}-notices"')
    return html[start : html.index("</div>", start)]


def link_note(client, link_id, html=None):
    """The text of the notice in a link's details, tags removed."""
    html = html or client.get("/admin/", headers=USER).get_data(as_text=True)
    box = notice_box(html, f"link-{link_id}").split(">", 1)[1]
    return html_lib.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", box))).strip()


def test_messages_appear_in_the_card_they_belong_to(client, app):

    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    link_id = link_row(app, "abc")["id"]
    day = (datetime.now(timezone.utc).date() + timedelta(days=5)).isoformat()

    edit(client, app, "abc", expires_at=day)
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert f"Link abc updated · expires {day}" in link_note(client, link_id, html) and 'class="form-ok"' in notice_box(
        html, f"link-{link_id}"
    )
    assert 'id="flashes"' not in html and 'class="flash' not in html
    assert "updated" not in notice_box(html, "new-link")

    edit(client, app, "abc", expires_at="31/12/2030")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert "as a date" in link_note(client, link_id, html) and 'class="form-error"' in notice_box(
        html, f"link-{link_id}"
    )

    post(client, "/admin/rules", ADMIN, pattern="x", target="javascript:alert(1)")
    html = client.get("/admin/rules", headers=ADMIN).get_data(as_text=True)
    assert "http" in notice_box(html, "rules") and 'class="form-error"' in notice_box(html, "rules")
    assert notice_box(html, "fallback").count("<p") == 0

    post(client, "/admin/settings/fallback", ADMIN, fallback_url="https://example.com/oops")
    html = client.get("/admin/rules", headers=ADMIN).get_data(as_text=True)
    assert "Fallback saved<" in notice_box(html, "fallback") and notice_box(html, "rules").count("<p") == 0
    post(client, "/admin/settings/fallback", ADMIN, fallback_url="nope")
    html = client.get("/admin/rules", headers=ADMIN).get_data(as_text=True)
    assert 'class="form-error"' in notice_box(html, "fallback")


def test_only_the_compact_short_link_is_highlighted(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    table = html[html.index("<tbody>") : html.index("</tbody>")]
    assert table.count("<code") == 1 and '<code class="slug">' in table  # chip for the compact slug only
    assert '<span class="url' in table


def test_unusual_url_warning_is_wired(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert 'id="new-link-submit"' in html and "</svg>Create</button>" in html and "novalidate" in html
    js = js_source(client)
    assert "function unusualUrl" in js and "data-warn" in js and "again to ${verb" in js  # the button keeps its verb
    assert "markSubmit" not in js and "new-link-submit use" not in js  # ... and its icon
    css = client.get("/static/style.css").get_data(as_text=True)
    assert ".form-warn" in css and "--warn" in css and "input[data-warn]:focus" in css


# ---------------------------------------------------------------- details grid and buttons
def test_details_layout_buttons_and_edit_form(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    d = html[html.index('<tr class="detail"') : html.index("</tbody>")]
    # two flexible rows: the facts first, then the two editable fields
    rows = re.findall(r'<dl class="details-row">(.*?)</dl>', d, re.S)
    assert [re.findall(r"<dt>([^<]+)</dt>", r) for r in rows] == [
        ["Created by", "Created", "Expires"],
        ["Target", "Short link"],
    ]
    assert "Save" not in d
    # one form for everything editable; Update belongs to it through the form attribute
    assert re.search(
        r'<form id="x1"[^>]*class="inline-form edit-form" novalidate', d
    )  # messages appear in the card, not as tooltips
    assert (
        d.count('form="x1"') == 3
        and re.search(r'name="target" form="x1"', d)
        and re.search(r'name="slug" form="x1"', d)
    )
    assert re.search(
        r'<button type="submit" form="x1" class="btn small" disabled><svg[^>]*>.*?</svg>Update</button>', d
    )
    assert re.search(
        r'<button type="button" class="btn small" data-discard="x1" hidden disabled>'
        r"<svg[^>]*>.*?</svg>Discard</button>",
        d,
    )
    # order: Delete, Discard, Update
    assert d.index("Delete</button>") < d.index("data-discard") < d.index('form="x1" class="btn small"')
    css = client.get("/static/style.css").get_data(as_text=True)
    assert css_rule(css, ".link-actions")["gap"] == "1px"
    assert (
        css_rule(css, ".details-row").items() >= {"display": "flex", "flex-wrap": "wrap"}.items()
        and "repeat(6, minmax(0, 1fr))" not in css
    )  # no fixed grid
    assert css_rule(css, "tr.detail td")["padding"] == "var(--box-pad)"  # margins around the details
    js = js_source(client)
    assert "function syncEdit" in js and "data-discard" in js and "function linkProblem" in js


# ---------------------------------------------------------------- one button language
def all_buttons(html):
    return re.findall(r'<(button|a) ([^>]*class="btn[ "][^>]*)>(.*?)</\1>', html, re.S)


def test_every_button_has_an_icon_and_a_single_verb(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    post(client, "/admin/rules", ADMIN, pattern="gh/*", target="https://github.com/{1}")
    pages = [
        client.get("/admin/", headers=USER).get_data(as_text=True),
        client.get("/admin/rules", headers=ADMIN).get_data(as_text=True),
    ]
    seen = set()
    for html in pages:
        buttons = all_buttons(html)
        assert len(buttons) >= 6
        for _tag, _attrs, inner in buttons:
            assert "<svg" in inner, inner  # every button has an icon
            words = re.sub(r"<[^>]+>", " ", inner).split()
            assert len(words) <= 1, words  # ... and a single word (icon-only buttons have none)
            seen.update(words)
    assert {"Create", "Reset", "Update", "Discard", "Delete", "Add", "Save", "Set", "Cancel"} <= seen | {"Cancel"}
    assert (
        "Discard changes" not in "".join(pages)
        and "Delete link</button>" not in "".join(pages)
        and "Add rule</button>" not in "".join(pages)
    )


def test_details_buttons_neutral_except_the_red_delete(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    css = client.get("/static/style.css").get_data(as_text=True)
    assert css_rule(css, ".btn.danger")["color"] == "var(--err)"  # delete buttons are red again
    assert re.search(
        r"\.btn\.solid-danger \{[^}]*background: var\(--err\)", css
    )  # ... also the dialog's confirm button
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    actions = html[html.index('class="detail-actions"') : html.index("</tr>", html.index('class="detail-actions"'))]
    classes = re.findall(r'<button [^>]*class="(btn[^"]*)"', actions)
    assert classes == ["btn small danger", "btn small", "btn small"]  # Delete: red; Discard, Update: neutral
    assert 'class="btn solid-danger" id="confirm-yes"' in html


def test_details_row_uses_the_full_width_and_has_no_empty_cells(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    detail = html[html.index('<tr class="detail"') : html.index("</tr>", html.index('<tr class="detail"'))]
    assert re.findall(r"<td[^>]*>", detail) == ['<td colspan="5">']  # no leading empty columns


# ---------------------------------------------------------------- editing target and short link
def test_edit_target_and_slug(client, app):
    post(client, "/admin/links", USER, target="https://example.com/old", slug="abc")
    for _ in range(3):
        client.get("/abc")
    r = edit(client, app, "abc", target="https://example.com/new?x=1", slug="renamed", back="/admin/?sort=slug")
    assert r.status_code == 302 and r.headers["Location"] == "/admin/?sort=slug"
    row = link_row(app, "renamed")
    assert (
        row["target"] == "https://example.com/new?x=1" and row["visits"] == 3 and row["created_by"] == "alice"
    )  # same link, just renamed
    assert client.get("/abc").status_code == 404  # the old short link is gone
    assert client.get("/renamed").headers["Location"] == "https://example.com/new?x=1"
    note = link_note(client, row["id"])
    assert (
        "Link renamed updated · slug changed · target changed to https://example.com/new?x=1" in note
        and "was" not in note
    )  # the new short link, then what changed


def test_edit_rejections_keep_the_link_unchanged(client, app):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="aaa")
    post(client, "/admin/links", USER, target="https://example.com/b", slug="bbb")
    cases = [
        ({"slug": "bbb"}, "already taken"),
        ({"slug": "static"}, "reserved"),
        ({"slug": "admin"}, "reserved"),
        ({"slug": "bad slug!"}, "A slug can use letters"),
        ({"slug": ""}, "A slug can use letters"),
        ({"target": "javascript:alert(1)"}, "http:// or https://"),
        ({"target": ""}, "http:// or https://"),
    ]
    for over, message in cases:
        assert edit(client, app, "aaa", **over).status_code == 302
        row = link_row(app, "aaa")
        assert message in link_note(client, row["id"]), over
        assert (row["slug"], row["target"]) == ("aaa", "https://example.com/a")


def test_edit_permissions(client, app):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="aaa")
    assert edit(client, app, "aaa", headers=USER2, slug="stolen").status_code == 404
    assert link_row(app, "aaa") is not None
    assert edit(client, app, "aaa", headers=ADMIN, slug="by-admin").status_code == 302
    assert link_row(app, "by-admin")["created_by"] == "alice"


def test_past_expiry_dates_are_accepted_when_editing(client, app):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="aaa")
    expire(app, "aaa")
    assert edit(client, app, "aaa", target="https://example.com/fixed").status_code == 302  # unchanged past date: fine
    row = link_row(app, "aaa")
    assert row["target"] == "https://example.com/fixed" and row["expires_at"] == "2000-01-01T23:59:59Z"
    edit(client, app, "aaa", expires_at="2000-02-02")  # another past date: the page warns, the server accepts
    assert link_row(app, "aaa")["expires_at"] == "2000-02-02T23:59:59Z"


# ---------------------------------------------------------------- delete dialog
def test_delete_dialog_shows_both_urls_alike_with_an_arrow(client):
    html = flat(client.get("/admin/", headers=USER).get_data(as_text=True))
    p = html[html.index('id="confirm-text"') : html.index("</p>", html.index('id="confirm-text"'))]
    assert re.search(
        r'<span id="confirm-name"></span><svg class="icon"[^>]*><use href="[^"]*#arrow"/></svg>'
        r'<span id="confirm-detail"></span>',
        p,
    )
    css = client.get("/static/style.css").get_data(as_text=True)
    assert css_rule(css, ".confirm-urls code.slug")["font-size"] == "var(--slug-size)" and "rotate(90deg)" in css
    assert (
        css_rule(css, ".slug-group input.url-input")["font-family"] == "var(--font-mono)"
    )  # only the slug field is mono
    assert "→" not in js_source(client)  # the arrow is an icon now


def test_created_time_is_a_localizable_element_with_the_utc_original_as_tooltip(client, app):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    created = link_row(app, "abc")["created_at"]  # e.g. 2026-11-25T09:07:53Z
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    original = created.replace("T", " ").replace("Z", " UTC")
    assert (
        f'<time class="localtime" datetime="{created}" title="{original}">{created[:16].replace("T", " ")}</time>'
        in html
    )  # date and time without JavaScript, the UTC moment on hover
    js = js_source(client)
    assert "function localizeTimes" in js and js.count("localizeTimes()") >= 2  # on load and after table swaps


# ---------------------------------------------------------------- slug generator


def created_slug(client, headers=USER, **data):
    """Create a link and return the slug the server picked."""
    r = post(client, "/admin/links", headers, target="https://example.com/g", **data)
    assert r.status_code == 302, r.get_data(as_text=True)[:300]
    return re.search(
        r"data-copy=\"http://localhost/([^\"]+)\"", client.get("/admin/", headers=headers).get_data(as_text=True)
    ).group(1)


def test_generate_with_the_default_alphabet(client):
    assert not set("il1o0") & set(ALPHABETS["default"])  # no look-alikes
    seen = set()
    for _ in range(15):
        slug = created_slug(client, slug_mode="generate", alphabet="default", length="8")
        assert len(slug) == 8 and set(slug) <= set(ALPHABETS["default"])
        seen.add(slug)
    assert len(seen) == 15  # actually random


def test_generate_letters_only_and_custom_alphabets(client):
    slug = created_slug(client, slug_mode="generate", alphabet="letters", length="12")
    assert len(slug) == 12 and slug.isalpha() and slug.islower()
    slug = created_slug(client, slug_mode="generate", alphabet="custom", alphabet_custom="xyz789", length="10")
    assert len(slug) == 10 and set(slug) <= set("xyz789")
    # symbols are fine in the alphabet and anywhere in the slug, including the first position
    firsts = set()
    for _ in range(30):
        slug = created_slug(client, slug_mode="generate", alphabet="custom", alphabet_custom="-_a", length="6")
        assert set(slug) <= set("-_a")
        firsts.add(slug[0])
    assert firsts - {"a"}  # a symbol did come first at least once


def test_generator_validation(client):
    bad = [
        ({"slug_source": "chars", "alphabet_custom": "a"}, "alphabet_custom"),  # needs two different characters
        ({"slug_source": "chars", "alphabet_custom": "aaaa"}, "alphabet_custom"),
        ({"slug_source": "chars", "alphabet_custom": "ab c"}, "alphabet_custom"),  # a space would break the URL
        ({"slug_source": "chars", "alphabet_custom": "ab/"}, "alphabet_custom"),
        ({"slug_source": "chars", "alphabet_custom": "a?b#"}, "alphabet_custom"),
        ({"slug_source": "klingon"}, "slug_source"),
        ({"slug_source": "default", "length": "2"}, "length"),
        ({"slug_source": "letters", "length": "33"}, "length"),
        ({"slug_source": "default", "length": "x"}, "length"),
        ({"slug_source": "slug", "slug": ""}, "slug"),
        ({"slug_source": "slug", "slug": "a b"}, "slug"),
    ]
    for extra, field in bad:
        r = post(client, "/admin/links", USER, target="https://example.com/g", **extra)
        html = r.get_data(as_text=True)
        assert r.status_code == 400 and re.search(rf'name="{field}"[^>]*aria-invalid="true"', html), (extra, html[:200])
    assert "No links yet." in client.get("/admin/", headers=USER).get_data(as_text=True)
    # older posts (slug_mode + alphabet) are still understood
    r = post(client, "/admin/links", USER, target="https://example.com/g", slug_mode="generate", alphabet="klingon")
    assert r.status_code == 400 and re.search(r'name="slug_source"[^>]*aria-invalid="true"', r.get_data(as_text=True))


def test_slug_mode_decides_what_is_used(client):
    assert created_slug(client, slug_mode="custom", slug="mine") == "mine"
    r = post(client, "/admin/links", USER, target="https://example.com/g", slug_mode="custom", slug="")
    assert r.status_code == 400 and "Type a slug" in r.get_data(as_text=True)
    other = created_slug(
        client, slug_mode="generate", slug="ignored", length="6"
    )  # a typed slug is ignored when generating
    assert other != "ignored" and len(other) == 6
    assert len(created_slug(client)) == 5  # no mode, no slug: default alphabet, length 5


def test_generator_gives_up_politely_when_the_alphabet_is_exhausted(client):
    # "ab" with length 3 has exactly 8 combinations: take them all, then ask for one more
    for combo in ("aaa", "aab", "aba", "abb", "baa", "bab", "bba", "bbb"):
        assert (
            post(
                client, "/admin/links", USER, target="https://example.com/g", slug_mode="custom", slug=combo
            ).status_code
            == 302
        )
    r = post(
        client,
        "/admin/links",
        USER,
        target="https://example.com/g",
        slug_mode="generate",
        alphabet="custom",
        alphabet_custom="ab",
        length="3",
    )
    html = r.get_data(as_text=True)
    assert (
        r.status_code == 400
        and "find a free slug" in html
        and re.search(r'name="length"[^>]*aria-invalid="true"', html)
    )


def test_new_link_form_markup_and_remembered_choice(client):
    html = flat(client.get("/admin/", headers=USER).get_data(as_text=True))
    assert "slug_mode" not in html and "segmented" not in html  # the two-way toggle is gone
    assert re.search(
        r'<select name="slug_source" id="slug-source">\s*<option value="default" selected>Random · default</option>'
        r'\s*<option value="letters">Random · letters only</option>'
        r'\s*<option value="chars">Random · own characters</option>'
        r'\s*<option value="slug">Custom</option>',
        html,
    )
    assert re.search(r'name="length" type="number" value="5" min="3" max="32"', html)
    assert 'data-when-source="default letters chars"' in html and 'data-when-source="chars"' not in html
    # the characters show what the chosen generator draws from, in front of the length and the Generate button
    assert 'name="alphabet_custom" type="text" data-own="" value="abcdefghjkmnpqrstuvwxyz23456789"' in html
    assert html.index('name="alphabet_custom"') < html.index('name="length"') < html.index('id="new-link-generate"')
    assert 'placeholder="·····"' in html and "?????" not in html
    assert 'data-when-source="slug"' not in html and 'id="new-link-slug"' in html  # the slug field is always there
    assert "alphabet-hint" not in html  # illegal characters are reported, so the alphabet is not listed
    rows = html.split('class="nl-row')
    assert 'name="target"' in rows[1] and 'id="new-link-submit"' not in rows[1]  # the address and the expiry
    assert 'name="slug_source"' in rows[2] and 'name="length"' in rows[2]  # the type, with its options next to it
    assert 'id="new-link-slug"' in rows[3] and rows[3].index("new-link-slug") < rows[3].index('id="new-link-submit"')
    assert (
        'data-fresh="yes"' in html and "&#34;default&#34;" in html
    )  # the alphabets are handed to the page for that line
    failed = post(
        client, "/admin/links", USER, target="https://example.com/g", slug_source="chars", alphabet_custom="a"
    ).get_data(as_text=True)
    assert (
        'data-fresh="no"' in failed and '<option value="chars" selected>' in failed
    )  # the server's values win over remembered ones


# ---------------------------------------------------------------- Bitwarden-style slug colours
def test_highlight_slug_colours_digits_and_symbols():
    assert str(highlight_slug("abc")) == "abc"
    assert (
        str(highlight_slug("x9k-2_p")) == 'x<span class="hl-digit">9</span>k<span class="hl-symbol">-</span>'
        '<span class="hl-digit">2</span><span class="hl-symbol">_</span>p'
    )
    assert str(highlight_slug("a123b")) == 'a<span class="hl-digit">123</span>b'  # runs share one span
    assert "<b>" not in str(highlight_slug("<b>"))  # always escaped


def test_collapsed_row_uses_the_highlight(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="x9k-2")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    row = html[html.index('<tr class="item') : html.index('<tr class="detail"')]
    assert (
        '<code class="slug">x<span class="hl-digit">9</span>k<span class="hl-symbol">-</span>'
        '<span class="hl-digit">2</span></code>' in row
    )
    css = client.get("/static/style.css").get_data(as_text=True)
    flat = flat_css(css)  # grouped selectors: the colours apply in the table, the forms and the toasts alike
    assert re.search(r'html\[data-hl~="table"\] tr\.item \.hl-digit,[^{]*\{ color: var\(--accent-ink\);', flat)
    assert re.search(r'html\[data-hl~="table"\] tr\.item \.hl-symbol,[^{]*\{ color: var\(--err\);', flat)


# ---------------------------------------------------------------- warnings stay short
def test_warning_texts_are_brief(client):
    js = js_source(client)
    assert "looks unusual" in js and "has already passed" in js and "anyway" in js
    assert (
        "won't work" not in js and "(:" not in js and "odd ending (" not in js
    )  # no explanations, no values in parentheses
    assert (
        "doesn't look like a usual" not in js and "dead on arrival" not in js and "Check it, or press" not in js
    )  # the long wordings are gone
    for reason in (
        "uses ⟨http⟩",
        "has no domain ending",
        "is an IP address",
        "has a port",
        "has a login",
        "has spaces",
    ):
        assert reason in js


def test_update_messages_name_the_short_link_and_what_changed(client, app):
    post(client, "/admin/links", USER, target="https://example.com/old", slug="abc")
    lid = link_row(app, "abc")["id"]

    def note():
        return link_note(client, lid)

    edit(client, app, "abc", target="https://example.com/new")
    assert note() == "Link abc updated · target changed to https://example.com/new"
    edit(client, app, "abc", expires_at="2099-01-01")
    assert note() == "Link abc updated · expires 2099-01-01"
    edit(client, app, "abc", expires_at="")
    assert note() == "Link abc updated · no longer expires"
    edit(client, app, "abc", target="https://example.com/x", slug="xyz", expires_at="2098-02-02")
    assert note() == "Link xyz updated · slug changed · target changed to https://example.com/x · expires 2098-02-02"
    edit(client, app, "xyz")
    assert note() == "Nothing to update · xyz is unchanged"
    post(client, "/admin/links", USER, target="https://example.com/o", slug="other")
    edit(client, app, "xyz", slug="other")
    assert note() == "other is already taken. Choose another slug."  # inline, so no link name needed


# ---------------------------------------------------------------- "target already shortened" lookup
def lookup(client, headers, target, **extra):
    return client.get("/admin/links/lookup", headers=headers, query_string={"target": target, **extra}).get_json()


def test_lookup_finds_links_with_the_same_target_but_hides_other_peoples_slugs(client, app):
    post(client, "/admin/links", USER, target="https://Example.com/a/", slug="mine")
    post(client, "/admin/links", USER2, target="https://example.com/a", slug="theirs")
    post(client, "/admin/links", USER, target="https://example.com/b", slug="other")
    # trailing slash and the case of scheme/host don't matter; only links the user may see are named or counted
    assert lookup(client, USER, "https://example.com/a") == {"count": 1, "slugs": ["mine"]}
    assert lookup(client, USER2, "https://EXAMPLE.com/a/") == {"count": 1, "slugs": ["theirs"]}
    assert lookup(client, ADMIN, "https://example.com/a") == {"count": 2, "slugs": ["mine", "theirs"]}
    # a different path, query or fragment is a different target
    for different in (
        "https://example.com/a?x=1",
        "https://example.com/a#top",
        "https://example.com/A",
        "http://example.com/a",
        "https://example.com/c",
    ):
        assert lookup(client, USER, different)["count"] == 0, different


def test_lookup_ignores_the_link_being_edited_and_bad_input(client, app):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="mine")
    mine = link_row(app, "mine")["id"]
    assert lookup(client, USER, "https://example.com/a", exclude=mine) == {"count": 0, "slugs": []}
    assert lookup(client, USER, "javascript:alert(1)") == {"count": 0, "slugs": []}
    assert lookup(client, USER, "") == {"count": 0, "slugs": []}
    r = client.get("/admin/links/lookup", headers=USER, query_string={"target": "https://example.com/a"})
    assert r.headers["Cache-Control"] == "no-store" and r.mimetype == "application/json"


def test_lookup_requires_a_signed_in_user(client):
    assert client.get("/admin/links/lookup", query_string={"target": "https://example.com/a"}).status_code == 403


def test_forms_know_where_to_look_up_and_the_warning_is_brief(client):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="mine")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert html.count('data-lookup="/admin/links/lookup"') == 2  # the new-link form and the edit form
    assert 'data-exclude="1"' in html  # an edit never counts its own link
    js = js_source(client)
    assert "function alreadyShortened" in js and "already has links" in js and "Someone else already shortened" in js
    assert "function lookupThenResubmit" in js and "needsLookup(form)" in js


# ---------------------------------------------------------------- search language on the page
def seed_query_links(client, app):
    post(client, "/admin/links", USER, target="https://github.com/dero", slug="aaa")
    post(client, "/admin/links", USER, target="https://example.com/blog", slug="bbb")
    post(client, "/admin/links", USER, target="https://example.com/shop", slug="ccc")
    post(client, "/admin/links", USER2, target="https://github.com/other", slug="ddd")
    post(client, "/admin/links", USER2, target="https://news.example.org/", slug="eee")
    for _ in range(4):
        client.get("/aaa")
    client.get("/bbb")  # one visit, then it expires
    expire(app, "bbb")
    post(client, f"/admin/links/{link_row(app, 'ccc')['id']}/toggle", USER)  # ccc: disabled


def shown(client, headers, q):
    return slugs(client, headers, "?" + "&".join(f"q={__import__('urllib.parse').parse.quote(q)}" for _ in [0]))


def test_query_param_filters_and_sorts(client, app):
    seed_query_links(client, app)
    assert sorted(shown(client, ADMIN, "status=expired")) == ["bbb"]
    assert sorted(shown(client, ADMIN, "status=disabled,expired")) == ["bbb", "ccc"]
    assert sorted(shown(client, ADMIN, "creator=bob")) == ["ddd", "eee"]
    assert sorted(shown(client, ADMIN, "github !creator=bob")) == ["aaa"]
    assert sorted(shown(client, ADMIN, "(creator=bob or status=expired) github")) == ["ddd"]
    assert shown(client, ADMIN, "creator=alice sortby=visits")[:2] == ["aaa", "bbb"]  # most visits first
    assert shown(client, ADMIN, "creator=alice sortby=+visits")[-1] == "aaa"  # + is ascending: fewest first
    assert shown(client, ADMIN, "creator=alice sortby=-visits") == shown(client, ADMIN, "creator=alice sortby=visits")
    assert shown(client, ADMIN, "sortby=slug")[:2] == ["aaa", "bbb"] and shown(client, ADMIN, "sortby=-slug")[:2] == [
        "eee",
        "ddd",
    ]
    assert shown(client, ADMIN, "sortby=+slug") == shown(client, ADMIN, "sortby=slug")  # A to Z is its usual order
    assert sorted(shown(client, ADMIN, "status=nonsense")) == []


def test_a_query_can_never_widen_what_a_user_sees(client, app):
    seed_query_links(client, app)
    for q in (
        "creator=bob",
        "creator=bob or creator=alice",
        "!creator=alice",
        "(creator=bob)",
        "ddd",
        "status=active or creator=bob",
        "github",
    ):
        assert not {"ddd", "eee"} & set(shown(client, USER, q)), q  # alice never sees bob's links
        assert not {"aaa", "bbb", "ccc"} & set(shown(client, USER2, q)), q
    assert sorted(shown(client, USER, "github")) == ["aaa"]


def test_old_style_parameters_still_work_and_show_up_as_a_query(client, app):
    seed_query_links(client, app)
    html = client.get("/admin/?status=expired&owner=alice&order=visits:asc", headers=ADMIN).get_data(as_text=True)
    assert 'value="status=expired created_by=alice sort_by=+visits"' in html
    assert re.findall(r'class="slug">([a-z]+)</code>', html[html.index('id="links-results"') :]) == ["bbb"]


def test_problems_are_shown_briefly_above_the_table(client, app):
    seed_query_links(client, app)
    html = client.get("/admin/", headers=ADMIN, query_string={"q": "status=nonsense (sortby=colour"}).get_data(
        as_text=True
    )
    line = html[
        html.index('class="form-warn query-problems"') : html.index(
            "</p>", html.index('class="form-warn query-problems"')
        )
    ]
    assert "<code>nonsense</code> isn&#39;t a status" in line and "sort by <code>colour</code>" in line
    assert "never closed" in line and "<code>(</code>" in line  # the examples are in code boxes
    assert "query-problems" not in client.get("/admin/", headers=ADMIN, query_string={"q": "status=expired"}).get_data(
        as_text=True
    )


def test_filter_bar_markup(client, app):
    seed_query_links(client, app)
    html = flat(
        client.get("/admin/", headers=ADMIN, query_string={"q": "status=expired sortby=+visits"}).get_data(as_text=True)
    )
    assert 'value="status=expired sortby=+visits"' in html and 'class="qhighlight"' in html and 'id="q-help"' in html
    assert re.search(r'<details class="multi" id="filter-status" data-key="status"', html)
    assert re.findall(
        r'<input type="checkbox" value="(\w+)" checked><span>(\w+)</span>',
        html[html.index('id="filter-status"') : html.index('id="filter-creator"')],
    ) == [("active", "Active"), ("disabled", "Disabled"), ("expired", "Expired")]
    creators = html[html.index('id="filter-creator"') : html.index('<label class="field-label" for="filter-sort">')]
    assert re.findall(r'<input type="checkbox" value="([^"]+)"', creators) == ["alice", "bob"]
    # the sort dropdown holds sortby values; the current one is selected
    assert (
        '<option value="+visits" selected>Fewest visits</option>' in html
        and '<option value="-created">Newest first</option>' in html
    )
    # sortable headers carry the new query; Reset goes back to the plain page
    assert (
        'href="/admin/?q=status%3Dexpired+sort_by%3D-visits"' in html
        or 'href="/admin/?q=status%3Dexpired%20sort_by%3D-visits"' in html
    )
    assert re.search(r'id="reset-filters" href="/admin/"', html) and 'aria-disabled="false"' in html
    # people who can't see others have no "created by" dropdown
    assert 'id="filter-creator"' not in client.get("/admin/", headers=USER).get_data(as_text=True)
    assert (
        "sortby" not in html.split("<tbody>")[0].split("data-sort-keys")[0]
    )  # (the attribute names, not values, carry the keys)


def test_toggle_and_delete_return_to_the_query_view(client, app):
    seed_query_links(client, app)
    back = "/admin/?q=status%3Dactive+sortby%3Dvisits"
    html = client.get(back, headers=ADMIN).get_data(as_text=True)
    assert f'name="back" value="{back}"' in html
    r = post(client, f"/admin/links/{link_row(app, 'aaa')['id']}/toggle", ADMIN, back=back)
    assert r.headers["Location"] == back


# ---------------------------------------------------------------- slugs may start with - or _
def test_slugs_may_use_any_character_a_url_does_not_need_to_escape(client, app):
    for slug in ("---", "_", "-a", "__init__", "a-b_c", "-" * 64, "a.b", "v1.2.3", ".hidden", "a~b", "~", "..a", "a.."):
        assert post(client, "/admin/links", USER, target="https://example.com/t", slug=slug).status_code == 302, slug
        assert client.get(f"/{slug}").status_code == 302, slug
    assert (
        edit(client, app, "---", slug="-_.~-").status_code == 302 and client.get("/-_.~-").status_code == 302
    )  # renaming to one works too
    for bad in ("", "a b", "a/b", "a?b", "a#b", "a%41", "a&b", "a+b", "a:b", "a@b", "ä", "x" * 65):
        r = post(client, "/admin/links", USER, target="https://example.com/t", slug_source="slug", slug=bad)
        assert r.status_code == 400, bad
    for dots in (".", "..", "....."):
        r = post(client, "/admin/links", USER, target="https://example.com/t", slug_source="slug", slug=dots)
        assert r.status_code == 400 and "isn&#39;t a dot" in r.get_data(as_text=True), (
            dots
        )  # browsers fold "/." and "/.." away
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert (
        html.count('pattern="[A-Za-z0-9._~\\-]{1,64}"') == html.count('name="slug"') >= 2
    )  # the browser pattern agrees
    assert "A slug can use letters, digits and ⟨- _ . ~⟩, up to 64 characters." in js_source(client)


# ---------------------------------------------------------------- columns the user can switch on and off
def table_columns(html):
    head = html[html.index("<thead>") : html.index("</thead>")]
    return re.findall(r'<th class="(col-\w+)', head)


def test_default_columns_are_the_current_ones(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = flat(client.get("/admin/", headers=USER).get_data(as_text=True))
    assert table_columns(html) == ["col-slug", "col-target", "col-visits"]
    assert 'id="filter-columns"' in html and '<span class="multi-label">3 of 7</span>' in html
    assert re.findall(
        r'<input type="checkbox" value="(\w+)"( checked)?><span>([^<]+)</span>',
        html[html.index('id="filter-columns"') : html.index('id="reset-filters"')],
    ) == [
        ("slug", " checked", "Slug"),
        ("target", " checked", "Target"),
        ("creator", "", "Created by"),
        ("created", "", "Created"),
        ("expires", "", "Expires"),
        ("visits", " checked", "Visits"),
        ("bots", "", "Bots"),
    ]


def test_the_cookie_chooses_the_columns(client, app):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc", expires_at="2099-05-06")
    client.set_cookie(
        "dero_cols", "slug,creator,created,expires,visits,bogus,target"
    )  # order in the cookie doesn't matter, junk is ignored
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert table_columns(html) == ["col-slug", "col-target", "col-creator", "col-created", "col-expires", "col-visits"]
    row = html[html.index('<tr class="item') : html.index('<tr class="detail"')]
    assert (
        '<td class="col-creator nowrap">alice</td>' in row
        and 'data-day datetime="2099-05-06T23:59:59Z" title="2099-05-06 UTC">2099-05-06</time>' in row
    )
    assert re.search(
        r'<td class="col-created nowrap mono"><time class="localtime" datetime="[^"]+" title="[^"]+ UTC">'
        r"\d{4}-\d\d-\d\d \d\d:\d\d</time></td>",
        row,
    )
    assert '<span class="multi-label">6 of 7</span>' in html
    # what is a column is not repeated in the details; the editable expiry always stays there
    detail = html[html.index('<tr class="detail"') : html.index("</tbody>")]
    assert "<dt>Created by</dt>" not in detail and "<dt>Created</dt>" not in detail and "<dt>Expires</dt>" in detail
    assert 'colspan="8"' in detail  # 2 fixed + 6 columns


def test_columns_can_be_reduced_and_the_footer_follows(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    client.set_cookie("dero_cols", "target")
    html = flat(client.get("/admin/", headers=USER).get_data(as_text=True))
    assert table_columns(html) == ["col-target"] and "<tfoot>" not in html  # no visits column, no total row
    client.set_cookie("dero_cols", "creator,visits")
    html = flat(client.get("/admin/", headers=USER).get_data(as_text=True))
    assert re.search(
        r'<tfoot><tr><td colspan="3">Total visits</td><td class="num mono">0</td></tr></tfoot>', html
    )  # the total sits under Visits
    client.delete_cookie("dero_cols")
    assert table_columns(client.get("/admin/", headers=USER).get_data(as_text=True)) == [
        "col-slug",
        "col-target",
        "col-visits",
    ]


def test_new_columns_are_sortable_and_the_expired_badge_follows_the_icons(client, app):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    expire(app, "abc")
    client.set_cookie("dero_cols", "slug,expires,created,creator")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert "sort_by%3D%2Bexpires" in html and "sort_by%3D%2Bcreator" in html  # new sort links for the new columns
    assert "sort_by%3D%2Bcreated" in html  # (created is the current sort, so its link reverses it: oldest first)
    row = html[html.index('<tr class="item') : html.index('<tr class="detail"')]
    assert row.index("link-actions") < row.index('class="expired-mark"')  # the clock comes after the open/copy icons
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert "--control-h: round(1.875rem, 1px)" in css and re.search(
        r"td\.col-target \{ width: 100%; max-width: 0; min-width: 12rem; \}", css
    )


# ---------------------------------------------------------------- one dropdown style, coloured search terms
def test_selects_are_plain_in_the_html_and_upgraded_by_the_script(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    rules = client.get("/admin/rules", headers=ADMIN).get_data(as_text=True)
    assert (
        '<select id="filter-sort">' in html
        and '<select name="slug_source" id="slug-source"' in html
        and '<select name="match_type">' in rules
    )  # work without JavaScript
    js = js_source(client)
    assert 'document.querySelectorAll("select").forEach(upgradeSelect)' in js and "function refreshSelect" in js
    assert (
        'className = "multi single"' in js and 'role", "listbox"' in js
    )  # same details/summary component as the checkbox lists
    assert js.count('querySelectorAll("details.multi[open]")') == 2  # one outside-click and one Escape handler for all
    css = client.get("/static/style.css").get_data(as_text=True)
    assert "select.native-hidden" in css and ".multi-panel .option" in css and ".single-panel" in css


def test_search_terms_have_a_colour_per_kind_and_room_between_them(client):
    js = js_source(client)
    assert "q-term q-k-${t.key}" in js and "q-term q-k-text" in js  # every term kind gets its own class
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    for kind in ("text", "status", "creator", "slug", "target", "sortby"):
        assert re.search(rf"\.q-k-{kind} \{{ --c: var\(--q-{kind}\); \}}", css), kind
    colours = re.search(
        r":root \{ --q-text: var\(--muted\); --q-status: (#\w+); --q-creator: (#\w+);"
        r" --q-slug: (#\w+); --q-target: (#\w+);",
        css,
    ).groups()
    assert len(set(colours)) == 4  # four different hues (plus muted and the secondary colour)
    assert re.search(
        r"\.qhighlight, \.qfield input\.qinput, \.qfield input\.qinput:focus \{ word-spacing: 15px;", css
    )  # same spacing in both layers
    assert re.search(r"\.filters > \.field\.grow \{ flex: 1 1 100%; \}", css)  # the search bar has its own row


# ------------------------------------------------------- generator: repeats are weights, URL-safe characters only
def test_a_repeated_character_is_more_likely():

    sample = "".join(random_slug("aaab", 20) for _ in range(300))  # 6000 characters, "a" three times as likely as "b"
    share = sample.count("a") / len(sample)
    assert 0.70 < share < 0.80, share


def test_generating_from_own_characters_keeps_duplicates_and_allows_dots_and_tildes(client):
    made = set()
    for _ in range(12):
        made.add(created_slug(client, slug_source="chars", alphabet_custom="aaa..~~b", length="12"))
    assert all(len(s) == 12 and set(s) <= set("a.~b") for s in made) and len(made) == 12
    assert not any(set(s) == {"."} for s in made)
    # a slug that would be folded away by browsers is never generated: only "..." and ".." style slugs are possible here
    for _ in range(3):  # (7 combinations are valid, so a free one is always found)
        slug = created_slug(client, slug_source="chars", alphabet_custom="..~", length="3")
        assert set(slug) != {"."} and set(slug) <= set(".~")


def test_new_source_field_decides_what_is_used(client):
    assert created_slug(client, slug_source="slug", slug="mine") == "mine"
    assert created_slug(client, slug_source="slug", slug="a.b~c") == "a.b~c"
    other = created_slug(
        client, slug_source="default", slug="ignored", length="6"
    )  # a typed slug is ignored when generating
    assert other != "ignored" and len(other) == 6
    assert set(created_slug(client, slug_source="letters", length="9")) <= set("abcdefghijklmnopqrstuvwxyz")


# ---------------------------------------------------------------- remove-x in the search bar, expired mark
def test_search_bar_has_a_layer_for_the_remove_buttons(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert '<div class="qx-layer"></div>' in html
    js = js_source(client)
    assert "function removePart" in js and "function drawRemovers" in js and 'className = "qx"' in js
    assert "tabIndex = -1" in js and "Remove ${label}" in js  # mouse helper; the keyboard edits the text
    css = client.get("/static/style.css").get_data(as_text=True)
    assert ".qx-layer" in css and css_rule(css, ".qx:hover, .qx:focus-visible")["color"] == "var(--err)"


def test_expired_mark_is_a_clock_with_the_date_not_a_text_badge(client, app):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    expire(app, "abc")
    html = flat(client.get("/admin/", headers=USER).get_data(as_text=True))
    mark = re.search(
        r'<span class="expired-mark" data-expired="[^"]+" role="img" aria-label="([^"]+)" title="([^"]+)">'
        r"(<svg.*?</svg>)</span>",
        html,
    )
    assert mark and mark.group(1) == mark.group(2) == "Expired on 2000-01-01" and "#clock" in mark.group(3)
    assert "badge" not in html.split("<tbody>")[1].split("</tbody>")[0]
    post(client, "/admin/links", USER, target="https://example.com/u", slug="fine")
    two = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert (
        two.count('class="expired-mark"') == 1 and two.count('<tr class="item') == 2
    )  # only the expired link carries it


def test_slug_colour_option_and_small_expiry_switch(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert '<html lang="en" data-hl="table">' in html  # by default only the table is coloured
    menu = html[html.index('id="hl-menu"') : html.index("</details>", html.index('id="hl-menu"'))]
    assert re.search(r'<input type="checkbox" value="table" checked>', menu)
    assert re.search(r'<input type="checkbox" value="forms">', menu) and re.search(r'value="toast">', menu)
    client.set_cookie("dero_hl", "forms,toast")
    some = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert 'data-hl="forms toast"' in some and 'value="forms" checked' in some and 'value="table" checked' not in some
    client.set_cookie("dero_hl", "none")
    assert 'data-hl=""' in client.get("/admin/", headers=USER).get_data(as_text=True)
    client.set_cookie("dero_hl", "1")  # the old switch, on: everywhere
    assert 'data-hl="forms table toast"' in client.get("/admin/", headers=USER).get_data(as_text=True)
    assert re.search(
        r'<label class="switch small"[^>]*>\s*<input type="checkbox" role="switch" id="new-expiry-switch"', html
    )
    assert re.search(r'<input name="expires_at" type="date"[^>]*disabled', html)  # off until the switch is on
    css = client.get("/static/style.css").get_data(as_text=True)
    assert 'html[data-hl~="forms"] .slug-edit .hl-digit' in css and "table.no-target td.col-slug" in css
    js = js_source(client)
    assert "dero_hl=" in js and "function coloredSlug" in js and "new-expiry-switch" in js


def test_detail_inputs_use_card_background(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert re.search(r"tr\.detail input\[type=\"text\"\][^{]*tr\.detail \.slug-group \{ background: var\(--card\)", css)


def test_code_rule_keeps_its_body_and_chips_have_the_padding(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert re.search(
        r"code, \.url, \.mono, \.url-input \{ font-variant-ligatures: none;", css
    )  # (a lost body once gave every code box padding)
    assert "padding: 1px 10px 1px 3px; margin: 0 -10px 0 -3px;" in css  # chips: the x sits in the padding
    html = flat(client.get("/admin/", headers=USER).get_data(as_text=True))
    assert re.search(
        r'<label><input type="checkbox" value="active" checked><span>[^<]*</span><svg', html
    )  # checkbox dropdowns tick like the single ones


def test_generate_button_and_settings_dialog(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    options = html[html.index('for="slug-source"') : html.index('id="new-link-slug"')]
    assert 'id="new-link-generate"' in options and 'data-when-source="default letters chars"' in options
    assert (
        ">Generator</label>" in options and 'for="new-link-slug-input">Slug</label>' in html
    )  # not offered with Custom
    assert re.search(
        r'<button type="button" class="who" id="settings-open"[^>]*>.*?alice.*?</button>', html, re.S
    )  # the user name opens the settings
    dialog = html[html.index('<dialog id="settings"') : html.index("</dialog>", html.index('<dialog id="settings"'))]
    assert (
        'id="hl-menu"' in dialog
        and "Colour slugs" in dialog
        and 'id="live-switch"' not in dialog
        and 'class="header-tools"' not in html
    )
    assert (
        'id="explicit-switch"' in dialog
        and "Explicit search terms" in dialog
        and "checked" not in dialog.split('id="explicit-switch"')[1].split("</label>")[0]
    )  # off by default: terms that change nothing are left out
    assert 'id="leave-switch"' in dialog and re.search(r'id="leave-switch"[^>]*checked', dialog)  # on by default
    js = js_source(client)
    assert "function randomSlug" in js and "settings-open" in js


def test_header_has_a_plain_user_name_and_a_sun_moon_switch(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    who = re.search(r'<button type="button" class="who".*?</button>', html, re.S).group(0)
    assert re.sub(r"<[^>]+>", "", who).strip() == "alice" and "<svg" not in who and "badge" not in who
    toggle = re.search(r'<button[^>]*id="theme-toggle".*?</button>', html, re.S).group(0)
    assert 'role="switch"' in toggle and 'aria-checked="false"' in toggle
    assert toggle.index("#sun") < toggle.index("#moon")  # the sun on the left, the moon on the right
    assert "Signed in as <strong>alice</strong> (user)" in html  # the role moved into the settings dialog


def test_theme_switch_is_drawn_from_tokens_and_dropdown_rows_have_a_visible_hover(client):
    css = client.get("/static/style.css").get_data(as_text=True)
    # the knob position comes from theme tokens (set before the first paint), never from the aria-checked attribute
    # that the script sets later: that is what made the knob slide on every reload
    assert css_rule(css, ".theme-toggle::before")["left"] == "var(--toggle-knob)"
    assert "aria-checked" not in css
    assert css.count("--toggle-knob:") == 3  # light, dark by preference, dark by choice
    assert "transition" in css_rule(css, ".theme-toggle") and "transition" in css_rule(css, ".theme-toggle::before")
    # the hover of a dropdown row is a tint of the accent: --field is nearly the same as the panel on both themes
    for selector in (".multi-panel label:hover", ".multi-panel .option:hover, .multi-panel .option:focus-visible"):
        assert css_rule(css, selector)["background"] == "var(--hover)"
    assert css.count("--hover:") == 3
    assert "transition" in css_rule(css, ".multi-panel label") and "transition" in css_rule(css, ".multi-panel .option")


def test_the_browser_tokenizer_has_the_same_rules_as_the_server(client):
    js = flat_js(js_source(client))
    assert 'visits: ["visits"]' in js and 'sortby: ["="]' in js and 'SORT_ALIASES = { created_by: "creator" }' in js
    assert 'slug: ["=", "=="]' in js and 'created: ["=", "==", ...COMPARISONS]' in js
    assert "(!=|==|<=|>=|=|<|>)" in js.replace("\\", "")  # the same operators as _KEYED in query.py
    assert 'span("q-star", "*")' in js  # a wildcard of a value is drawn on its own, to be coloured
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert (
        css_rule(css, ".q-star")["color"] == "var(--accent-ink)" and css_rule(css, ".q-not")["color"] == "var(--q-not)"
    )
    assert "function deriveSort(parsed, sortKeys, defaultDesc)" in js and "sortDefaultDesc" in js  # the +/- rules
    # a chip's padding is cancelled by its negative margins, or every term shifts the text after it (a 2 px difference
    # drifts 2 px per term away from the real text of the input); the x sits in the middle of the right padding
    rule = css_rule(css, ".q-term")
    assert rule["padding"] == "1px 10px 1px 3px" and rule["margin"] == "0 -10px 0 -3px"
    # the pills have a real border (1px) on top of that, which their margins cancel as well
    rule = css_rule(css, ".q-op, .q-paren.q-pill")
    assert (
        rule["padding"] == "1px 10px 1px 3px"
        and rule["margin"] == "0 calc(-10px - var(--hair, 1px)) 0 calc(-3px - var(--hair, 1px))"
        and rule["border"].startswith("var(--hair, 1px) solid")
    )
    assert "x - (space - ring) / 2 - 5" in js and "field.clientLeft" in js  # middle of the padding (and the ring)
    # room for an x exists only where there is one: an opening parenthesis is compact, a ) that closes nothing and every
    # term, operator and inner group have an x of their own (a group's removes it whole)
    assert "q-paren q-pill q-open" in js and 'closer.classList.add("q-stray")' in js
    assert '".q-term, .q-group, .q-op, .q-stray"' in js and "no room for a second x" in js
    assert css_rule(css, ".q-paren.q-open.q-pill") == {
        "padding-right": "1.5px",
        "margin-right": "calc(-1.5px - var(--hair, 1px))",
    }
    # parentheses next to each other are spaced out too, so each one is a pill; a query that comes from the address or a
    # dropdown is spaced the same way as one that is typed
    assert "function missingSpaces(text)" in js and "function spaced(text)" in js
    assert "if (special(a) || special(b)) at.push(a.end);" in js and "paren(a) && paren(b)" not in js
    assert "input.value = spaceQuotes(spaced(text));" in js
    # the outline of a pill is drawn on whole device pixels, so it looks the same on every pill at any pixel ratio
    assert "function snapPills()" in js and 'setProperty("--hair"' in js and "snapPills();" in js
    assert "document.fonts?.ready.then(syncScroll)" in js and 'window.addEventListener("resize", syncScroll)' in js
    # an opening parenthesis that is never closed has room for an x that removes just it; its group has none (it would
    # sit on the x of the last term); the space after a closed one is narrower (an em), so the gap to the chip is small
    assert 'open.classList.replace("q-open", "q-stray")' in js and 'group.classList.add("q-unclosed")' in js
    assert 'if (el.classList.contains("q-unclosed")) return;' in js
    assert 'const OPEN_SPACE = "\\u2007";' in js and "closed.has(i - 1) ? OPEN_SPACE" in js
    # hovering an x marks what a click would remove (dimmed, a group outlined too), the joining and / or included
    assert "function markRemoval(button)" in js and "function partRange(text, from, to)" in js
    assert css_rule(css, ".q-doomed")["opacity"] == "0.35" and css_rule(css, ".q-group.q-doomed")["outline"].startswith(
        "1px dashed"
    )
    # a group's x sits after its closing parenthesis (not on it): the group has room for it, the same as a chip has
    assert css_rule(css, ".q-group") == {"padding": "1px 10px 1px 3px", "margin": "0 -10px 0 -3px"}  # the box of a chip
    assert (
        css_rule(css, ".q-op, .q-paren.q-pill")["padding"] == "1px 10px 1px 3px"
    )  # parentheses are pills like and / or
    # the text of the highlight and of the real input start at the same place, with the inset of every other input
    assert css_rule(css, ".qhighlight")["padding"] == "0 0.6875rem"
    assert css_rule(css, ".qfield input.qinput, .qfield input.qinput:focus")["padding"] == "0 0.6875rem"
    assert css_rule(css, 'input[type="url"], input[type="date"], input[type="number"], input[type="text"]')[
        "padding"
    ] == ("0 0.6875rem")
    assert css_rule(css, ".qx")["opacity"] == "0.6"  # the x is a little faded until it is hovered
    # the commas between values have their own style, so a negated term does not turn them red like its operator
    assert 'span("q-comma", ",")' in js and 'span("q-eq", ",")' not in js
    assert css_rule(css, ".q-eq, .q-comma, .q-op, .q-op-tight, .q-paren.q-pill")["color"] == "var(--muted)"
    # a space inside quotes is drawn as a look-alike that the CSS word spacing does not stretch, in the box and the
    # copy alike; the address, drafts, the server and the clipboard get plain spaces
    assert 'const QUOTED_SPACE = "\\u2005";' in js and "function spaceQuotes(text)" in js
    assert "const queryText = () => plainQuery(input.value)" in js and "spaceQuotes(spaced(text))" in js
    assert 'event.clipboardData.setData("text/plain", plainQuery(' in js and "showQuotedSpaces();" in js
    # ... also when dragging text out, and not while an input method is composing (that would cancel the composition)
    assert 'input.addEventListener("dragstart"' in js and 'input.addEventListener("compositionend"' in js
    assert 'if (!event.isComposing && !event.inputType?.startsWith("history")) tidy(event);' in js
    # the box is rewritten through the editing commands, so Ctrl+Z keeps working (setting .value wipes the history)
    assert 'document.execCommand("insertText", false, inserted)' in js and "if (rewriting) return;" in js
    assert "rewriteBox(fixed);" in js and "rewriteBox(out + text.slice(last));" in js
    # a ! in front of sort_by (or in !=) does nothing: it is marked, with the same text the server reports
    assert 'NO_NEGATED_SORT = "⟨!⟩ does nothing on ⟨sort_by⟩. Use ⟨-⟩ for descending and ⟨+⟩ for ascending."' in js
    assert 't.key === "sortby" && (t.nots > 0 || t.op === "!=")' in js and "marks.forEach(flagIdle)" in js
    # the share button copies the address of the search; the copy handler puts back whatever icon the button had
    assert 'document.getElementById("q-share")' in js and "share.dataset.copy = q ? new URL(addressFor(q)" in js
    assert "button.dataset.icon ??=" in js and "#copy" not in js.split("data-copy")[1].split("Click a row")[0]
    # a link that would clear the search or replace it asks first (a setting, on by default)
    assert 'localStorage.getItem("dero.leave") !== "0"' in js and "askToLeave(now, next)" in js
    assert "to.pathname !== new URL(form.action).pathname" in js and "if (next === now) return;" in js
    # a reload keeps the query: the address is set before the request (not after the answer), and what was typed in
    # the last moments is kept in the browser for a reload
    assert "const syncAddress = (q) =>" in js and "syncAddress(q);" in js and "history.replaceState(null" in js
    assert js.count("history.replaceState") == 1  # only there, and not again after the response
    assert 'const DRAFT = "dero.query"' in js and '=== "reload"' in js and "DRAFT_MS" in js
    # the dropdowns can write explicit terms (a setting, off by default): a signed sort even for the default and
    # "every creator" as a *; otherwise what changes nothing is left out
    assert 'DEFAULT_SORT = "-created"' in js and "function sortTermValues(value, defaultDesc, explicit)" in js
    assert 'localStorage.getItem("dero.explicit") === "1"' in js and "writeSort(q, deriveSort(" in js
    assert 'details.dataset.key === "creator" ? ["*"] : all' in js and 'values.includes("*")' in js
    assert "q-empty" in js and "empty: values.length === 0" in js and not re.search(r"t\.key !== \"sortby\"\)", js)
    assert css_rule(css, ".q-term.q-empty")["background"] == "none"  # no value yet: drawn as an outline
    assert css_rule(css, ".target-head")["color"] == "var(--muted)"  # the ellipsis of a cut target is grey ...
    assert css_rule(css, ".target-head > span")["color"] == "var(--text)"  # ... and the address itself is not
    assert "--c: var(--q-visits)" in css and "--q-not: #e00000" in css and css.count("--q-not:") == 3


def test_targets_lose_https_and_keep_their_end_when_the_middle_is_cut():
    def parts(url):
        box = str(target_box(url))
        return list(
            re.search(r'target-head"><span>(.*?)</span></span><span class="target-tail">(.*?)</span>', box).groups()
        )

    assert parts("https://github.com/kfmndev/podutils") == ["github.com/kfmndev", "/podutils"]  # the last path part
    assert parts("http://example.com/page") == ["example.com", "/page"]  # from the domain on, whatever the scheme
    assert parts("ftp://files.example.com/a.zip") == ["files.example.com", "/a.zip"]
    assert "".join(parts("https://user@evil.example/x")) == "user@evil.example/x"  # a login in front stays visible
    assert parts("https://example.com/") == ["", "example.com/"]  # nothing to cut off
    assert parts("https://example.com/" + "x" * 40) == ["example.com/" + "x" * 28, "x" * 12]  # no usable last part
    assert parts("https://a.com/<b>&") == ["a.com", "/&lt;b&gt;&amp;"]  # escaped
    assert 'title="https://github.com/kfmndev/podutils"' in str(target_box("https://github.com/kfmndev/podutils"))
    # the common www. is hidden too (the whole address stays in the tooltip); only in front of a domain
    assert "".join(parts("https://www.example.com/page")) == "example.com/page"
    assert "".join(parts("http://www.example.co.uk/a/b")) == "example.co.uk/a/b"
    assert "".join(parts("https://www.com/page")) == "www.com/page"  # (that is the host itself)
    assert "".join(parts("https://sub.www.example.com/")) == "sub.www.example.com/"  # only the very first label
    assert "".join(parts("https://example.com/www.page.html")) == "example.com/www.page.html"  # not in the path
    assert 'title="https://www.example.com/page"' in str(target_box("https://www.example.com/page"))


def test_a_plus_after_an_operator_in_the_address_is_warned_about(client):
    def warned(address):
        return "</code> means a space" in client.get(address, headers=USER).get_data(as_text=True)

    assert (
        warned("/admin/?q=sort_by=+visits") and warned("/admin/?q=expires%3C+30d") and warned("/admin/?q=created>+7d")
    )
    assert not warned("/admin/?q=sort_by%3D%2Bvisits")  # an encoded plus is fine
    assert not warned("/admin/?q=a+b") and not warned("/admin/?q=status%3Dactive+slug%3Dabc")  # plus as a space
    assert not warned("/admin/") and not warned("/admin/?other=sort_by=+visits")


def test_share_button_sits_next_to_the_search_label(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    label = html[html.index('<span class="field-label">') : html.index('<div class="qfield">')]
    share = re.search(r'<button[^>]*id="q-share"[^>]*>.*?</button>', label, re.S).group(0)
    assert 'class="mini copy"' in share and "disabled" in share and 'data-copy=""' in share  # nothing to copy yet
    assert "#share" in share and 'aria-label="Copy a link to this search"' in share
    assert label.index('id="q-help-toggle"') < label.index('id="q-share"')  # after the help button
    assert 'id="share"' in client.get("/static/icons.svg").get_data(as_text=True)


def test_search_placeholder_has_plain_spacing_and_ends_in_an_ellipsis(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    placeholder = re.search(r'<input[^>]*id="q"[^>]*placeholder="([^"]*)"', html).group(1)
    assert "  " not in placeholder  # no double space (the CSS word spacing made it a huge gap)
    assert placeholder.startswith(
        "Search links, or try status=expired"
    )  # no indent of its own: the padding is the inset
    for example in ("visits&gt;10", "created&gt;-7d", "sort_by=-visits"):
        assert example in placeholder  # examples of what the language can do
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert css_rule(css, ".qfield input.qinput::placeholder")["word-spacing"] == "normal"
    assert css_rule(css, ".qfield input.qinput:placeholder-shown")["text-overflow"] == "ellipsis"


def test_the_leave_dialog_is_on_the_list_page(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    dialog = html[
        html.index('<dialog id="leave-query"') : html.index("</dialog>", html.index('<dialog id="leave-query"'))
    ]
    assert (
        "Discard this search?" in dialog
        and 'value="discard"' in dialog
        and 'value="keep" class="btn" autofocus' in dialog
    )
    assert 'id="leave-now"' in dialog and 'id="leave-next"' in dialog and 'id="leave-effect"' in dialog
    assert "leave-query" not in client.get("/admin/rules", headers=ADMIN).get_data(as_text=True)  # no list, no search


def test_long_slugs_are_cut_in_displays_but_whole_in_the_editor(client):
    slug = "abcdefghij-klmnopqrst-uvwxyz"  # 28 characters
    post(client, "/admin/links", USER, target="https://example.com/long", slug=slug)
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert (
        f'<code class="slug" title="{slug}">abcdefghij<span class="hl-symbol">-</span>klmnopqrs…</code>' in html
    )  # 20 characters, then an ellipsis
    assert f'value="{slug}"' in html  # the edit field holds all of it
    post(client, "/admin/links", USER, target="https://example.com/long2", slug="z" * 40)
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    start = html.index('<span class="base">', html.index('id="new-link-notices"'))
    created = html[start : html.index("</code>", start)].rsplit(">", 1)[
        1
    ]  # the shown text (the full slug is in the title)
    assert created == "z" * 20 + "…"  # the message after creating cuts it as well
    js = js_source(client)
    assert "code.style.transform" in js  # only the coloured box scrolls, the clip stays put


def test_settings_dialog_closes_with_a_cross(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    dialog = html[html.index('<dialog id="settings"') : html.index("</dialog>", html.index('<dialog id="settings"'))]
    assert 'class="mini dialog-close" aria-label="Close"' in dialog and "dialog-actions" not in dialog


def test_custom_characters_errors_name_the_problem(client):
    def error(chars):
        r = post(
            client,
            "/admin/links",
            USER,
            target="https://example.com/g",
            slug_source="chars",
            alphabet_custom=chars,
            length="5",
        )
        assert r.status_code == 400
        return html_lib.unescape(r.get_data(as_text=True))

    page = error("1Il|")
    assert "<code>|</code> can't be used in a slug – use letters, digits or <code>- _ . ~</code>" in page
    assert "<code> </code>" not in error("ab c") and "space can't be used in a slug" in error("ab c")
    assert "<code>|</code> and <code>?</code> can't be used" in error("ab|?")  # two: and
    assert "<code>|</code>, <code>?</code> and <code>#</code> can't be used" in error("ab|?#")  # more: commas, and
    assert "<code>%</code>, <code>\"</code>, <code><</code>, … can't be used" in error('ab|?#%"<>')  # six at most
    assert "Use at least 2 different characters." in error("aaaa")
    js = js_source(client)
    assert "can't be used in a slug – use letters, digits or ⟨- _ . ~⟩" in js and "Use at least 2 different" in js


def test_slugs_look_the_same_in_every_message(client, app):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="a1-b")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    cell = html[html.index('<td class="col-slug') : html.index("</td>", html.index('<td class="col-slug'))]
    assert '<code class="slug">a<span class="hl-digit">1</span><span class="hl-symbol">-</span>b</code>' in cell
    r = post(client, "/admin/links", USER, target="https://example.com/b", slug="a1-b")  # error text
    assert (
        '<code class="slug">a<span class="hl-digit">1</span><span class="hl-symbol">-</span>b</code>'
        " is already taken. Choose another slug." in r.get_data(as_text=True)
    )
    post(client, "/admin/links", USER, target="https://example.com/c", slug="c2.d")  # created message
    page = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert (
        'Link created <code class="urlbox"><span class="base">localhost/</span>'
        '<code class="slug">c<span class="hl-digit">2</span><span class="hl-symbol">.</span>d</code>' in page
    )
    js = js_source(client)
    assert "function slugBox" in js and "function setRich" in js


def stream_events(client, headers, trigger=None, ticks=4):
    """Run the live stream for a few ticks; `trigger` runs after the first message and may cause visits."""
    client.application.config.update(LIVE_TICK=0.02, LIVE_MAX_TICKS=ticks)
    r = client.get("/admin/links/visits/stream", headers=headers, buffered=False)
    assert (
        r.mimetype == "text/event-stream"
        and r.headers["Cache-Control"] == "no-store"
        and r.headers["X-Accel-Buffering"] == "no"
    )
    chunks = []
    for i, chunk in enumerate(r.response):
        chunks.append(chunk.decode() if isinstance(chunk, bytes) else chunk)
        if i == 0 and trigger:
            trigger()
    return "".join(chunks)


def test_live_stream_pushes_visits_scoped_to_the_user(client, app):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="mine")
    post(client, "/admin/links", USER2, target="https://example.com/b", slug="theirs")
    body = stream_events(client, USER, lambda: [client.get("/mine"), client.get("/mine"), client.get("/theirs")])
    assert body.startswith("retry: 3000") and "event: visit" in body
    assert '"slug": "mine"' in body and '"visits": 2' in body and '"delta": 2' in body
    assert "theirs" not in body  # another user's links are not announced
    admin_body = stream_events(client, ADMIN, lambda: client.get("/theirs"))
    assert '"slug": "theirs"' in admin_body
    quiet = stream_events(client, USER)
    assert "event:" not in quiet  # nothing happened, nothing is sent


def test_live_stream_tells_the_page_when_links_come_or_go(client, app):
    body = stream_events(
        client, USER, lambda: post(client, "/admin/links", USER, target="https://example.com/n", slug="new")
    )
    assert "event: refresh" in body


def test_live_option_markup(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert 'id="live-switch"' in html and "Live visits" in html and 'data-live-url="/admin/links/visits/stream"' in html
    assert re.search(r'<tr class="item " data-id="\d+" data-visits="\d+">', html) if 'class="item' in html else True
    js = js_source(client)
    assert "new EventSource" in js and "dero:live" in js and "function poll" not in js
    assert "tr.item.visited td" in client.get("/static/style.css").get_data(as_text=True)


def test_at_least_one_column_stays(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    client.set_cookie("dero_cols", "")  # an empty choice falls back to the defaults
    assert table_columns(client.get("/admin/", headers=USER).get_data(as_text=True)) == [
        "col-slug",
        "col-target",
        "col-visits",
    ]
    client.set_cookie("dero_cols", "target")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    menu = html[html.index('id="filter-columns"') : html.index('id="reset-filters"')]
    assert (
        re.search(r'value="target" checked disabled>', menu) and menu.count(" disabled>") == 1
    )  # the only one on can't be turned off
    assert "lockLastColumn" in js_source(client)


def test_detail_buttons_are_the_last_thing_in_the_details(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    detail = html[html.index('<tr class="detail"') : html.index("</tr>", html.index('<tr class="detail"'))]
    assert (
        detail.rindex("<dl") < detail.index('id="link-1-notices"') < detail.index('class="detail-actions"')
    )  # fields, messages, then the buttons
    assert detail.index("Update</button>") > detail.index('class="detail-actions"') and detail.count("<dt>") == 5
    assert "details-top" not in detail


def test_operators_are_pills_with_the_same_padding_as_terms_and_visits_are_mono(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert re.search(r"\.q-op, \.q-paren\.q-pill \{ padding: 1px 10px 1px 3px; margin: 0 calc\(-10px - var", css)
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert '<td class="col-visits num mono">' in html


def test_query_names_follow_the_dropdowns_and_the_old_ones_still_work(client, app):
    seed_query_links(client, app)
    new = shown(client, ADMIN, "created_by=bob sort_by=slug")
    assert new == shown(client, ADMIN, "creator=bob sortby=slug") == shown(client, ADMIN, "owner=bob sort=slug") and new
    html = client.get("/admin/", headers=ADMIN, query_string={"q": "created_by=bob"}).get_data(as_text=True)
    assert "q-k-creator" not in html  # (chips are drawn in the browser)
    js = js_source(client)
    assert 'creator: ["created_by", "creator", "owner", "by"]' in js
    assert 'sortby: ["sort_by", "sortby", "sort", "order"]' in js and "KEY_ALIASES[key][0]" in js


def test_operators_get_a_remove_button_too(client):
    js = js_source(client)
    assert "function removeOperator" in js and 'dataset.kind = "operator"' in js and ".q-term, .q-group, .q-op" in js
    assert "#x" in js and 'button.textContent = "×"' not in js  # an icon, not a text glyph


def test_operators_stuck_to_other_tokens_are_not_highlighted(client):
    js = js_source(client)
    assert (
        'span(apart ? "q-op" : "q-op-tight", raw)' in js
        and 'const gap = (other) => !other || other.kind === "ws"' in js
    )
    assert ".q-op-tight" in client.get("/static/style.css").get_data(as_text=True)


def test_operators_are_outlined_and_groups_are_not_tinted(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert re.search(
        r"\.q-op, \.q-paren\.q-pill \{ padding: 1px 10px 1px 3px; margin: 0 calc\(-10px - var\(--hair, 1px\)\)"
        r" 0 calc\(-3px - var\(--hair, 1px\)\); border: var\(--hair, 1px\) solid",
        css,
    )  # a real border: a box-shadow ring is smeared differently at each fractional position
    # parentheses and groups carry no highlight: a group only has a chip's box (padding cancelled by margins)
    assert not {"background", "box-shadow", "border", "outline"} & set(css_rule(css, ".q-group"))
    assert ".q-group .q-group" not in css


def test_labels_use_hubot_sans_and_inputs_keep_the_text_font(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert "label, .label, .field-label { font-family: var(--font-head); line-height: var(--label-lh); }" in css
    assert (
        "input[type], input:not([type]), select, textarea, .multi-panel label, details.multi > summary"
        " { font-family: var(--font-text); }" in css
    )


def test_spaces_are_added_around_parentheses_while_typing(client):
    js = js_source(client)
    assert "function spaceOut" in js and 'event.inputType?.startsWith("insert")' in js  # not when deleting


def test_row_cells_centre_their_content(client):
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert re.search(r'<td class="col-slug nowrap"><span class="cell"><code class="slug">abc</code>', html)
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert ".col-slug .cell" in css and "td.narrow form { margin: 0; display: flex; align-items: center; }" in css


def test_a_negated_word_keeps_its_exclamation_mark_inside_its_chip(client):
    js = flat_js(js_source(client))
    assert 'word.classList.add("q-neg"); word.append(last);' in js


def test_all_options_of_status_and_created_by_can_be_deselected(client):
    js = js_source(client)
    assert "none = checked.length === 0 && all.length > 0" in js and 'label.textContent = "None"' in js
    assert 'negated ? "!=" : "="' in js and "set.length || mine[0].negated" in js
    # what such a selection sends: everything excluded, so nothing matches
    post(client, "/admin/links", USER, target="https://example.com/t", slug="abc")
    html = client.get("/admin/", headers=USER, query_string={"q": "status!=active,disabled,expired"}).get_data(
        as_text=True
    )
    assert "No links match." in html


def test_search_help_sits_below_the_search_bar_and_draws_its_examples_like_the_bar(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert html.index('id="q"') < html.index('id="q-help"') < html.index('id="status-label"')  # right below the bar
    assert 'class="qex mono" data-q="status=expired,disabled"' in html
    js = flat_js(js_source(client))
    assert 'help.querySelectorAll("[data-q]")' in js and "renderQuery(parseQuery(text), text, el, lists)" in js
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert css_rule(css, ".qhelp h4")["font-family"] == "var(--font-head)"


def test_every_notice_is_a_toast(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert 'src="/static/js/toasts.js"' in html and html.index("toasts.js") < html.index("new-link.js")
    js = flat_js(js_source(client))
    assert 'main.querySelectorAll(".notices > p").forEach' in js  # successes, warnings and errors all move
    assert "new MutationObserver(collect).observe(main" in js  # also those that arrive later (fetch, edit)
    assert 'toast("warn", now, { key: "query" })' in js  # the search's problems follow the results
    assert 'data-problems="' in html and 'id="filter-live"' not in html  # and there is no search status line
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert css_rule(css, ".toasts")["position"] == "fixed" and css_rule(css, ".toasts")["bottom"] == "1rem"
    assert css_rule(css, ".toasts .toast.form-live")["color"] == "var(--accent-2-ink)"  # the live toast is blue


def test_the_live_toast_is_pinned_and_follows_the_latest_visit(client):
    js = flat_js(js_source(client))
    assert 'toast("live"' in js and "‹${names[0]}›" in js and 'key: "live"' in js and 'textContent = "Live"' in js
    assert (
        'if (kind !== "live" && live) toastHost().insertBefore(el, live)' in js
    )  # the others go above it, it stays below
    assert 'if (kind === "ok") {' in js and "const arm = " in js  # only a success fades by itself
    assert 'else dismissToast("live", true)' in js  # switching Live off removes it


def test_enabling_and_disabling_a_link_is_announced(client):
    post(client, "/admin/links", USER, target="https://example.com/a", slug="abc")
    for word in ("disabled", "enabled"):
        r = post(client, "/admin/links/1/toggle", USER)
        assert r.status_code == 302
        html = client.get("/admin/", headers=USER).get_data(as_text=True)
        notice = html[html.index('id="links-notices"') :]
        assert (
            f'Link <code class="slug">abc</code> {word}</span>' in notice[: notice.index("</div>")]
            and 'class="form-ok"' in notice
        )
    assert 'class="form-ok"' not in client.get("/admin/", headers=USER).get_data(as_text=True)  # shown once
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert css_rule(css, ".form-ok")["color"] == "var(--q-status)"
    assert "border-left" not in css_rule(css, ".toasts .toast")


def test_the_page_scales_with_one_root_size_and_the_search_bar_keeps_its_pixel_geometry(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert css_rule(css, "html")["font-size"] == "115%"  # the one value that sizes the whole page
    assert css_rule(css, "main")["max-width"] == "62.5rem" and css_rule(css, ".btn")["height"] == "var(--control-h)"
    # the chips' padding, their negative margins and the word spacing are exact pixels the script relies on
    assert (
        css_rule(css, ".q-term")["padding"] == "1px 10px 1px 3px"
        and css_rule(css, ".q-term")["margin"] == "0 -10px 0 -3px"
    )
    assert re.search(r"\.qhighlight, \.qfield input\.qinput, \.qfield input\.qinput:focus \{ word-spacing: 15px;", css)
    assert "media (max-width: 760px)" in css  # breakpoints stay in pixels


def test_slugs_share_one_smaller_mono_size_everywhere(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    size = re.search(r"--slug-size: ([\d.]+rem)", css)
    assert size and float(size.group(1)[:-3]) < 0.8125  # mono looks bigger than the text at the same size
    # the box, the coloured copy behind the input and the input itself must have the very same size
    assert re.search(r"code\.slug, :where\([^)]*\) code:not\(\.urlbox\) \{[^}]*font-size: var\(--slug-size\)", css)
    assert css_rule(css, ".slug-group input.url-input")["font-size"] == "var(--slug-size)"
    assert css_rule(css, ".slug-hl code.slug")["font-size"] == "var(--slug-size)" and "font: var(--slug-size)" in css


def test_every_icon_has_the_same_line_width_whatever_its_size(client):
    sprite = client.get("/static/icons.svg").get_data(as_text=True)
    assert 'stroke-width="' not in sprite  # no icon draws its own width
    assert sprite.count("var(--icon-line, 1.4px)") == sprite.count("<symbol")  # all take the one setting
    shapes = re.findall(r"<(?:circle|path|line|rect|polyline|polygon|ellipse)\b[^>]*>", sprite)
    assert shapes and all('vector-effect="non-scaling-stroke"' in shape for shape in shapes)  # not scaled with the icon
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert "--icon-line: 1.4px" in css


def test_base_addresses_are_displayed_without_their_protocol(client):
    js = flat_js(js_source(client))
    assert 'base.textContent = full.slice(0, cut).replace(/^https?:\\/\\//, "")' in js  # the delete dialog
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert '<span class="slug-prefix">http' not in html  # the new link's field and the edit fields
    post(client, "/admin/links", USER, target="https://example.com", slug="abc")
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert 'data-copy="http://localhost/abc"' in html and 'href="http://localhost/abc"' in html  # copy and open keep it


def test_slug_boxes_centre_their_text_with_the_box_not_a_line_height(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    # measured: with a numeric line height the text sat up to 1px high in some boxes; a flex box with the font's
    # own (normal) line height centres it in every one of them (the slug boxes and the other boxes of a notification)
    assert re.search(
        r"code\.slug, :where\([^)]*\) code:not\(\.urlbox\) \{ display: inline-flex; align-items: center; "
        r"line-height: normal;",
        css,
    )
    assert css_rule(css, "code.urlbox > code.slug")["display"] == "inline-flex"


def test_boxes_in_a_toast_have_one_height_and_the_lines_leave_room_for_them(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert css_rule(css, ".toasts .toast")["line-height"] == "1.5"
    assert css_rule(css, ".toast code:not(.urlbox)")["height"] == "1.5em"  # slug boxes and the others alike
    block = css_rule(css, "code.urlbox > code.slug")
    assert block["height"] == "1.5em" and css_rule(css, "code.urlbox")["line-height"] == "1"  # the outer box fits it


def test_the_knobs_of_the_sliders_are_centred_with_one_gap_on_every_side(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    track = css_rule(css, ".switch")
    assert track["--g"] == "calc((var(--h) - 2px - var(--k))/2)"  # track height, its border and the knob decide the gap
    knob = css_rule(css, ".switch .track::after")
    assert knob["top"] == "var(--g)" and knob["left"] == "var(--g)" and knob["width"] == "var(--k)"
    assert "translateX(calc(var(--w) - 2px - 2 * var(--g) - var(--k)))" in css  # and the same gap at the other end
    assert "--toggle-gap: calc((2rem - 2px - 1.5rem) / 2)" in css  # the sun and moon toggle: the same idea
    assert css_rule(css, ".theme-toggle::before")["top"] == "var(--toggle-gap)"
    assert "--toggle-knob: calc(100% - var(--toggle-gap) - 1.5rem)" in css


def test_the_base_address_and_the_slug_box_have_one_gap_everywhere(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert "--slug-gap: 0.14rem" in css
    assert css_rule(css, ".slug-prefix")["padding"] == "0 var(--slug-gap) 0 0.625rem"  # the new link and the edit field
    assert css_rule(css, ".confirm-base")["margin-right"] == "var(--slug-gap)"  # the delete dialog
    assert css_rule(css, "code.urlbox > code.slug")["margin"] == "-1px -1px -1px var(--slug-gap)"  # a toast's address


def test_the_help_mentions_times_in_dates(client):
    html = client.get("/admin/", headers=USER).get_data(as_text=True)
    assert 'data-q="created&gt;=2026-11-05T14:30"' in html and 'data-q="created&gt;-3h"' in html
    js = flat_js(js_source(client))
    assert "[+-]?\\d{1,5}(h|min)" in js and "(\\d{2})(?::(\\d{2})(?::(\\d{2}))?)?" in js  # the browser accepts them too


def test_the_search_bar_shows_the_query_without_font_ligatures(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    rule = css_rule(css, ".qhighlight, .qfield input.qinput, .qfield input.qinput:focus")
    assert rule["font-variant-ligatures"] == "none" and "calt" in rule["font-feature-settings"]  # <- stays <-


def test_a_toast_has_one_gap_around_its_icon_text_and_x(client):
    css = flat_css(client.get("/static/style.css").get_data(as_text=True))
    assert "--toast-gap: 0.625rem" in css
    toast = css_rule(css, ".toasts .toast")
    assert toast["padding"] == "0.5rem var(--toast-gap)"  # the edge, left and right
    assert toast["gap"].startswith("calc(var(--toast-gap) -")  # between icon, text and x (less the letters' own space)
    js = js_source(client)
    # the ink of every icon a notification can show is known, so its box can be pulled in to the lines
    for name in (
        "plus save equal power power-off trash arrow-up-down check copy share alert link clock link-off lock ban type "
        "calendar wifi-off"
    ).split():
        assert re.search(rf'"?{re.escape(name)}"?: \[', js), name
    assert "function fitIcon" in js and 'viewBox="5.2 5.2 13.6 13.6"' in js  # and the x is cropped to its lines
