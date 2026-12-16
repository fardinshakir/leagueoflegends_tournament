# League of Legends tournament manager

A Discord bot plus a small read-only website for running a community League of Legends tournament.

- **Players** register with `/register Name#TAG` and prove the account is theirs by setting a profile icon (`/verify`).
  Only after that does the bot pull their ranked stats and save them.
- **Teams** of five are created with `/team create`; lanes are assigned from each player's main and secondary role.
- **The website** shows players, teams and a bracket with match details (draft, objective timeline, gold graph, scoreboards).

```
discord_bot/   the bot (py-cord): bot.py starts it, core.py and roles.py are shared, riot.py/sync.py talk to Riot,
               and cogs/ holds the commands: registration.py, profiles.py, team.py, admin.py
database/      SQLite schema + helpers, and a demo-data generator
web/           the read-only website (Python standard library only, no dependencies)
```

## Run it locally

Python 3.11 or newer.

```bash
pip install -r discord_bot/requirements.txt
cp discord_bot/sample.env discord_bot/.env      # then fill in the values (never commit .env)
python discord_bot/bot.py                        # the bot
python web/server.py                             # the site, at http://127.0.0.1:8000
```

`discord_bot/.env`:

| Variable | What |
|---|---|
| `DISCORD_TOKEN` | the bot token (Discord Developer Portal → Bot) |
| `GUILD_ID` | your server's id; commands are registered there so they appear instantly |
| `RIOT_API_KEY` | from developer.riotgames.com. A development key expires every 24 hours; apply for a personal key to avoid that |
| `RIOT_MATCH_COUNT` | games sampled instantly at registration so the profile isn't empty (default 20) |
| `SYNC_CALLS_PER_2MIN` | Riot calls the background sync may use (default 50 of the dev key's 100 per 2 min) |
| `RIOT_MAX_GAMES` | most games analysed per player (default 2000) |
| `RIOT_LIMITS` | your key's limits as `calls/seconds` pairs (default `20/1,100/120`, a development or personal key; production is `500/10,30000/600`). Calls queue rather than fail: commands first, then new players' stats, then history |
| `CAPTAIN_ROLE` | role name or id needed to `/team create` (default `Captain`; empty = anyone can). Staff can always create |
| `VERIFIED_ROLE` / `UNVERIFIED_ROLE` | role names (or ids). Verifying gives the first and removes the second (default `Verified` / `Unverified`; empty `VERIFIED_ROLE` turns it off) |

**Roles:** create a `Verified` role (and optionally `Unverified`) in your server, give the bot the **Manage Roles** permission,
and drag the bot's own role *above* both roles in Server Settings → Roles. Discord refuses otherwise; the bot logs a check at startup
and tells you if it can't assign them. Running `/verify` as an already-verified player also hands out the role.

**Ranks and stats:** the rank shown is Solo/Duo, else Flex, else unranked. KDA, CS, vision and roles cover **all** of a player's
games in the same queue (Solo/Duo, else Flex, else normals). Riot has no career-stats endpoint, so a background worker analyses the
history one game per API call (about 600 games ≈ 24 min at the default pace), saves progress, resumes after a restart, and later
fetches only new games. Profiles fill in while it runs and say "still syncing".

## Bot commands

| Command | |
|---|---|
| `/register Name#TAG` | starts registration: private message with an icon to set. Nothing is saved yet |
| `/verify` | checks the icon; on a match saves the player and posts their profile |
| `/update` | refreshes your stats |
| `/info [user] [riot_id]` | shows a player's profile |
| `/apitest [riot_id]` | bot owner only: checks the Riot key against every API the bot uses |
| `/team create` | creates a team of five (needs the Captain role; you must be on it, unless you're Staff). You become its captain |
| `/team info <team>` | shows a team's roster, ranks and captain |
| `/team rename`, `/team add`, `/team kick` | captain or Staff; once a team is in the bracket, Staff only |
| `/team captain <team> <player>` | hand the captaincy to a teammate (captain or Staff) |
| `/team leave` | leave your team (a captain hands over first) |
| `/team remove` | deletes a team that isn't in the bracket (Staff, server managers or the bot owner) |
| `/tournament start` | Staff: seeds teams by average rank and opens Swiss round 1 (16 teams → 3 wins/3 losses, top 8 to a knockout; 6+ teams needed). Locks `/team create` |
| `/tournament status`, `/tournament reset confirm` | show the round and standings; Staff wipes the bracket |
| `/match start <match>` | captain or Staff: marks a match live and posts the lobby; the lower seed picks side. Finished games are detected automatically from Riot match history |
| `/match report <match> <riot_match_id>` | manual fallback if detection misses a game |
| `/match result <match> <team>` | Staff: set a winner directly |
| `/allowswitch <user>` | Staff: lets a player who is on a team switch Riot accounts once (otherwise their account is locked) |
| `/dummy create [swiss\|swiss-live\|knockout\|knockout-live]`, `/dummy remove` | bot owner: fill/clear mock teams, players and matches. They show only on the website's `/demo` page, never on the real pages |
| `/unregister <user>`, `/unverified`, `/inqueue`, `/ping` | Staff and owner tools |

## The website

Read-only, public pages: **Players**, **Teams**, **Bracket**. Settings (all optional environment variables):

| Variable | Default | |
|---|---|---|
| `WEB_HOST` | `127.0.0.1` | keep it on localhost and put a reverse proxy in front |
| `WEB_PORT` | `8000` | |
| `TOURNAMENT_DB` | `database/tournament.db` | |
| `TOURNAMENT_NAME` | `Tournament` | shown in the header and on the home page |
| `TOURNAMENT_DATE` / `TOURNAMENT_FORMAT` | unset | free text for the home page table; the row is hidden when unset |
| `WEB_ID_SALT` | random each start | secret used to make the opaque player ids |

What it is careful about:

- **No identities leak.** Discord IDs and Riot account IDs (puuid) are never sent to the browser; players get an opaque id.
  Only an explicit list of columns is served, so a column added later stays private until it is listed in `web/server.py`.
- **Strict Content-Security-Policy** (no inline scripts or styles), plus `nosniff`, no framing, no referrer, same-origin only.
- All text from the database goes into the page with `textContent`, never as HTML.
- Only `GET`/`HEAD`; the database is opened read-only; a busy database is a `503`, never an empty page.
- `robots.txt` asks search engines not to index it.

Sample data for development: `python database/seed_dummy.py` (100 players, 20 teams, a finished bracket),
`--swiss` plays a full Swiss + knockout, `--swiss --live` stops mid-Swiss with a live match, `--live` leaves a knockout match live.
`python database/seed_dummy.py --clear` removes only that data.
`--live` loads the same tournament but only partway through (a live match, upcoming ones, undecided slots).
To test with real Riot data, `python database/import_match.py "Name#TAG"` (or a match id) puts one finished game on the Bracket page; `--clear` removes it.

## Deploying

The site speaks plain HTTP, so run it behind a reverse proxy (Caddy or nginx) that provides HTTPS, and only open ports 80/443.

1. **Rotate secrets first.** If a bot token or Riot key was ever pasted into a file, a chat or a commit, reset it.
2. Create `discord_bot/.env` on the server (`chmod 600`), owned by the user that runs the services.
3. Run the bot and `web/server.py` as two systemd services under an unprivileged user, restarting on failure.
4. Proxy to `127.0.0.1:8000`; add `Strict-Transport-Security` at the proxy and, if the roster should be private, basic auth.
5. Back up `database/tournament.db` (for example with `sqlite3 tournament.db ".backup backup.db"` on a schedule).

## Credits and legal

This project is not endorsed by Riot Games and does not reflect the views or opinions of Riot Games or anyone officially involved
in producing or managing Riot Games properties. Riot Games, and all associated properties are trademarks or registered trademarks of
Riot Games, Inc. Rank emblems, role icons and champion artwork in `web/assets/` are the property of Riot Games.
