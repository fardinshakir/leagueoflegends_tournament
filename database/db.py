import sqlite3
from pathlib import Path

HERE = Path(__file__).parent
DB_PATH = HERE / "tournament.db"


def connect() -> sqlite3.Connection:
    """Open the DB, creating tables on first use."""
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.execute("PRAGMA journal_mode = WAL")        # the website reads while the bot writes: WAL lets both happen at once
    con.executescript((HERE / "schema.sql").read_text())
    # Migration: CREATE IF NOT EXISTS won't add columns to an older DB. Add each new column here too.
    have = {r[1] for r in con.execute("PRAGMA table_info(players)")}
    for col, typ in {"icon_url": "TEXT", "avg_kills": "REAL", "avg_deaths": "REAL", "avg_assists": "REAL", "platform": "TEXT",
                     "secondary_role": "TEXT", "verified": "INTEGER NOT NULL DEFAULT 0", "verified_at": "TEXT",
                     "rank_queue": "TEXT", "stats_queue": "TEXT", "stats_total": "INTEGER", "stats_synced": "INTEGER",
                     "discord_name": "TEXT", "discord_avatar": "BLOB", "discord_avatar_key": "TEXT",
                     "switch_ok": "INTEGER NOT NULL DEFAULT 0"}.items():
        if col not in have:
            con.execute(f"ALTER TABLE players ADD COLUMN {col} {typ}")
    if "captain_id" not in {r[1] for r in con.execute("PRAGMA table_info(teams)")}:
        con.execute("ALTER TABLE teams ADD COLUMN captain_id INTEGER REFERENCES players(discord_id) ON DELETE SET NULL")
    add_columns(con, "teams", {"seed": "INTEGER"})
    if "stage" not in {r[1] for r in con.execute("PRAGMA table_info(matches)")}:
        # Older DBs have UNIQUE (round, slot). SQLite can't change that in place, so rebuild the table (foreign keys off, or the
        # drop would cascade into games). Every existing match was a knockout match.
        con.execute("PRAGMA foreign_keys = OFF")
        with con:                                                       # (create, copy, drop, rename: renaming the old table would repoint games at it)
            con.executescript(_matches_sql().replace("CREATE TABLE IF NOT EXISTS matches", "CREATE TABLE matches_new"))
            con.execute("INSERT INTO matches_new (id, round, slot, team_a, team_b, seed_a, seed_b, best_of, winner, status, scheduled_at) "
                        "SELECT id, round, slot, team_a, team_b, seed_a, seed_b, best_of, winner, status, scheduled_at FROM matches")
            con.execute("DROP TABLE matches")
            con.execute("ALTER TABLE matches_new RENAME TO matches")
        con.execute("PRAGMA foreign_keys = ON")
    add_columns(con, "matches", {"started_at": "TEXT", "channel_id": "INTEGER"})
    add_columns(con, "games", {"riot_match_id": "TEXT"})
    con.execute("CREATE UNIQUE INDEX IF NOT EXISTS games_riot_match ON games (riot_match_id)")
    return con


def add_columns(con, table, columns):
    have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
    for col, typ in columns.items():
        if col not in have:
            con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")


def _matches_sql():
    """The CREATE TABLE for matches, straight from schema.sql."""
    text = (HERE / "schema.sql").read_text()
    start = text.index("CREATE TABLE IF NOT EXISTS matches")
    return text[start:text.index(");", start) + 2]


if __name__ == "__main__":
    con = connect()
    con.execute(
        "INSERT OR REPLACE INTO players (discord_id, puuid, game_name, tag_line) VALUES (1, 'x', 'a', 'b')"
    )
    assert con.execute("SELECT game_name FROM players WHERE discord_id=1").fetchone()[0] == "a"
    con.execute("DELETE FROM players WHERE discord_id=1")
    con.commit()
    print("ok", DB_PATH)
