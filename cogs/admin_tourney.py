import discord
from discord.ext import commands
from discord import app_commands
import aiosqlite
import io
import re
import time
import dateparser
from database import db_handler

class ForceResultConfirmView(discord.ui.View):
    def __init__(self, bot, match_id, t1_tag, t1_score, t2_tag, t2_score, table_url, ctx):
        super().__init__(timeout=60)
        self.bot, self.match_id, self.ctx = bot, match_id, ctx
        self.t1_tag, self.t1_score = t1_tag, t1_score
        self.t2_tag, self.t2_score, self.table_url = t2_tag, t2_score, table_url

    @discord.ui.button(label="Confirm Accuracy", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.ctx.author.id: return
        await db_handler.force_match_result(self.match_id, self.t1_tag, self.t1_score, self.t2_tag, self.t2_score, self.table_url)
        for child in self.children: child.disabled = True
        await interaction.response.edit_message(content=f"✅ Match `#{self.match_id}` has been forcibly completed by admin.", view=self)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.ctx.author.id: return
        for child in self.children: child.disabled = True
        await interaction.response.edit_message(content="❌ Admin override cancelled.", view=self)

class AdminTourney(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def check_staff(self, ctx):
        if await self.bot.is_owner(ctx.author): return True
        if not ctx.guild: return False
            
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            async with db.execute('SELECT staff_role_id FROM staff_servers WHERE server_id = ?', (ctx.guild.id,)) as cursor:
                row = await cursor.fetchone()
                if row and row[0]: return any(role.id == row[0] for role in ctx.author.roles)
        return False

    @commands.hybrid_command(name="force_result", description="[STAFF] Manually override and complete a match.")
    async def force_result(self, ctx, match_id: int, team1_tag: str, team1_score: int, team2_tag: str, team2_score: int, table_url: str):
        if not await self.check_staff(ctx): return await ctx.send("⛔ Permission denied.", ephemeral=True)
        match = await db_handler.get_match(match_id)
        if not match: return await ctx.send("❌ Match ID not found.", ephemeral=True)

        view = ForceResultConfirmView(self.bot, match_id, team1_tag, team1_score, team2_tag, team2_score, table_url, ctx)
        await ctx.send(f"⚠️ **MANUAL OVERRIDE (Match #{match_id})**\nPlease confirm you have not swapped the scores:\n**{team1_tag}** scored {team1_score}\n**{team2_tag}** scored {team2_score}", view=view, ephemeral=True)

    @commands.hybrid_command(name="blacklist_add", description="[STAFF] Block a user or server from using the bot.")
    @app_commands.choices(entity_type=[app_commands.Choice(name="User", value="user"), app_commands.Choice(name="Server", value="server")])
    async def blacklist_add(self, ctx, discord_id: str, entity_type: app_commands.Choice[str], duration: str = None):
        if not await self.check_staff(ctx): return await ctx.send("⛔ Permission denied.", ephemeral=True)
        try: target_id = int(discord_id)
        except ValueError: return await ctx.send("❌ Discord ID must be a valid integer.", ephemeral=True)

        expires_at = None
        dur_str = "indefinitely"
        if duration:
            parsed_dur = re.sub(r'\b(\d+)y\b', r'\1 years', duration)
            parsed_dur = re.sub(r'\b(\d+)m\b', r'\1 months', parsed_dur)
            parsed_dur = re.sub(r'\b(\d+)w\b', r'\1 weeks', parsed_dur)
            parsed_dur = re.sub(r'\b(\d+)d\b', r'\1 days', parsed_dur)
            parsed_dur = re.sub(r'\b(\d+)h\b', r'\1 hours', parsed_dur)
            
            parse_string = parsed_dur if parsed_dur.startswith("in ") else f"in {parsed_dur}"
            parsed_date = dateparser.parse(parse_string, settings={'TIMEZONE': 'UTC'})
            
            if not parsed_date or parsed_date.timestamp() < time.time(): return await ctx.send(f"❌ Could not understand '{duration}'. Try '1 week' or '7m 23d'.", ephemeral=True)
            expires_at, dur_str = int(parsed_date.timestamp()), f"until <t:{int(parsed_date.timestamp())}:F>"

        await db_handler.add_to_blacklist(target_id, entity_type.value, expires_at)
        await ctx.send(f"🚫 Added {entity_type.name} `{target_id}` to the blacklist **{dur_str}**.", ephemeral=True)

    @commands.hybrid_command(name="blacklist_remove", description="[STAFF] Remove a user or server from the blacklist.")
    async def blacklist_remove(self, ctx, discord_id: str):
        if not await self.check_staff(ctx): return await ctx.send("⛔ Permission denied.", ephemeral=True)
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            await db.execute('DELETE FROM blacklist WHERE discord_id = ?', (int(discord_id),))
            await db.commit()
        await ctx.send(f"✅ Removed `{discord_id}` from the blacklist.", ephemeral=True)

    @commands.hybrid_command(name="set_team_cap", description="[STAFF] Override the maximum number of teams a server can register.")
    async def set_team_cap(self, ctx, server_id: str, cap: int):
        if not await self.check_staff(ctx): return await ctx.send("⛔ Permission denied.", ephemeral=True)
        await db_handler.set_server_cap(int(server_id), cap)
        await ctx.send(f"✅ Server `{server_id}` can now register up to {cap} teams.")

    @commands.hybrid_command(name="set_lowest_division", description="[STAFF] Set the lowest skill division allowed.")
    async def set_lowest_division(self, ctx, division: int):
        if not await self.check_staff(ctx): return await ctx.send("⛔ Permission denied.", ephemeral=True)
        if division < 1: return await ctx.send("❌ The lowest division must be at least 1.", ephemeral=True)
        await db_handler.set_max_division(division)
        await ctx.send(f"✅ The lowest possible division is now capped at **Division {division}**.", ephemeral=True)

    @commands.hybrid_command(name="contact_blacklist_add", description="[STAFF] Block a user from using /contact.")
    @app_commands.describe(duration="Optional: '1 day', '1 week'. Leave blank for indefinite.")
    async def contact_blacklist_add(self, ctx, discord_id: str, duration: str = None):
        if not await self.check_staff(ctx): return await ctx.send("⛔ Permission denied.", ephemeral=True)
        try: target_id = int(discord_id)
        except ValueError: return await ctx.send("❌ Discord ID must be a valid integer.", ephemeral=True)

        expires_at = None
        dur_str = "indefinitely"
        if duration:
            parsed_dur = re.sub(r'\b(\d+)y\b', r'\1 years', duration)
            parsed_dur = re.sub(r'\b(\d+)m\b', r'\1 months', parsed_dur)
            parsed_dur = re.sub(r'\b(\d+)w\b', r'\1 weeks', parsed_dur)
            parsed_dur = re.sub(r'\b(\d+)d\b', r'\1 days', parsed_dur)
            parsed_dur = re.sub(r'\b(\d+)h\b', r'\1 hours', parsed_dur)
            
            parse_string = parsed_dur if parsed_dur.startswith("in ") else f"in {parsed_dur}"
            parsed_date = dateparser.parse(parse_string, settings={'TIMEZONE': 'UTC'})
            
            if not parsed_date or parsed_date.timestamp() < time.time(): return await ctx.send(f"❌ Could not understand '{duration}'.", ephemeral=True)
            expires_at, dur_str = int(parsed_date.timestamp()), f"until <t:{int(parsed_date.timestamp())}:F>"

        await db_handler.add_contact_blacklist(target_id, expires_at)
        await ctx.send(f"🚫 Added `{target_id}` to the contact blacklist **{dur_str}**.", ephemeral=True)

    @commands.hybrid_command(name="contact_blacklist_remove", description="[STAFF] Remove a user from the contact blacklist.")
    async def contact_blacklist_remove(self, ctx, discord_id: str):
        if not await self.check_staff(ctx): return await ctx.send("⛔ Permission denied.", ephemeral=True)
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            await db.execute('DELETE FROM contact_blacklist WHERE discord_id = ?', (int(discord_id),))
            await db.commit()
        await ctx.send(f"✅ Removed `{discord_id}` from the contact blacklist.", ephemeral=True)

    @commands.hybrid_command(name="set_staff", description="[STAFF] Set the staff role and inject commands for a Staff Server.")
    async def set_staff(self, ctx, role: discord.Role, server_id: str = None):
        if not await self.check_staff(ctx): return await ctx.send("⛔ Permission denied.", ephemeral=True)
        target_id = int(server_id) if server_id else ctx.guild.id
        
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            async with db.execute('SELECT 1 FROM staff_servers WHERE server_id = ?', (target_id,)) as cursor:
                if not await cursor.fetchone(): 
                    return await ctx.send("❌ That server is not registered. Owner must run `/staff_server` first.", ephemeral=True)
            await db.execute('UPDATE staff_servers SET staff_role_id = ? WHERE server_id = ?', (role.id, target_id))
            await db.commit()

        # Dynamically push the staff commands to this server now that it's safe!
        guild = discord.Object(id=target_id)
        staff_cmds = [
            "force_result", "blacklist_add", "set_team_cap", "blacklist_remove",
            "set_staff", "set_lowest_division", "contact_blacklist_add", "contact_blacklist_remove"
        ]
        
        for cmd_name in staff_cmds:
            cmd = self.bot.get_command(cmd_name)
            if cmd and hasattr(cmd, 'app_command'):
                self.bot.tree.add_command(cmd.app_command, guild=guild, override=True)
        await self.bot.tree.sync(guild=guild)

        # Format the list of commands dynamically
        formatted_cmds = ", ".join([f"`/{cmd}`" for cmd in staff_cmds])
        
        helper_image = discord.File("assets/setstaffhelper.png", filename="setstaffhelper.png")
        await ctx.send(
            f"✅ The staff role for staff server `{target_id}` has been set to **{role.name}**.\n"
            f"📥 Staff commands have been successfully synced to this server!\n\n"
            "**Final Step:**\n"
            f"Go back to **Server Settings** -> **Integrations** -> **NabbitBot** and add an override to turn the following commands **ON** specifically for the **{role.name}** role:\n"
            f"{formatted_cmds}\nAdditionally, you have been given extended permissions to view all team results using `/view_results` with optional team filters.", 
            file=helper_image,
            ephemeral=True
        )

    @commands.hybrid_command(name="view_results", description="View recorded match results.")
    async def view_results(self, ctx, team_tag: str = None):
        is_staff_server = await db_handler.is_staff_server(ctx.guild.id)
        opponent_team = None
        target_team = team_tag
        
        if is_staff_server:
            if not await self.check_staff(ctx): return await ctx.send("⛔ You do not have the designated Staff role.", ephemeral=True)
            title_str = f"Staff Results: Team {target_team.upper()}" if target_team else "All Recorded Results"
        else:
            teams = await db_handler.get_teams_for_server(ctx.guild.id)
            if not teams: return await ctx.send("❌ Your server has no teams.", ephemeral=True)
            my_tags = [t[0].lower() for t in teams]
            
            if team_tag and team_tag.lower() not in my_tags:
                opponent_team = team_tag
                target_team = my_tags[0] if len(my_tags) == 1 else None 
                title_str = f"Head-to-Head vs {opponent_team.upper()}"
            else:
                target_team = team_tag if team_tag else (my_tags[0] if len(my_tags) == 1 else None)
                if not target_team: return await ctx.send("You have multiple teams. Please specify a `team_tag` to filter results.", ephemeral=True)
                title_str = f"Match Results: Team {target_team}"

        results = await db_handler.get_completed_results(target_team, opponent_team)
        if not results: return await ctx.send("No recorded results found matching that criteria.")

        embed = discord.Embed(title=title_str, color=discord.Color.gold())
        for idx, (match_id, t1_tag, t2_tag, t1_score, t2_score, image_url) in enumerate(results):
            w_t, w_s, l_t, l_s = (t1_tag, t1_score, t2_tag, t2_score) if t1_score >= t2_score else (t2_tag, t2_score, t1_tag, t1_score)
            embed.add_field(name=f"Match #{match_id}", value=f"**{w_t}** {w_s} - {l_s} **{l_t}** [Table]({image_url})", inline=False)
            if idx >= 24: break
        await ctx.send(embed=embed)

    # ==========================================
    # OWNER EXCLUSIVE COMMANDS
    # ==========================================

    @commands.hybrid_command(name="staff_server", description="[OWNER] Designate a server as a Staff Server.")
    @app_commands.default_permissions(administrator=True) # Hides from standard users in UI
    @commands.is_owner()
    async def staff_server(self, ctx, server_id: str = None):
        target_id = int(server_id) if server_id else ctx.guild.id
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            await db.execute('INSERT INTO staff_servers (server_id) VALUES (?) ON CONFLICT(server_id) DO NOTHING', (target_id,))
            await db.commit()
            
        helper_image = discord.File("assets/staffserverhelper.png", filename="staffserverhelper.png")
        await ctx.send(
            f"🛡️ Server `{target_id}` is now registered as a Staff Server.\n\n"
            "**Next Step (Do this before running /set_staff):**\n"
            "1. Go to **Server Settings** -> **Integrations** -> **NabbitBot**.\n"
            "2. Turn the bot's slash commands **OFF** for the `@everyone` role.\n"
            "3. Once that is done, run `/set_staff @Role` to securely inject the staff commands into this server.", 
            file=helper_image, 
            ephemeral=True
        )

    @commands.hybrid_command(name="export_db", description="[OWNER] Get a human-readable text file of the entire database.")
    @app_commands.default_permissions(administrator=True) # Hides from standard users in UI
    @commands.is_owner()
    async def export_db(self, ctx):
        await ctx.defer(ephemeral=True) 
        output_lines = ["=== NABBITBOT DATABASE SNAPSHOT ===\n\n"]
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            async with db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'") as cursor:
                tables = [row[0] for row in await cursor.fetchall()]
            for table in tables:
                output_lines.append(f"--- TABLE: {table.upper()} ---\n")
                async with db.execute(f"PRAGMA table_info({table})") as cursor:
                    columns = [row[1] for row in await cursor.fetchall()]
                async with db.execute(f"SELECT * FROM {table}") as cursor:
                    rows = await cursor.fetchall()
                if not rows:
                    output_lines.append("(Table is empty)\n\n")
                    continue
                col_widths = [len(col) for col in columns]
                for row in rows:
                    for i, val in enumerate(row):
                        col_widths[i] = max(col_widths[i], len(str(val) if val is not None else "NULL"))
                header = " | ".join(str(col).ljust(width) for col, width in zip(columns, col_widths))
                output_lines.append(header + "\n" + "-" * len(header) + "\n")
                for row in rows:
                    output_lines.append(" | ".join((str(val) if val is not None else "NULL").ljust(width) for val, width in zip(row, col_widths)) + "\n")
                output_lines.append("\n\n")

        file_bytes = io.BytesIO("".join(output_lines).encode('utf-8'))
        discord_file = discord.File(fp=file_bytes, filename="database_snapshot.txt")
        await ctx.send("📥 Here is your human-readable database snapshot:", file=discord_file, ephemeral=True)


async def setup(bot):
    await bot.add_cog(AdminTourney(bot))