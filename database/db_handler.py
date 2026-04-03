import aiosqlite
import time

DB_PATH = 'scrim_data.db'

async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            CREATE TABLE IF NOT EXISTS server_caps (
                server_id INTEGER PRIMARY KEY,
                max_teams INTEGER NOT NULL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS teams (
                tag TEXT PRIMARY KEY,
                server_id INTEGER NOT NULL,
                division INTEGER NOT NULL,
                timezone TEXT NOT NULL,
                last_active INTEGER NOT NULL,
                warning_channel_id INTEGER,
                warned_inactive INTEGER DEFAULT 0,
                division_cooldown INTEGER DEFAULT 0
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS scrim_searches (
                search_id INTEGER PRIMARY KEY AUTOINCREMENT,
                tag TEXT NOT NULL,
                author_id INTEGER NOT NULL,
                channel_id INTEGER NOT NULL,
                unix_time INTEGER NOT NULL,
                min_div INTEGER,
                max_div INTEGER
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS matches (
                match_id INTEGER PRIMARY KEY AUTOINCREMENT,
                search_id INTEGER,
                team1_tag TEXT NOT NULL,
                team2_tag TEXT NOT NULL,
                team1_channel INTEGER NOT NULL,
                team2_channel INTEGER NOT NULL,
                status TEXT DEFAULT 'pending', 
                scheduled_time INTEGER NOT NULL
            )
        ''')
        await db.execute('''
            CREATE TABLE IF NOT EXISTS results (
                match_id INTEGER NOT NULL,
                team_tag TEXT NOT NULL,
                score INTEGER NOT NULL,
                opp_score INTEGER NOT NULL,
                image_url TEXT NOT NULL,
                prompt_message_id INTEGER,
                PRIMARY KEY (match_id, team_tag)
            )
        ''')
        await db.execute('CREATE TABLE IF NOT EXISTS blacklist (discord_id INTEGER PRIMARY KEY, entity_type TEXT NOT NULL, expires_at INTEGER)')
        await db.execute('CREATE TABLE IF NOT EXISTS contact_blacklist (discord_id INTEGER PRIMARY KEY, expires_at INTEGER)')
        await db.execute('CREATE TABLE IF NOT EXISTS staff_servers (server_id INTEGER PRIMARY KEY, staff_role_id INTEGER)')
        await db.execute('CREATE TABLE IF NOT EXISTS config (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
        await db.execute("INSERT OR IGNORE INTO config (key, value) VALUES ('max_division', '20')")
        await db.commit()

# --- TEAM MANAGEMENT ---
async def create_team(server_id: int, tag: str, division: int, timezone: str, warning_channel_id: int):
    """Creates a new team, checking caps and tag availability."""
    current_time = int(time.time())
    expiration_time = current_time - (30 * 24 * 3600)

    async with aiosqlite.connect(DB_PATH) as db:
        # 1. Check tag availability
        async with db.execute('SELECT server_id, last_active FROM teams WHERE tag = ? COLLATE NOCASE', (tag,)) as cursor:
            conflict = await cursor.fetchone()

        if conflict:
            if conflict[1] > expiration_time:
                return False, "protected"
            else:
                # Rename the inactive squatter and cascade the expiration to preserve their history
                await db.execute("UPDATE teams SET tag = tag || '-expired' WHERE tag = ? COLLATE NOCASE", (tag,))
                await db.execute("UPDATE scrim_searches SET tag = tag || '-expired' WHERE tag = ? COLLATE NOCASE", (tag,))
                await db.execute("UPDATE matches SET team1_tag = team1_tag || '-expired' WHERE team1_tag = ? COLLATE NOCASE", (tag,))
                await db.execute("UPDATE matches SET team2_tag = team2_tag || '-expired' WHERE team2_tag = ? COLLATE NOCASE", (tag,))
                await db.execute("UPDATE results SET team_tag = team_tag || '-expired' WHERE team_tag = ? COLLATE NOCASE", (tag,))

        # 2. Check server capacity
        async with db.execute('SELECT COUNT(*) FROM teams WHERE server_id = ?', (server_id,)) as cursor:
            team_count = (await cursor.fetchone())[0]
        
        async with db.execute('SELECT max_teams FROM server_caps WHERE server_id = ?', (server_id,)) as cursor:
            cap_row = await cursor.fetchone()
            cap = cap_row[0] if cap_row else 2
            
        if team_count >= cap:
            return False, f"cap_reached_{cap}"

        # 3. Create the team
        await db.execute('''
            INSERT INTO teams (tag, server_id, division, timezone, last_active, warning_channel_id, warned_inactive)
            VALUES (?, ?, ?, ?, ?, ?, 0)
        ''', (tag, server_id, division, timezone, current_time, warning_channel_id))
        await db.commit()
        return True, "success"

async def update_team(server_id: int, old_tag: str, new_tag: str, division: int, timezone: str, warning_channel_id: int):
    """Updates an existing team, automatically cascading tag renames across all tables."""
    current_time = int(time.time())
    expiration_time = current_time - (30 * 24 * 3600)

    async with aiosqlite.connect(DB_PATH) as db:
        # 1. Verify Ownership
        async with db.execute('SELECT server_id FROM teams WHERE tag = ? COLLATE NOCASE', (old_tag,)) as cursor:
            owner = await cursor.fetchone()
        if not owner or owner[0] != server_id:
            return False, "not_yours"

        # 2. Check tag availability if the name is changing
        if old_tag.lower() != new_tag.lower():
            async with db.execute('SELECT server_id, last_active FROM teams WHERE tag = ? COLLATE NOCASE', (new_tag,)) as cursor:
                conflict = await cursor.fetchone()
            
            if conflict:
                if conflict[1] > expiration_time:
                    return False, "protected"
                else:
                    await db.execute("UPDATE teams SET tag = tag || '-expired' WHERE tag = ? COLLATE NOCASE", (new_tag,))
                    await db.execute("UPDATE scrim_searches SET tag = tag || '-expired' WHERE tag = ? COLLATE NOCASE", (new_tag,))
                    await db.execute("UPDATE matches SET team1_tag = team1_tag || '-expired' WHERE team1_tag = ? COLLATE NOCASE", (new_tag,))
                    await db.execute("UPDATE matches SET team2_tag = team2_tag || '-expired' WHERE team2_tag = ? COLLATE NOCASE", (new_tag,))
                    await db.execute("UPDATE results SET team_tag = team_tag || '-expired' WHERE team_tag = ? COLLATE NOCASE", (new_tag,))

            # Cascade the user's rename to every table so matches don't break
            await db.execute('UPDATE teams SET tag = ?, division = ?, timezone = ?, warning_channel_id = ?, warned_inactive = 0 WHERE tag = ? COLLATE NOCASE', (new_tag, division, timezone, warning_channel_id, old_tag))
            await db.execute('UPDATE scrim_searches SET tag = ? WHERE tag = ? COLLATE NOCASE', (new_tag, old_tag))
            await db.execute('UPDATE matches SET team1_tag = ? WHERE team1_tag = ? COLLATE NOCASE', (new_tag, old_tag))
            await db.execute('UPDATE matches SET team2_tag = ? WHERE team2_tag = ? COLLATE NOCASE', (new_tag, old_tag))
            await db.execute('UPDATE results SET team_tag = ? WHERE team_tag = ? COLLATE NOCASE', (new_tag, old_tag))
        else:
            # Tag remains the same, just update attributes
            await db.execute('UPDATE teams SET division = ?, timezone = ?, warning_channel_id = ?, warned_inactive = 0 WHERE tag = ? COLLATE NOCASE', (division, timezone, old_tag))

        await db.commit()
        return True, "success"

async def get_teams_for_server(server_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute('SELECT tag, division, timezone, division_cooldown FROM teams WHERE server_id = ?', (server_id,)) as cursor:
            return await cursor.fetchall()

async def delete_team(tag: str, server_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute('DELETE FROM teams WHERE tag = ? COLLATE NOCASE AND server_id = ?', (tag, server_id)) as cursor:
            await db.commit()
            return cursor.rowcount > 0

async def update_team_activity(tag: str):
    current_time = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('UPDATE teams SET last_active = ?, warned_inactive = 0 WHERE tag = ?', (current_time, tag))
        await db.commit()

async def apply_division_cooldown(tag: str):
    cooldown_expiry = int(time.time()) + 3600
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('UPDATE teams SET division_cooldown = ? WHERE tag = ?', (cooldown_expiry, tag))
        await db.commit()

async def get_teams_to_warn():
    warning_threshold = int(time.time()) - (23 * 24 * 3600)
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute('SELECT tag, warning_channel_id FROM teams WHERE last_active < ? AND warned_inactive = 0', (warning_threshold,)) as cursor:
            return await cursor.fetchall()

async def mark_team_warned(tag: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('UPDATE teams SET warned_inactive = 1 WHERE tag = ?', (tag,))
        await db.commit()

# --- SEARCHES ---
async def get_search_count_for_team(tag: str) -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute('SELECT COUNT(*) FROM scrim_searches WHERE tag = ?', (tag,)) as cursor:
            return (await cursor.fetchone())[0]

async def create_search(tag: str, author_id: int, channel_id: int, unix_time: int, min_div: int = None, max_div: int = None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO scrim_searches (tag, author_id, channel_id, unix_time, min_div, max_div)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (tag, author_id, channel_id, unix_time, min_div, max_div))
        await db.commit()

async def get_matching_searches(unix_time: int, searcher_div: int, searcher_min_div: int = None, searcher_max_div: int = None):
    async with aiosqlite.connect(DB_PATH) as db:
        query = '''
            SELECT s.search_id, s.tag, s.author_id, s.channel_id 
            FROM scrim_searches s
            JOIN teams t ON s.tag = t.tag
            WHERE s.unix_time = ? 
            AND (s.min_div IS NULL OR s.min_div <= ?)
            AND (s.max_div IS NULL OR s.max_div >= ?)
        '''
        params = [unix_time, searcher_div, searcher_div]
        if searcher_min_div is not None:
            query += ' AND t.division >= ?'
            params.append(searcher_min_div)
        if searcher_max_div is not None:
            query += ' AND t.division <= ?'
            params.append(searcher_max_div)
        async with db.execute(query, params) as cursor:
            return await cursor.fetchall()

async def delete_search(search_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('DELETE FROM scrim_searches WHERE search_id = ?', (search_id,))
        await db.commit()

# --- MATCH HANDLING ---
async def create_match(search_id: int, team1_tag: str, team2_tag: str, team1_channel: int, team2_channel: int, scheduled_time: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO matches (search_id, team1_tag, team2_tag, team1_channel, team2_channel, scheduled_time)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (search_id, team1_tag, team2_tag, team1_channel, team2_channel, scheduled_time))
        await db.execute('DELETE FROM scrim_searches WHERE search_id = ?', (search_id,))
        await db.commit()

async def update_match_status(match_id: int, status: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('UPDATE matches SET status = ? WHERE match_id = ?', (status, match_id))
        await db.commit()

async def get_match(match_id: int):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute('SELECT team1_tag, team2_tag, team1_channel, team2_channel FROM matches WHERE match_id = ?', (match_id,)) as cursor:
            return await cursor.fetchone()

async def get_active_match_for_team(match_id: int, tag: str):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute('''
            SELECT status FROM matches 
            WHERE match_id = ? AND (team1_tag = ? OR team2_tag = ?)
            AND status IN ('pending', 'prompted')
        ''', (match_id, tag, tag)) as cursor:
            return await cursor.fetchone()

# --- RESULTS ---
async def record_result(match_id: int, team_tag: str, score: int, opp_score: int, image_url: str, prompt_message_id: int = None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO results (match_id, team_tag, score, opp_score, image_url, prompt_message_id)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(match_id, team_tag) DO UPDATE SET
                score = excluded.score,
                opp_score = excluded.opp_score,
                image_url = excluded.image_url,
                prompt_message_id = excluded.prompt_message_id
        ''', (match_id, team_tag, score, opp_score, image_url, prompt_message_id))
        await db.commit()

async def force_match_result(match_id: int, t1_tag: str, t1_score: int, t2_tag: str, t2_score: int, table_url: str):
    """Admin override to manually complete a match."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('INSERT OR REPLACE INTO results (match_id, team_tag, score, opp_score, image_url) VALUES (?, ?, ?, ?, ?)', (match_id, t1_tag, t1_score, t2_score, table_url))
        await db.execute('INSERT OR REPLACE INTO results (match_id, team_tag, score, opp_score, image_url) VALUES (?, ?, ?, ?, ?)', (match_id, t2_tag, t2_score, t1_score, table_url))
        await db.execute("UPDATE matches SET status = 'completed' WHERE match_id = ?", (match_id,))
        await db.commit()

async def delete_result(match_id: int, team_tag: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('DELETE FROM results WHERE match_id = ? AND team_tag = ?', (match_id, team_tag))
        await db.commit()

async def get_submitted_result(match_id: int, team_tag: str):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute('SELECT prompt_message_id FROM results WHERE match_id = ? AND team_tag = ?', (match_id, team_tag)) as cursor:
            return await cursor.fetchone()

async def get_completed_results(team_tag: str = None, opponent_tag: str = None):
    async with aiosqlite.connect(DB_PATH) as db:
        query = '''
            SELECT m.match_id, m.team1_tag, m.team2_tag, 
                   r.score AS team1_score, r.opp_score AS team2_score, r.image_url 
            FROM matches m
            JOIN results r ON m.match_id = r.match_id AND r.team_tag = m.team1_tag
            WHERE m.status = 'completed'
        '''
        params = []
        if team_tag and opponent_tag:
            query += ' AND ((m.team1_tag = ? COLLATE NOCASE AND m.team2_tag = ? COLLATE NOCASE) OR (m.team1_tag = ? COLLATE NOCASE AND m.team2_tag = ? COLLATE NOCASE))'
            params.extend([team_tag, opponent_tag, opponent_tag, team_tag])
        elif team_tag:
            query += ' AND (m.team1_tag = ? COLLATE NOCASE OR m.team2_tag = ? COLLATE NOCASE)'
            params.extend([team_tag, team_tag])
            
        query += ' ORDER BY m.match_id DESC'
        async with db.execute(query, params) as cursor:
            return await cursor.fetchall()

# --- ADMIN / CONFIG ---
async def set_server_cap(server_id: int, cap: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('INSERT INTO server_caps (server_id, max_teams) VALUES (?, ?) ON CONFLICT(server_id) DO UPDATE SET max_teams = excluded.max_teams', (server_id, cap))
        await db.commit()

async def is_blacklisted(discord_id: int) -> bool:
    current_time = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute('SELECT expires_at FROM blacklist WHERE discord_id = ?', (discord_id,)) as cursor:
            row = await cursor.fetchone()
            
        if not row: return False
        expires_at = row[0]
        if expires_at is not None and current_time > expires_at:
            await db.execute('DELETE FROM blacklist WHERE discord_id = ?', (discord_id,))
            await db.commit()
            return False
        return True 

async def add_to_blacklist(discord_id: int, entity_type: str, expires_at: int = None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('INSERT INTO blacklist (discord_id, entity_type, expires_at) VALUES (?, ?, ?) ON CONFLICT(discord_id) DO UPDATE SET expires_at = excluded.expires_at', (discord_id, entity_type, expires_at))
        await db.commit()

async def is_contact_blacklisted(discord_id: int) -> bool:
    current_time = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute('SELECT expires_at FROM contact_blacklist WHERE discord_id = ?', (discord_id,)) as cursor:
            row = await cursor.fetchone()
            
        if not row: return False
        expires_at = row[0]
        if expires_at is not None and current_time > expires_at:
            await db.execute('DELETE FROM contact_blacklist WHERE discord_id = ?', (discord_id,))
            await db.commit()
            return False
        return True 

async def add_contact_blacklist(discord_id: int, expires_at: int = None):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('INSERT INTO contact_blacklist (discord_id, expires_at) VALUES (?, ?) ON CONFLICT(discord_id) DO UPDATE SET expires_at = excluded.expires_at', (discord_id, expires_at))
        await db.commit()

async def is_staff_server(server_id: int) -> bool:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute('SELECT 1 FROM staff_servers WHERE server_id = ?', (server_id,)) as cursor:
            return await cursor.fetchone() is not None

async def get_max_division() -> int:
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("SELECT value FROM config WHERE key = 'max_division'") as cursor:
            row = await cursor.fetchone()
            return int(row[0]) if row else 20

async def set_max_division(division: int):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("UPDATE config SET value = ? WHERE key = 'max_division'", (str(division),))
        await db.commit()

async def get_all_staff_servers():
    """Fetches a list of fully-configured staff server IDs for dynamic syncing."""
    async with aiosqlite.connect(DB_PATH) as db:
        # Only fetch servers that have successfully run /set_staff
        async with db.execute('SELECT server_id FROM staff_servers WHERE staff_role_id IS NOT NULL') as cursor:
            rows = await cursor.fetchall()
            return [row[0] for row in rows]

async def setup_owner_server(server_id: int, role_id: int):
    """Automatically registers the HQ server and staff role on boot."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute('''
            INSERT INTO staff_servers (server_id, staff_role_id) 
            VALUES (?, ?) 
            ON CONFLICT(server_id) DO UPDATE SET staff_role_id = excluded.staff_role_id
        ''', (server_id, role_id))
        await db.commit()