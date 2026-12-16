-- One row per Discord user linked to a Riot account.
-- puuid is Riot's permanent id; game_name#tag_line can change, so don't key on it.
CREATE TABLE IF NOT EXISTS players (
    discord_id     INTEGER PRIMARY KEY,
    puuid          TEXT NOT NULL UNIQUE,
    game_name      TEXT NOT NULL,
    tag_line       TEXT NOT NULL,
    summoner_level INTEGER,
    icon_url       TEXT,     -- League profile icon (Data Dragon URL)
    platform       TEXT,     -- Riot server id, e.g. na1, euw1, kr (used for external links)

    -- ranked solo/duo
    tier           TEXT,     -- NULL if unranked
    division       TEXT,     -- I..IV
    lp             INTEGER,
    wins           INTEGER NOT NULL DEFAULT 0,
    losses         INTEGER NOT NULL DEFAULT 0,
    win_rate       REAL,     -- 0..1, NULL if no games

    -- ranked flex
    rank_queue     TEXT,     -- which queue tier/division/lp/wins/losses come from: 'solo', 'flex' (no solo rank), NULL (unranked)
    stats_queue    TEXT,     -- which queue the game stats (KDA, CS, vision, roles) come from: 'solo', 'flex' or 'normal'
    stats_total    INTEGER,  -- games that queue has in the player's history
    stats_synced   INTEGER,  -- how many of them have been analysed so far (the background sync works this up to stats_total)

    flex_tier      TEXT,
    flex_division  TEXT,
    flex_lp        INTEGER,
    flex_wins      INTEGER NOT NULL DEFAULT 0,
    flex_losses    INTEGER NOT NULL DEFAULT 0,

    -- champion mastery
    mastery_score  INTEGER,  -- sum of all champion mastery levels
    top_champions  TEXT,     -- JSON: most played in ranked, [{"name","games","wins"}, ...]

    -- last RIOT_MATCH_COUNT (default 20) ranked solo games
    recent_games       INTEGER NOT NULL DEFAULT 0,
    recent_win_rate    REAL,
    avg_kda            REAL,  -- (K+A)/max(D,1) over the sample
    avg_kills          REAL,  -- per game
    avg_deaths         REAL,
    avg_assists        REAL,
    avg_cs_per_min     REAL,
    avg_vision_per_min REAL,
    main_role          TEXT,  -- primary: TOP/JUNGLE/MIDDLE/BOTTOM/UTILITY
    secondary_role     TEXT,  -- second most played (2+ games), else NULL

    -- our computed skill number (see discord_bot/riot.py)
    assigned_score INTEGER,
    assigned_tier  TEXT,     -- e.g. "GOLD II"

    rank_updated   TEXT,     -- ISO timestamp of last Riot fetch
    verified       INTEGER NOT NULL DEFAULT 0,   -- 1 once the owner proved the Riot account with the icon challenge (/verify)
    verified_at    TEXT,
    switch_ok      INTEGER NOT NULL DEFAULT 0,   -- staff approved this player (who is on a team) switching Riot accounts; cleared once used
    discord_name       TEXT,   -- server display name, shown on the website
    discord_avatar     BLOB,   -- a 64px PNG copy: Discord's own avatar URL would reveal the user id
    discord_avatar_key TEXT,   -- Discord's hash for that avatar, so it is only downloaded when it changes
    created_at     TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- Teams and rosters. A player is on at most one team (UNIQUE discord_id); change that if you run several brackets.
CREATE TABLE IF NOT EXISTS teams (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
    captain_id INTEGER REFERENCES players(discord_id) ON DELETE SET NULL,  -- who created it; NULL if a manager made it for others
    seed       INTEGER                                                       -- 1 = strongest by average rank; set when the tournament starts
);

CREATE TABLE IF NOT EXISTS team_members (
    team_id    INTEGER NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
    discord_id INTEGER NOT NULL UNIQUE REFERENCES players(discord_id) ON DELETE CASCADE,
    slot       TEXT,                      -- assigned lane on this team (TOP/JUNGLE/MIDDLE/BOTTOM/UTILITY), NULL = unassigned
    PRIMARY KEY (team_id, discord_id)
);

-- Matches, in two stages: 'swiss' (round = Swiss round, slot = just an order) and 'knockout' (a single-elimination bracket:
-- round 1 is the first round and slot the position in it, so the two matches feeding (round r, slot s) are (r-1, 2s) and
-- (r-1, 2s+1)). A NULL team means "to be decided".
CREATE TABLE IF NOT EXISTS matches (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    round        INTEGER NOT NULL,
    slot         INTEGER NOT NULL,
    team_a       INTEGER REFERENCES teams(id),
    team_b       INTEGER REFERENCES teams(id),
    seed_a       INTEGER,
    seed_b       INTEGER,
    best_of      INTEGER NOT NULL DEFAULT 1,
    winner       INTEGER REFERENCES teams(id),
    status       TEXT NOT NULL DEFAULT 'scheduled',   -- scheduled | live | done
    scheduled_at TEXT,
    stage        TEXT NOT NULL DEFAULT 'knockout',    -- swiss | knockout
    started_at   TEXT,                                -- when /match start (or the end of the last game) said the next game could begin
    channel_id   INTEGER,                             -- where the bot announces this match's results
    UNIQUE (stage, round, slot)
);

-- One row per game in a series. data is JSON (team totals, per-minute gold and kill timelines, player lines);
-- its exact shape is documented at the top of database/bracket_sim.py.
CREATE TABLE IF NOT EXISTS games (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    match_id   INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    game_no    INTEGER NOT NULL,
    winner     INTEGER REFERENCES teams(id),
    duration_s INTEGER,
    data       TEXT,
    riot_match_id TEXT,                               -- Riot's id for the game, so one game is never saved twice (unique index: see db.py)
    UNIQUE (match_id, game_no)
);

-- A registration waiting for its icon challenge (/register started it, /verify finishes it). Short-lived, and kept here
-- instead of in the bot's memory so that restarting or redeploying the bot doesn't hand anyone a new icon halfway through.
CREATE TABLE IF NOT EXISTS pending_registrations (
    discord_id INTEGER PRIMARY KEY,
    puuid      TEXT NOT NULL,
    game_name  TEXT NOT NULL,
    tag_line   TEXT NOT NULL,
    icon       INTEGER NOT NULL,     -- the profile icon they must set
    started_at REAL NOT NULL,        -- unix time
    expires_at REAL NOT NULL
);

-- One row per game a player has been analysed on: what the background sync has done, so it can resume after a restart and only
-- ever fetch games it hasn't seen. The stats on the players table are aggregated from these rows. Never served by the website.
CREATE TABLE IF NOT EXISTS match_stats (
    puuid    TEXT    NOT NULL,
    match_id TEXT    NOT NULL,
    queue    INTEGER NOT NULL,
    win      INTEGER NOT NULL,
    kills    INTEGER NOT NULL,
    deaths   INTEGER NOT NULL,
    assists  INTEGER NOT NULL,
    cs       INTEGER NOT NULL,
    vision   INTEGER NOT NULL,
    duration INTEGER NOT NULL,       -- seconds
    role     TEXT,
    champion TEXT,
    PRIMARY KEY (puuid, match_id)
);
