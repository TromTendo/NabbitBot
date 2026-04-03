import discord
from discord.ext import commands
import os
from dotenv import load_dotenv
import logging

from database import db_handler

load_dotenv()
TOKEN = os.getenv('BOT_TOKEN')
OWNER_SERVER_ID = os.getenv('OWNER_SERVER_ID')
OWNER_STAFF_ROLE = os.getenv('OWNER_STAFF_ROLE')

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')

class NabbitBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(command_prefix="/", intents=intents)

    async def setup_hook(self):
        logging.info("Initializing database...")
        await db_handler.init_db()

        # ==========================================
        # AUTO-SETUP HQ SERVER
        # ==========================================
        if OWNER_SERVER_ID and OWNER_STAFF_ROLE:
            try:
                await db_handler.setup_owner_server(int(OWNER_SERVER_ID), int(OWNER_STAFF_ROLE))
                logging.info(f"Auto-configured HQ Server {OWNER_SERVER_ID} with Staff Role {OWNER_STAFF_ROLE}.")
            except ValueError:
                logging.error("OWNER_SERVER_ID and OWNER_STAFF_ROLE in .env must be valid integers.")
        
        logging.info("Loading Cogs...")
        for filename in os.listdir('./cogs'):
            if filename.endswith('.py'):
                try:
                    await self.load_extension(f'cogs.{filename[:-3]}')
                    logging.info(f"Loaded Cog: {filename}")
                except Exception as e:
                    logging.error(f"Failed to load Cog {filename}: {e}")
        
        # ==========================================
        # 1. ROUTE OWNER COMMANDS TO HQ SERVER
        # ==========================================
        owner_cmds = ["staff_server", "export_db"]
        
        for cmd_name in owner_cmds:
            self.tree.remove_command(cmd_name)
            
        if OWNER_SERVER_ID:
            try:
                owner_guild = discord.Object(id=int(OWNER_SERVER_ID))
                for cmd_name in owner_cmds:
                    cmd = self.get_command(cmd_name)
                    if cmd and hasattr(cmd, 'app_command'):
                        self.tree.add_command(cmd.app_command, guild=owner_guild, override=True)
                await self.tree.sync(guild=owner_guild)
                logging.info(f"Routed Owner commands exclusively to HQ Server: {OWNER_SERVER_ID}")
            except Exception as e:
                logging.error(f"Failed to sync Owner commands to HQ Server: {e}")

        # ==========================================
        # 2. ROUTE STAFF COMMANDS TO STAFF SERVERS
        # ==========================================
        staff_servers = await db_handler.get_all_staff_servers()
        staff_cmds = [
            "force_result", "blacklist_add", "set_team_cap", "blacklist_remove",
            "set_staff", "set_lowest_division", "contact_blacklist_add", "contact_blacklist_remove"
        ]
        
        for cmd_name in staff_cmds:
            self.tree.remove_command(cmd_name)
            
        for server_id in staff_servers:
            guild = discord.Object(id=server_id)
            for cmd_name in staff_cmds:
                cmd = self.get_command(cmd_name)
                if cmd and hasattr(cmd, 'app_command'):
                    self.tree.add_command(cmd.app_command, guild=guild, override=True)
            try:
                await self.tree.sync(guild=guild)
            except Exception as e:
                logging.error(f"Failed to sync to staff guild {server_id}: {e}")
                
        # ==========================================
        # 3. SYNC REMAINING GLOBAL COMMANDS
        # ==========================================
        logging.info("Syncing Global Commands...")
        await self.tree.sync()
        logging.info("NabbitBot is ready and slash commands synced.")

bot = NabbitBot()

@bot.check
async def global_blacklist_and_tourney_check(ctx):
    """Ensures no DMs, user/server isn't blacklisted, and routes staff server logic."""
    if ctx.guild is None: return False
        
    if await db_handler.is_blacklisted(ctx.author.id):
        await ctx.send("⛔ You have been blacklisted from using this bot.", ephemeral=True)
        return False
        
    if ctx.guild and await db_handler.is_blacklisted(ctx.guild.id): return False

    if await bot.is_owner(ctx.author): return True

    if ctx.guild and await db_handler.is_staff_server(ctx.guild.id):
        allowed_staff_commands = [
            "force_result", "blacklist_add", "set_team_cap", "blacklist_remove",
            "set_staff", "set_lowest_division", "contact_blacklist_add", 
            "contact_blacklist_remove", "view_results"
        ]
        if ctx.command and ctx.command.name not in allowed_staff_commands:
            await ctx.send("❌ Normal bot commands (like searching) are prohibited in staff servers.", ephemeral=True)
            return False
            
    return True

@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, (commands.CheckFailure, commands.CommandNotFound)): pass
    else: logging.error(f"Ignoring exception in command {ctx.command}: {error}")

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: discord.app_commands.AppCommandError):
    if isinstance(error, discord.app_commands.CheckFailure): pass
    else: logging.error(f"Exception in slash command: {error}")

if __name__ == '__main__':
    if not TOKEN: logging.error("BOT_TOKEN not found!")
    else: bot.run(TOKEN)