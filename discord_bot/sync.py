"""Background worker: analyses a player's WHOLE match history so their stats represent all their games.

Riot has no "career stats" endpoint: every game is one API call. So this works through the history slowly, in the background,
and remembers each game it has analysed (table match_stats):
  * it paces itself (SYNC_CALLS_PER_2MIN) and leaves room for the bot's own commands;
  * a restart resumes where it stopped, and an update only fetches games it hasn't seen yet;
  * the player's stats are recomputed as it goes, so profiles fill in while it runs.
"""
import asyncio
import json
import sqlite3
import traceback
from functools import lru_cache
from pathlib import Path

import aiohttp

import riot

SAVE_EVERY = 25          # recompute and save the player's stats after this many new games
STAT_COLUMNS = ["recent_games", "recent_win_rate", "avg_kda", "avg_kills", "avg_deaths", "avg_assists",
                "avg_cs_per_min", "avg_vision_per_min", "main_role", "secondary_role"]
ROW_COLUMNS = ["puuid", "match_id", "queue", "win", "kills", "deaths", "assists", "cs", "vision", "duration", "role", "champion"]


@lru_cache(maxsize=1)
def champion_names():
    """match-v5 calls Wukong "MonkeyKing": map that back to the display name, using the website's champion list."""
    index = Path(__file__).parent.parent / "web" / "assets" / "champions" / "index.json"
    return {file.lower(): name for name, file in json.loads(index.read_text(encoding="utf-8")).items()}


def set_top_champions(db, puuid):
    """The three champions this player has played most in ranked (solo or flex), from the games analysed so far."""
    rows = db.execute("SELECT champion, COUNT(*), SUM(win) FROM match_stats WHERE puuid = ? AND queue IN (420, 440) "
                      "AND duration >= 300 AND champion != '' GROUP BY champion ORDER BY COUNT(*) DESC, SUM(win) DESC, champion LIMIT 3",
                      (puuid,)).fetchall()
    top = json.dumps([{"name": champion_names().get(c.lower(), c), "games": n, "wins": w} for c, n, w in rows])
    db.execute("UPDATE players SET top_champions = ? WHERE puuid = ?", (top, puuid))
    db.commit()
    return top


def store_rows(db, puuid, rows):
    """Remember analysed games. Games already stored are left alone."""
    db.executemany(f"INSERT OR IGNORE INTO match_stats ({', '.join(ROW_COLUMNS)}) VALUES ({', '.join('?' * len(ROW_COLUMNS))})",
                   [(puuid, *(r[c] for c in ROW_COLUMNS[1:])) for r in rows])
    db.commit()


def recompute(db, puuid, queue_name, total):
    """Aggregate every stored game of this player's queue into their players row. Returns the number of games analysed."""
    qids = dict(riot.MATCH_QUEUES)[queue_name]
    rows = [dict(r) for r in db.execute(
        f"SELECT * FROM match_stats WHERE puuid = ? AND queue IN ({', '.join('?' * len(qids))})", (puuid, *qids))]
    stats = riot.aggregate(rows)
    sets = ", ".join(f"{c} = ?" for c in STAT_COLUMNS) + ", stats_queue = ?, stats_total = ?, stats_synced = ?"
    db.execute(f"UPDATE players SET {sets} WHERE puuid = ?",
               (*(stats[c] for c in STAT_COLUMNS), queue_name, total, len(rows), puuid))
    set_top_champions(db, puuid)                              # (commits)
    return len(rows)


class Syncer:
    def __init__(self, db, per_2min=50, sleep=asyncio.sleep, log=print, report=print):
        self.db, self.sleep, self.log, self.report = db, sleep, log, report
        self.delay = 120 / max(1, per_2min)          # seconds between Riot calls (the dev key allows 100 per 2 minutes in total)
        self.queue, self.queued = asyncio.Queue(), set()

    def enqueue(self, puuid):
        """Ask for a player's history to be (re)analysed. Asking twice while it is waiting does nothing."""
        if puuid not in self.queued and not puuid.startswith("dummy-"):      # mock players (/dummy) have no Riot account
            self.queued.add(puuid)
            self.queue.put_nowait(puuid)

    def enqueue_unfinished(self):
        """After a restart: pick up everyone whose history wasn't fully analysed."""
        for r in self.db.execute("SELECT puuid FROM players WHERE verified = 1 AND (stats_total IS NULL OR stats_synced IS NULL OR stats_synced < stats_total)"):
            self.enqueue(r["puuid"])

    def enqueue_everyone(self):
        """Periodic refresh: new games since last time (cheap: only unseen games are fetched)."""
        for r in self.db.execute("SELECT puuid FROM players WHERE verified = 1"):
            self.enqueue(r["puuid"])

    async def run(self):
        """The worker loop: one player at a time, so the pacing is shared."""
        riot.PRIORITY.set(2)                                   # history is the least urgent use of the Riot key
        while True:
            puuid = await self.queue.get()
            try:
                await self.sync_one(puuid)
            except riot.RiotError as e:
                self.report(f"[sync] stopped for now: {e}")
                await self.sleep(60)                                   # e.g. an expired key: don't hammer
            except Exception:
                self.report(traceback.format_exc())
            finally:
                self.queued.discard(puuid)

    async def _riot(self, fn, *args, **kw):
        """Call Riot; if it says 'slow down', wait as long as it asks and try again."""
        for _ in range(8):
            try:
                return await fn(*args, **kw)
            except riot.RiotError as e:
                wait = getattr(e, "retry_after", None)
                if wait is None:
                    raise
                self.log(f"[sync] rate limited, waiting {wait + 1}s")
                await self.sleep(wait + 1)
        raise riot.RiotError("Riot kept rate limiting; will try again later.")

    async def _pace(self):
        await self.sleep(self.delay)

    async def sync_one(self, puuid):
        row = self.db.execute("SELECT platform, game_name, tag_line FROM players WHERE puuid = ? AND verified = 1 AND summoner_level IS NOT NULL", (puuid,)).fetchone()
        if not row or not row["platform"]:
            return                                                     # gone, not verified, or profile not pulled yet
        reg = f"https://{riot.CLUSTER[row['platform']]}.api.riotgames.com"
        who = f"{row['game_name']}#{row['tag_line']}"
        async with aiohttp.ClientSession() as s:
            ids, queue_name = await self._riot(riot.history_ids, s, reg, puuid, pace=self._pace)
            if not ids:
                return
            known = {r[0] for r in self.db.execute("SELECT match_id FROM match_stats WHERE puuid = ?", (puuid,))}
            todo = [i for i in ids if i not in known]
            recompute(self.db, puuid, queue_name, len(ids))          # at least record the total, so profiles can show progress
            if todo:
                self.log(f"[sync] {who}: {len(todo)} new games to analyse ({len(known)} already done, {len(ids)} in total)")
            for n, mid in enumerate(todo, 1):
                await self._pace()
                match = await self._riot(riot._get, s, f"{reg}/lol/match/v5/matches/{mid}", optional=True)
                row_ = riot.extract_row(puuid, match) if match else None
                if row_ is None:                                       # Riot no longer has the game: remember that, so it isn't asked for again
                    row_ = {"match_id": mid, "queue": dict(riot.MATCH_QUEUES)[queue_name][0], "win": 0, "kills": 0, "deaths": 0, "assists": 0,
                            "cs": 0, "vision": 0, "duration": 0, "role": "", "champion": ""}   # (duration 0: counted as done, left out of the stats)
                store_rows(self.db, puuid, [row_])
                if n % SAVE_EVERY == 0:
                    recompute(self.db, puuid, queue_name, len(ids))
            if todo:
                done = recompute(self.db, puuid, queue_name, len(ids))
                self.log(f"[sync] {who}: finished, {done} games analysed")
