"""Read-only web viewer for the tournament database.

    python web/server.py                          # http://127.0.0.1:8000
    WEB_HOST=127.0.0.1 WEB_PORT=8080 python web/server.py

It only ever reads the database, and it only serves what the page needs:
  * Discord IDs and Riot account IDs (puuid) never leave the server. Players get an opaque id that changes on restart.
  * Only an explicit list of columns is exposed, so a column added to the database later is private until listed here.
Meant to run on localhost behind a reverse proxy (nginx / Caddy) that does HTTPS, rate limiting and, if you want one, a login.
"""
import hashlib
import json
import os
import secrets
import sqlite3
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = Path(__file__).parent
DB = Path(os.environ.get("TOURNAMENT_DB") or ROOT.parent / "database" / "tournament.db")
ASSETS = (ROOT / "assets").resolve()
BUSY_TIMEOUT = 5                      # seconds to wait if the bot is mid-write before answering 503

# ---- what may be served ----
PAGES = {                             # url -> (file, content type, cache policy)
    "/": ("index.html", "text/html; charset=utf-8", "no-store"),
    "/demo": ("index.html", "text/html; charset=utf-8", "no-store"),
    "/index.html": ("index.html", "text/html; charset=utf-8", "no-store"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8", "no-cache"),
    "/theme.js": ("theme.js", "text/javascript; charset=utf-8", "no-cache"),
    "/style.css": ("style.css", "text/css; charset=utf-8", "no-cache"),
}
ASSET_TYPES = {".png": "image/png", ".svg": "image/svg+xml", ".json": "application/json", ".woff2": "font/woff2"}
ROBOTS = b"User-agent: *\nDisallow: /\n"           # a player roster shouldn't be indexed by search engines

# The page loads scripts and styles from this server only; the one outside host is Riot's image CDN (profile icons).
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' https://ddragon.leagueoflegends.com; font-src 'self'; "
                               "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), interest-cohort=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}

PLAYER_FIELDS = """game_name tag_line summoner_level icon_url platform tier division lp wins losses win_rate rank_queue stats_queue stats_total stats_synced
    flex_tier flex_division flex_lp flex_wins flex_losses mastery_score top_champions recent_games recent_win_rate
    avg_kda avg_kills avg_deaths avg_assists avg_cs_per_min avg_vision_per_min main_role secondary_role
    verified verified_at rank_updated created_at discord_name""".split()
MATCH_FIELDS = "id round slot team_a team_b seed_a seed_b best_of winner status scheduled_at stage".split()

_SALT = os.environ.get("WEB_ID_SALT") or secrets.token_hex(16)


def public_id(discord_id):
    """A stable-while-running, unguessable stand-in for a Discord ID, so the page can tell players apart without learning who they are."""
    return hashlib.sha256(f"{_SALT}:{discord_id}".encode()).hexdigest()[:12]


class Unavailable(Exception):
    """The database is busy or unreadable right now (not the same as 'no data yet')."""


def query(sql, args=()):
    """Run a read-only query. A database or table that doesn't exist yet (the bot creates them on first start) is just 'no rows'."""
    try:
        con = sqlite3.connect(f"{DB.as_uri()}?mode=ro", uri=True, timeout=BUSY_TIMEOUT)
    except sqlite3.OperationalError:
        if not DB.exists():
            return []
        raise Unavailable()
    con.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in con.execute(sql, args)]
    except sqlite3.OperationalError as e:
        if "no such table" in str(e) or "no such column" in str(e):          # schema not set up yet (the bot does that on start)
            return []
        raise Unavailable() from e
    finally:
        con.close()


def _player(row):
    out = {"id": public_id(row["discord_id"])}
    out.update({k: row[k] for k in PLAYER_FIELDS if k in row})
    out["top_champions"] = _json(row.get("top_champions"), [])
    out["verified"] = bool(row.get("verified"))
    out["discord_avatar"] = f"/avatar/{out['id']}" if row.get("has_avatar") else None
    return out


HAS_AVATAR = "discord_avatar IS NOT NULL AS has_avatar"       # the image itself is served separately, never inside the JSON


def avatar(pid):
    """The stored PNG of the verified player with this opaque id, or None."""
    for r in query("SELECT discord_id FROM players WHERE verified = 1 AND discord_avatar IS NOT NULL"):
        if public_id(r["discord_id"]) == pid:
            found = query("SELECT discord_avatar FROM players WHERE discord_id = ?", (r["discord_id"],))
            return found[0]["discord_avatar"] if found else None
    return None


def _json(text, default):
    try:
        return json.loads(text) if text else default
    except ValueError:
        return default


# Dummy data (made by the bot's /dummy command or seed_dummy.py) is hidden from the site and shown only on /demo.
def players(demo=False):
    return [_player(r) for r in query(f"SELECT discord_id, {', '.join(PLAYER_FIELDS)}, {HAS_AVATAR} FROM players "
                                      f"WHERE verified = 1 AND puuid {'' if demo else 'NOT '}LIKE 'dummy-%'")]


def dummy_teams():
    return {r["team_id"] for r in query("SELECT m.team_id FROM team_members m JOIN players p ON p.discord_id = m.discord_id WHERE p.puuid LIKE 'dummy-%'")}


def teams(demo=False):
    """Each team with its roster: public player fields plus the member's slot."""
    result, dummy = [], dummy_teams()
    for t in query("SELECT id, name, captain_id, seed FROM teams ORDER BY name COLLATE NOCASE"):
        if (t["id"] in dummy) != demo:
            continue
        members = query(
            f"SELECT p.discord_id, {', '.join('p.' + f for f in PLAYER_FIELDS)}, p.{HAS_AVATAR}, m.slot FROM team_members m "
            "JOIN players p ON p.discord_id = m.discord_id WHERE m.team_id = ? AND p.verified = 1 ORDER BY p.game_name COLLATE NOCASE", (t["id"],))
        t["members"] = [{**_player(r), "slot": r["slot"]} for r in members]
        t["captain"] = public_id(t["captain_id"]) if t["captain_id"] else None      # the member's opaque id, never the Discord id
        del t["captain_id"]
        result.append(t)
    return result


def bracket(demo=False):
    """Every match in (round, slot) order, each with its games. Game data is parsed, and its players carry the opaque id."""
    matches = [{k: m[k] for k in MATCH_FIELDS} for m in query(f"SELECT {', '.join(MATCH_FIELDS)} FROM matches ORDER BY round, slot")]
    dummy = dummy_teams()
    is_d = lambda m: m["team_a"] in dummy or m["team_b"] in dummy
    any_d = any(map(is_d, matches))
    # a knockout slot nobody has reached has no teams: it belongs to whichever bracket exists (the two never coexist)
    matches = [m for m in matches if (is_d(m) or (any_d and m["team_a"] is None and m["team_b"] is None)) == demo]
    for m in matches:
        m["games"] = query("SELECT game_no, winner, duration_s, data FROM games WHERE match_id = ? ORDER BY game_no", (m["id"],))
        for g in m["games"]:
            g["data"] = _json(g["data"], None)
            if g["data"]:
                for p in g["data"].get("players", []):
                    p["id"] = public_id(p.pop("discord_id", ""))
    return matches


def meta(demo=False):
    return {"name": os.environ.get("TOURNAMENT_NAME", "Tournament")[:60],
            "date": os.environ.get("TOURNAMENT_DATE", "")[:60], "format": os.environ.get("TOURNAMENT_FORMAT", "")[:100]}


API = {"/api/players": players, "/api/teams": teams, "/api/bracket": bracket, "/api/meta": meta}


def _asset(path):
    """A file under web/assets, or None. The resolved path must stay inside the folder."""
    try:
        f = (ROOT / unquote(path).lstrip("/")).resolve()
        if f.is_relative_to(ASSETS) and f.is_file() and f.suffix in ASSET_TYPES:
            return f, ASSET_TYPES[f.suffix]
    except (ValueError, OSError):                     # embedded NUL bytes, over-long names, ...
        pass
    return None


class Handler(BaseHTTPRequestHandler):
    server_version = "tournament-web"                  # don't advertise the Python version
    sys_version = ""
    timeout = 15                                       # a client that stalls mid-request can't tie up a thread forever

    def do_GET(self):
        self._serve(send_body=True)

    def do_HEAD(self):
        self._serve(send_body=False)

    def send_error(self, code, message=None, explain=None):
        """Malformed requests (bad syntax, URI too long, ...). The stdlib's own HTML error page would skip our security headers."""
        phrase = HTTPStatus(code).phrase if code in HTTPStatus._value2member_map_ else "Error"
        self._send(code, f"{code} {phrase}".encode(), "text/plain; charset=utf-8")

    def _not_allowed(self):
        self._send(405, b"Method not allowed", "text/plain; charset=utf-8", extra={"Allow": "GET, HEAD"})

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = _not_allowed

    def _serve(self, send_body):
        path = urlsplit(self.path).path
        try:
            if path in API:
                demo = "demo" in parse_qs(urlsplit(self.path).query, keep_blank_values=True)
                self._send(200, json.dumps(API[path](demo), separators=(",", ":")).encode(), "application/json", send_body=send_body)
            elif path in PAGES:
                name, ctype, cache = PAGES[path]
                self._send(200, (ROOT / name).read_bytes(), ctype, cache, send_body)
            elif path.startswith("/assets/") and _asset(path):
                f, ctype = _asset(path)
                self._send(200, f.read_bytes(), ctype, "public, max-age=86400", send_body)
            elif path.startswith("/avatar/") and (png := avatar(path[len("/avatar/"):])):
                self._send(200, png, "image/png", "public, max-age=3600", send_body)
            elif path == "/robots.txt":
                self._send(200, ROBOTS, "text/plain; charset=utf-8", "public, max-age=86400", send_body)
            elif path == "/healthz":
                self._send(200, b"ok", "text/plain; charset=utf-8", send_body=send_body)
            else:
                self._send(404, b"Not found", "text/plain; charset=utf-8", send_body=send_body)
        except Unavailable:
            self._send(503, b'{"error":"database busy, try again"}', "application/json", extra={"Retry-After": "2"}, send_body=send_body)
        except Exception as e:                         # never leak a traceback to the client
            print(f"500 on {path}: {e!r}", file=sys.stderr)
            self._send(500, b"Server error", "text/plain; charset=utf-8", send_body=send_body)

    def _send(self, status, body, ctype, cache="no-store", send_body=True, extra=None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for k, v in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if send_body:
            self.wfile.write(body)


def main():
    host, port = os.environ.get("WEB_HOST", "127.0.0.1"), int(os.environ.get("WEB_PORT", "8000"))
    if host not in ("127.0.0.1", "localhost", "::1"):
        print(f"WARNING: listening on {host}. Put a reverse proxy with HTTPS in front; this server speaks plain HTTP.", file=sys.stderr)
    print(f"http://{host}:{port}", flush=True)
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()
