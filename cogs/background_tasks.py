import discord
from discord.ext import commands, tasks
from discord import app_commands
import aiosqlite
import time
from database import db_handler

async def handle_result_submission(bot, match_id: int, team_tag: str, score_val: int, opp_score_val: int, image_link: str, response_method):
    match_details = await db_handler.get_match(match_id)
    if not match_details: return await response_method(content="❌ Match not found.", ephemeral=True)

    t1_tag, t2_tag, t1_channel, t2_channel = match_details
    
    if team_tag.lower() == t1_tag.lower():
        opp_tag, opp_channel_id, my_channel_id = t2_tag, t2_channel, t1_channel
    else:
        opp_tag, opp_channel_id, my_channel_id = t1_tag, t1_channel, t2_channel

    opp_channel = bot.get_channel(opp_channel_id)

    existing_result = await db_handler.get_submitted_result(match_id, team_tag)
    if existing_result:
        old_message_id = existing_result[0]
        if old_message_id and opp_channel:
            try:
                old_msg = await opp_channel.fetch_message(old_message_id)
                await old_msg.delete()
            except (discord.NotFound, discord.Forbidden): pass

    prompt_message_id = None
    if opp_channel:
        view = OpponentConfirmResultView(bot, match_id, team_tag, my_channel_id, opp_tag, score_val, opp_score_val, image_link)
        sent_msg = await opp_channel.send(
            f"⚠️ **Result Verification for Match `#{match_id}`**\n"
            f"**{team_tag}** submitted a result:\n"
            f"**Their Score:** {score_val} | **Your Score:** {opp_score_val}\n"
            f"**Table:** {image_link}\n\nDo you approve this result?", view=view
        )
        prompt_message_id = sent_msg.id

    await db_handler.record_result(match_id, team_tag, score_val, opp_score_val, image_link, prompt_message_id)
    await response_method(content="✅ Your results have been submitted! The other team has been prompted to approve it.", ephemeral=True)


class OpponentConfirmResultView(discord.ui.View):
    def __init__(self, bot, match_id, author_tag, author_channel_id, opp_tag, score, opp_score, image_link):
        super().__init__(timeout=None)
        self.bot, self.match_id = bot, match_id
        self.author_tag, self.author_channel_id, self.opp_tag = author_tag, author_channel_id, opp_tag
        self.score, self.opp_score, self.image_link = score, opp_score, image_link

    @discord.ui.button(label="Approve Result", style=discord.ButtonStyle.green)
    async def approve(self, interaction: discord.Interaction, button: discord.ui.Button):
        await db_handler.record_result(self.match_id, self.opp_tag, self.opp_score, self.score, self.image_link)
        await db_handler.update_match_status(self.match_id, 'completed')
        
        for child in self.children: child.disabled = True
        await interaction.response.edit_message(content="✅ You approved the result! The match is now complete and recorded.", view=self)

        author_channel = self.bot.get_channel(self.author_channel_id)
        if author_channel: await author_channel.send(f"✅ **{self.opp_tag}** has **APPROVED** your submitted result for Match `#{self.match_id}`!")

    @discord.ui.button(label="Decline & Submit Own", style=discord.ButtonStyle.danger)
    async def decline(self, interaction: discord.Interaction, button: discord.ui.Button):
        modal = ResultSubmissionModal(self.bot, self.match_id, self.opp_tag)
        await interaction.response.send_modal(modal)

        retry_view = MatchConclusionView(self.bot, self.match_id, self.opp_tag)
        await interaction.edit_original_response(content="❌ You declined the result. Submit your correction using the button below if the form closed.", view=retry_view)
        await db_handler.delete_result(self.match_id, self.author_tag)

        author_channel = self.bot.get_channel(self.author_channel_id)
        if author_channel:
            author_retry_view = MatchConclusionView(self.bot, self.match_id, self.author_tag)
            await author_channel.send(f"❌ **{self.opp_tag}** **DECLINED** your submitted result for Match `#{self.match_id}`.\nThey are submitting their own version.", view=author_retry_view)


class ResultSubmissionModal(discord.ui.Modal, title='Match Conclusion'):
    my_score = discord.ui.TextInput(label='Your Team\'s Score', style=discord.TextStyle.short, placeholder='500', required=True)
    opp_score = discord.ui.TextInput(label='Opponent\'s Score', style=discord.TextStyle.short, placeholder='484', required=True)
    image_link = discord.ui.TextInput(label='Image Link (Table)', style=discord.TextStyle.short, placeholder='https://gb2.hlorenzi.com/table?data=', required=True)

    def __init__(self, bot, match_id: int, team_tag: str):
        super().__init__()
        self.bot, self.match_id, self.team_tag = bot, match_id, team_tag

    async def on_submit(self, interaction: discord.Interaction):
        try:
            score_val, opp_score_val = int(self.my_score.value), int(self.opp_score.value)
        except ValueError: return await interaction.response.send_message("❌ Scores must be whole numbers.", ephemeral=True)
        await handle_result_submission(self.bot, self.match_id, self.team_tag, score_val, opp_score_val, self.image_link.value, interaction.response.send_message)

class MatchConclusionView(discord.ui.View):
    def __init__(self, bot, match_id: int, team_tag: str):
        super().__init__(timeout=None) 
        self.bot, self.match_id, self.team_tag = bot, match_id, team_tag

    @discord.ui.button(label="Submit Match Results", style=discord.ButtonStyle.primary, custom_id="submit_results_btn")
    async def submit_results(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ResultSubmissionModal(self.bot, self.match_id, self.team_tag))

class BackgroundTasks(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.match_manager.start()

    def cog_unload(self):
        self.match_manager.cancel()

    @commands.hybrid_command(name="submit_result", description="Proactively submit a result for an active match.")
    async def submit_result(self, ctx, match_id: int, team_tag: str = None, score: int = None, opp_score: int = None, image_link: str = None):
        teams = await db_handler.get_teams_for_server(ctx.guild.id)
        if not teams: return await ctx.send("Your server has no registered teams.", ephemeral=True)
        
        my_team = teams[0][0] if len(teams) == 1 else team_tag
        if not my_team: return await ctx.send("You have multiple teams. Provide `team_tag`.", ephemeral=True)

        match = await db_handler.get_active_match_for_team(match_id, my_team)
        if not match: return await ctx.send(f"❌ Match `#{match_id}` is not currently active for `{my_team}`.", ephemeral=True)
            
        if score is None or opp_score is None or image_link is None:
            view = MatchConclusionView(self.bot, match_id, my_team)
            await ctx.send(f"Click the button below to open the submission form for **Match `#{match_id}`**.", view=view, ephemeral=True)
        else:
            await handle_result_submission(self.bot, match_id, my_team, score, opp_score, image_link, ctx.send)

    @tasks.loop(minutes=5)
    async def match_manager(self):
        current_time = int(time.time())
        async with aiosqlite.connect(db_handler.DB_PATH) as db:
            await db.execute('DELETE FROM scrim_searches WHERE unix_time < ?', (current_time - 900,))
            
            async with db.execute("SELECT match_id, team1_tag, team2_tag, team1_channel, team2_channel FROM matches WHERE status = 'pending' AND scheduled_time < ?", (current_time - 3600,)) as cursor:
                matches_to_prompt = await cursor.fetchall()

            for match_id, t1_tag, t2_tag, t1_channel_id, t2_channel_id in matches_to_prompt:
                channel1, channel2 = self.bot.get_channel(t1_channel_id), self.bot.get_channel(t2_channel_id)
                if channel1: await channel1.send(f"⚠️ **Match Conclusion (Match `#{match_id}`):** Please submit the final results.", view=MatchConclusionView(self.bot, match_id, t1_tag))
                if channel2: await channel2.send(f"⚠️ **Match Conclusion (Match `#{match_id}`):** Please submit the final results.", view=MatchConclusionView(self.bot, match_id, t2_tag))
                await db.execute("UPDATE matches SET status = 'prompted' WHERE match_id = ?", (match_id,))

            async with db.execute("SELECT match_id FROM matches WHERE status IN ('pending', 'prompted') AND scheduled_time < ?", (current_time - 7200,)) as cursor:
                for stale in await cursor.fetchall():
                    await db.execute("UPDATE matches SET status = 'voided' WHERE match_id = ?", (stale[0],))

            for tag, warning_channel_id in await db_handler.get_teams_to_warn():
                channel = self.bot.get_channel(warning_channel_id)
                if channel:
                    try: await channel.send(f"⚠️ **Inactivity Warning:** Team `{tag}` has not searched for or accepted a match in 23 days. In 7 days, your team name will become unprotected!")
                    except discord.Forbidden: pass
                await db_handler.mark_team_warned(tag)

            await db.commit()

    @match_manager.before_loop
    async def before_match_manager(self):
        await self.bot.wait_until_ready()

async def setup(bot):
    await bot.add_cog(BackgroundTasks(bot))