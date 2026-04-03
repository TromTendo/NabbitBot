import discord
from discord.ext import commands
from discord import app_commands
import aiosqlite
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from database import db_handler

def parse_time_to_unix(time_str: str, timezone_name: str) -> int:
    time_str = time_str.strip().lower()
    hour, minute = 0, 0
    try:
        if 'p' in time_str or 'a' in time_str:
            is_pm = 'p' in time_str
            time_str = time_str.replace('pm', '').replace('am', '').replace('p', '').replace('a', '').strip()
            if ':' in time_str:
                parts = time_str.split(':')
                hour, minute = int(parts[0]), int(parts[1])
            else:
                hour = int(time_str)
            if hour == 12: hour = 12 if is_pm else 0
            elif is_pm: hour += 12
        else:
            time_str = time_str.replace(':', '').strip()
            if len(time_str) <= 2: hour = int(time_str)
            elif len(time_str) == 3: hour, minute = int(time_str[0]), int(time_str[1:])
            elif len(time_str) == 4: hour, minute = int(time_str[:2]), int(time_str[2:])

        tz = ZoneInfo(timezone_name)
        now = datetime.now(tz)
        target_dt = datetime(now.year, now.month, now.day, hour, minute, tzinfo=tz)
        if target_dt < now: target_dt += timedelta(days=1)
        return int(target_dt.timestamp())
    except ValueError: return None

async def resolve_team(ctx, team_tag: str):
    """Helper to auto-select a team or force the user to provide a tag if they have multiple."""
    teams = await db_handler.get_teams_for_server(ctx.guild.id)
    if not teams: return None, "Your server must set a team profile using `/set_team` first."
    if len(teams) == 1: return teams[0], None
    if not team_tag: return None, "Your server has multiple teams. You must specify which one is searching using the `team_tag` parameter."
    my_team = next((t for t in teams if t[0].lower() == team_tag.lower()), None)
    if not my_team: return None, f"Could not find a team named `{team_tag}` in this server."
    return my_team, None

class OpponentAcceptView(discord.ui.View):
    def __init__(self, bot, search_id: int, team_b_author_id: int, team_b_channel_id: int, team_b_tag: str):
        super().__init__(timeout=900) 
        self.bot, self.search_id = bot, search_id
        self.team_b_author_id, self.team_b_channel_id, self.team_b_tag = team_b_author_id, team_b_channel_id, team_b_tag

    @discord.ui.button(label="Accept Match", style=discord.ButtonStyle.green)
    async def accept(self, interaction: discord.Interaction, button: discord.ui.Button):
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            async with db.execute('SELECT tag, channel_id, unix_time FROM scrim_searches WHERE search_id = ?', (self.search_id,)) as cursor:
                row = await cursor.fetchone()
                if not row: return await interaction.response.send_message("This search no longer exists.", ephemeral=True)
                team_a_tag, team_a_channel_id, scheduled_time = row

        await db_handler.create_match(self.search_id, team_a_tag, self.team_b_tag, team_a_channel_id, self.team_b_channel_id, scheduled_time)
        
        for child in self.children: child.disabled = True
        await interaction.response.edit_message(content=f"✅ You accepted the match against **{self.team_b_tag}**! Moved to private scorekeeping.", view=self)

        team_b_channel = self.bot.get_channel(self.team_b_channel_id)
        if team_b_channel: await team_b_channel.send(f"<@{self.team_b_author_id}>, ✅ Your request against **{team_a_tag}** at <t:{scheduled_time}:F> was **ACCEPTED**!")

    @discord.ui.button(label="Decline", style=discord.ButtonStyle.danger)
    async def decline(self, interaction: discord.Interaction, button: discord.ui.Button):
        for child in self.children: child.disabled = True
        await interaction.response.edit_message(content=f"❌ You declined the match against **{self.team_b_tag}**. Your search is still active.", view=self)
        team_b_channel = self.bot.get_channel(self.team_b_channel_id)
        if team_b_channel: await team_b_channel.send(f"<@{self.team_b_author_id}>, ❌ Your match request was **DECLINED**.")

class MatchPromptView(discord.ui.View):
    def __init__(self, bot, search_id: int, team_a_author_id: int, team_a_channel_id: int, new_search_args: dict):
        super().__init__(timeout=120)
        self.bot, self.search_id = bot, search_id
        self.team_a_author_id, self.team_a_channel_id = team_a_author_id, team_a_channel_id
        self.new_search_args = new_search_args 

    @discord.ui.button(label="Accept Existing", style=discord.ButtonStyle.green)
    async def accept_existing(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx = self.new_search_args['ctx']
        team_b_tag = self.new_search_args['team_tag']
        await interaction.response.send_message("Notifying the other team... Waiting for them to confirm.", ephemeral=True)
        channel = self.bot.get_channel(self.team_a_channel_id)
        if channel:
            view = OpponentAcceptView(self.bot, self.search_id, ctx.author.id, ctx.channel.id, team_b_tag)
            await channel.send(f"<@{self.team_a_author_id}>, **{team_b_tag}** wants to accept your scrimmage! Do you accept?", view=view)
        self.stop()

    @discord.ui.button(label="Post My Own Anyway", style=discord.ButtonStyle.blurple)
    async def force_search(self, interaction: discord.Interaction, button: discord.ui.Button):
        ctx, args = self.new_search_args['ctx'], self.new_search_args
        await db_handler.create_search(args['team_tag'], ctx.author.id, ctx.channel.id, args['unix_time'], args['min_div'], args['max_div'])
        await interaction.response.send_message(f"Your search has been posted for <t:{args['unix_time']}:F>.", ephemeral=True)
        self.stop()

class Matchmaking(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="search", description="Search for a scrimmage.")
    @app_commands.describe(time_str="Time (e.g., 8p, 20:30)", min_div="Highest skill div", max_div="Lowest skill div", team_tag="Required if you have >1 team")
    async def search_scrim(self, ctx, time_str: str, min_div: int = None, max_div: int = None, team_tag: str = None):
        my_team, err = await resolve_team(ctx, team_tag)
        if err: return await ctx.send(f"❌ {err}", ephemeral=True)
        tag, team_div, team_tz, cooldown = my_team

        if cooldown > int(time.time()): return await ctx.send(f"⛔ `{tag}` recently changed divisions. Locked until <t:{cooldown}:t>.", ephemeral=True)

        active_count = await db_handler.get_search_count_for_team(tag)
        if active_count >= 3: return await ctx.send(f"❌ Team `{tag}` already has 3 active searches. Please remove one first.", ephemeral=True)

        max_allowed_div = await db_handler.get_max_division()
        if min_div is not None and not (1 <= min_div <= max_allowed_div): return await ctx.send(f"❌ Minimum division must be between 1 and {max_allowed_div}.", ephemeral=True)
        if max_div is not None and not (1 <= max_div <= max_allowed_div): return await ctx.send(f"❌ Maximum division must be between 1 and {max_allowed_div}.", ephemeral=True)
        if min_div is not None and max_div is not None and min_div > max_div: min_div, max_div = max_div, min_div

        unix_time = parse_time_to_unix(time_str, team_tz)
        if not unix_time: return await ctx.send("❌ I didn't understand that time format. Try `8p`, `20:00`, or `1430`.", ephemeral=True)

        await db_handler.update_team_activity(tag)

        matches = await db_handler.get_matching_searches(unix_time, team_div, min_div, max_div)
        valid_matches = [m for m in matches if m[1].lower() != tag.lower()]

        if valid_matches:
            search_id, matched_tag, author_id, channel_id = valid_matches[0]
            search_args = {'ctx': ctx, 'team_tag': tag, 'unix_time': unix_time, 'min_div': min_div, 'max_div': max_div}
            view = MatchPromptView(self.bot, search_id, author_id, channel_id, search_args)
            await ctx.send(f"There is already a team looking for a match at <t:{unix_time}:F> in your range. Accept theirs or post your own?", view=view, ephemeral=True)
        else:
            await db_handler.create_search(tag, ctx.author.id, ctx.channel.id, unix_time, min_div, max_div)
            await ctx.send(f"✅ Scrimmage search posted for <t:{unix_time}:F>.\n*Team: {tag}*")

    @commands.hybrid_command(name="accept_search", description="Directly request to accept a specific active search.")
    async def accept_search(self, ctx, search_id: int, team_tag: str = None):
        my_team, err = await resolve_team(ctx, team_tag)
        if err: return await ctx.send(f"❌ {err}", ephemeral=True)
        tag, team_div, team_tz, cooldown = my_team

        if cooldown > int(time.time()): return await ctx.send(f"⛔ `{tag}` recently changed divisions. Locked until <t:{cooldown}:t>.", ephemeral=True)
        await db_handler.update_team_activity(tag)

        import aiosqlite
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            async with db.execute('SELECT tag, author_id, channel_id, min_div, max_div FROM scrim_searches WHERE search_id = ?', (search_id,)) as cursor:
                row = await cursor.fetchone()

        if not row: return await ctx.send("❌ No active search found with that ID.", ephemeral=True)
        team_a_tag, team_a_author_id, team_a_channel_id, min_div, max_div = row
        
        if team_a_tag.lower() == tag.lower(): return await ctx.send("❌ You cannot accept your own team's search!", ephemeral=True)

        warn = ""
        if min_div is not None and team_div < min_div: warn = f"\n\n⚠️ **WARNING:** Your team (Div {team_div}) is HIGHER skill than requested max (Div {min_div})."
        elif max_div is not None and team_div > max_div: warn = f"\n\n⚠️ **WARNING:** Your team (Div {team_div}) is LOWER skill than requested min (Div {max_div})."

        await ctx.send("⏳ Request sent! Waiting for them to confirm.", ephemeral=True)
        channel = self.bot.get_channel(team_a_channel_id)
        if channel:
            view = OpponentAcceptView(self.bot, search_id, ctx.author.id, ctx.channel.id, tag)
            await channel.send(f"<@{team_a_author_id}>, **{tag}** (Div {team_div}) wants to accept your scrimmage!{warn}\n\nDo you accept?", view=view)

    @commands.hybrid_command(name="active_searches", description="List all active scrimmage searches.")
    async def active_searches(self, ctx):
        import aiosqlite
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            async with db.execute('SELECT s.search_id, s.unix_time, s.tag, t.division, s.min_div, s.max_div, s.author_id FROM scrim_searches s JOIN teams t ON s.tag = t.tag ORDER BY s.unix_time ASC') as cursor:
                searches = await cursor.fetchall()

        if not searches: return await ctx.send("There are currently no active scrimmage searches.")

        embed = discord.Embed(title="Active Scrimmage Searches", color=discord.Color.blue())
        for idx, (search_id, match_time, tag, div, min_d, max_d, author_id) in enumerate(searches):
            pref_str = f"Div {min_d} - {max_d}" if min_d and max_d else (f"Div {min_d} or lower" if min_d else (f"Div {max_d} or higher" if max_d else "Any"))
            embed.add_field(name=f"[ID: {search_id}] {tag} (Div {div})", value=f"**Time:** <t:{match_time}:F>\n**Prefs:** {pref_str}\n**Contact:** <@{author_id}>", inline=False)
            if idx >= 20: break
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="remove_search", description="Remove a specific active scrimmage search.")
    async def remove_search(self, ctx, search_id: int):
        teams = await db_handler.get_teams_for_server(ctx.guild.id)
        my_tags = [t[0].lower() for t in teams]
        
        import aiosqlite
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            async with db.execute('SELECT tag FROM scrim_searches WHERE search_id = ?', (search_id,)) as cursor:
                row = await cursor.fetchone()
                if not row or row[0].lower() not in my_tags:
                    return await ctx.send("❌ No active search found with that ID belonging to one of your teams.", ephemeral=True)

        await db_handler.delete_search(search_id)
        await ctx.send(f"✅ Search `#{search_id}` has been removed from the board.")

async def setup(bot):
    await bot.add_cog(Matchmaking(bot))