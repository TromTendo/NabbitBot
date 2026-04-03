import discord
from discord.ext import commands
from discord import app_commands
import time
from database import db_handler

class DivisionConfirmView(discord.ui.View):
    def __init__(self, ctx, current_tag, new_tag, new_division, timezone, warning_channel_id):
        super().__init__(timeout=60)
        self.ctx = ctx
        self.current_tag = current_tag
        self.new_tag = new_tag
        self.new_division = new_division
        self.timezone = timezone
        self.warning_channel_id = warning_channel_id

    @discord.ui.button(label="Confirm & Accept 1-Hour Cooldown", style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.ctx.author.id: 
            return await interaction.response.send_message("Only the author can confirm.", ephemeral=True)
        
        success, reason = await db_handler.update_team(self.ctx.guild.id, self.current_tag, self.new_tag, self.new_division, self.timezone, self.warning_channel_id)
        if not success: 
            return await interaction.response.edit_message(content=f"❌ Team update failed. New tag might be protected.", view=None)

        await db_handler.apply_division_cooldown(self.new_tag)
        for child in self.children: child.disabled = True
        await interaction.response.edit_message(content=f"✅ Division updated to **{self.new_division}**. Team `{self.new_tag}` is locked from matchmaking for 1 hour.", view=self)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id != self.ctx.author.id: return
        for child in self.children: child.disabled = True
        await interaction.response.edit_message(content="❌ Division change cancelled. Profile not updated.", view=self)

class TeamManagement(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="set_team", description="Register a NEW team for this server.")
    @app_commands.describe(tag="A short tag for your team", division="Your numeric division", timezone="Your team's local time zone")
    @app_commands.choices(timezone=[
        app_commands.Choice(name="Eastern Time (US)", value="America/New_York"),
        app_commands.Choice(name="Central Time (US)", value="America/Chicago"),
        app_commands.Choice(name="Mountain Time (US)", value="America/Denver"),
        app_commands.Choice(name="Pacific Time (US)", value="America/Los_Angeles"),
        app_commands.Choice(name="UK/Ireland (GMT/BST)", value="Europe/London"),
        app_commands.Choice(name="Central Europe (CET/CEST)", value="Europe/Paris"),
        app_commands.Choice(name="UTC", value="UTC")
    ])
    @commands.has_permissions(manage_guild=True)
    async def set_team(self, ctx, tag: str, division: int, timezone: app_commands.Choice[str]):
        max_allowed_div = await db_handler.get_max_division()
        if len(tag) > 10: return await ctx.send("❌ Your team tag must be 10 characters or fewer.", ephemeral=True)
        if division < 1 or division > max_allowed_div: return await ctx.send(f"❌ Division must be between 1 and {max_allowed_div}.", ephemeral=True)

        success, reason = await db_handler.create_team(ctx.guild.id, tag, division, timezone.value, ctx.channel.id)
        if not success:
            if "cap_reached" in reason: 
                return await ctx.send(f"❌ Your server has reached its maximum allowance of {reason.split('_')[-1]} teams. If you need additional team slots, please use the `/contact` command to message the bot owner. Requests for additional slots will only be approved for teams with multiple rosters on MKCentral. Please elaborate if your team does not have multiple MKCentral rosters but you believe your team qualifies for special circumstances. Incomplete requests may be dismissed without response.", ephemeral=True)
            return await ctx.send(f"❌ The tag **{tag}** is already registered. If this is your team, use `/reset_team` to edit it.", ephemeral=True)

        await ctx.send(f"✅ New team successfully registered! Tag: **{tag}** (Division {division}, Timezone: {timezone.name}).")


    @commands.hybrid_command(name="reset_team", description="Update an EXISTING team's name, division, or timezone.")
    @app_commands.describe(
        current_tag="The current tag of the team you want to update",
        new_tag="The new tag (can be the same as current)",
        new_division="The new numeric division",
        new_timezone="The new local time zone"
    )
    @app_commands.choices(new_timezone=[
        app_commands.Choice(name="Eastern Time (US)", value="America/New_York"),
        app_commands.Choice(name="Central Time (US)", value="America/Chicago"),
        app_commands.Choice(name="Mountain Time (US)", value="America/Denver"),
        app_commands.Choice(name="Pacific Time (US)", value="America/Los_Angeles"),
        app_commands.Choice(name="UK/Ireland (GMT/BST)", value="Europe/London"),
        app_commands.Choice(name="Central Europe (CET/CEST)", value="Europe/Paris"),
        app_commands.Choice(name="UTC", value="UTC")
    ])
    @commands.has_permissions(manage_guild=True)
    async def reset_team(self, ctx, current_tag: str, new_tag: str, new_division: int, new_timezone: app_commands.Choice[str]):
        max_allowed_div = await db_handler.get_max_division()
        if len(new_tag) > 10: return await ctx.send("❌ Your team tag must be 10 characters or fewer.", ephemeral=True)
        if new_division < 1 or new_division > max_allowed_div: return await ctx.send(f"❌ Division must be between 1 and {max_allowed_div}.", ephemeral=True)

        teams = await db_handler.get_teams_for_server(ctx.guild.id)
        existing_team = next((t for t in teams if t[0].lower() == current_tag.lower()), None)

        if not existing_team:
            return await ctx.send(f"❌ Your server does not own a team named `{current_tag}`.", ephemeral=True)

        if existing_team[1] != new_division:
            view = DivisionConfirmView(ctx, current_tag, new_tag, new_division, new_timezone.value, ctx.channel.id)
            return await ctx.send(
                f"⚠️ **WARNING:** You are attempting to change team `{current_tag}`'s division from **{existing_team[1]}** to **{new_division}**.\n"
                "Changing your division will lock this team from searching for **1 hour**.\n\nProceed?", view=view, ephemeral=True
            )

        success, reason = await db_handler.update_team(ctx.guild.id, current_tag, new_tag, new_division, new_timezone.value, ctx.channel.id)
        if not success:
            if reason == "not_yours": return await ctx.send(f"❌ Your server does not own `{current_tag}`.", ephemeral=True)
            return await ctx.send(f"❌ The new tag **{new_tag}** is currently protected by another active team.", ephemeral=True)

        await ctx.send(f"✅ Team successfully updated! Tag: **{new_tag}** (Division {new_division}, Timezone: {new_timezone.name}).")


    @commands.hybrid_command(name="delete_team", description="Delete one of your server's team profiles.")
    @commands.has_permissions(manage_guild=True)
    async def delete_team(self, ctx, tag: str):
        success = await db_handler.delete_team(tag, ctx.guild.id)
        if success: await ctx.send(f"✅ Team `{tag}` has been deleted from this server.")
        else: await ctx.send("❌ Could not find a team with that tag in this server.", ephemeral=True)

    @commands.hybrid_command(name="team_info", description="View your server's registered teams.")
    async def team_info(self, ctx):
        teams = await db_handler.get_teams_for_server(ctx.guild.id)
        if not teams: return await ctx.send("Your server has no teams set up yet. Use `/set_team`.", ephemeral=True)
        
        embed = discord.Embed(title=f"Teams in {ctx.guild.name}", color=discord.Color.blue())
        for tag, div, tz, cooldown in teams:
            cooldown_str = f"\n⚠️ **Locked Until:** <t:{cooldown}:T>" if cooldown > int(time.time()) else ""
            embed.add_field(name=tag, value=f"Division {div} | {tz}{cooldown_str}", inline=False)
        await ctx.send(embed=embed)

    @commands.hybrid_command(name="contact", description="Send a direct message to the bot owner.")
    @app_commands.describe(message="The message you want to send")
    async def contact(self, ctx, *, message: str):
        if await db_handler.is_contact_blacklisted(ctx.author.id):
            return await ctx.send("⛔ You are currently on cooldown or blacklisted from using the contact command.", ephemeral=True)

        teams = await db_handler.get_teams_for_server(ctx.guild.id) if ctx.guild else []
        team_str = ", ".join([t[0] for t in teams]) if teams else "None"

        app_info = await self.bot.application_info()
        owner = app_info.owner

        embed = discord.Embed(title="New Contact Message", color=discord.Color.brand_green())
        embed.add_field(name="User", value=f"{ctx.author.name} ({ctx.author.id})", inline=False)
        
        guild_info = f"{ctx.guild.name} ({ctx.guild.id})" if ctx.guild else "Direct Message"
        embed.add_field(name="Server", value=guild_info, inline=False)
        embed.add_field(name="Registered Teams", value=team_str, inline=False)
        embed.add_field(name="Message", value=message, inline=False)

        try:
            await owner.send(embed=embed)
        except discord.Forbidden:
            return await ctx.send("❌ I could not send a message to the bot owner.", ephemeral=True)

        expires_at = int(time.time()) + 86400
        await db_handler.add_contact_blacklist(ctx.author.id, expires_at)

        await ctx.send("✅ Your message has been sent to the bot owner. You have been placed on a 24-hour cooldown for this command.", ephemeral=True)

async def setup(bot):
    await bot.add_cog(TeamManagement(bot))