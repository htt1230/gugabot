import argparse
import asyncio
from dataclasses import dataclass
import io
import os
from pathlib import Path
from urllib.parse import urlsplit

import discord
from discord import app_commands
from dotenv import load_dotenv
from playwright.async_api import (
    Error as BrowserError,
    Page,
    TimeoutError as BrowserTimeout,
    async_playwright,
)


PROJECT_DIR = Path(__file__).resolve().parent
PROFILE_DIR = PROJECT_DIR / ".muse-profile"
MUSE_HOME = "https://muse.ai/"
REPLY_TIMEOUT_SECONDS = 180


def required(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f".env の {name} を設定してください。")
    return value


def discord_id(name: str) -> int:
    value = required(name)
    if not value.isascii() or not value.isdecimal() or int(value) <= 0:
        raise ValueError(f".env の {name} に Discord の数値 ID を設定してください。")
    return int(value)


@dataclass(frozen=True)
class MuseSettings:
    url: str
    input_selector: str
    reply_selector: str
    done_selector: str
    send_selector: str
    body_selector: str

    @classmethod
    def from_env(cls) -> "MuseSettings":
        url = os.getenv("MUSE_URL", "").strip() or MUSE_HOME
        parsed = urlsplit(url)
        if parsed.scheme != "https" or not (
            parsed.hostname == "muse.ai" or (parsed.hostname or "").endswith(".muse.ai")
        ):
            raise ValueError("MUSE_URL に muse.ai の HTTPS チャット URL を設定してください。")
        return cls(
            url=url,
            input_selector=required("MUSE_INPUT_SELECTOR"),
            reply_selector=required("MUSE_REPLY_SELECTOR"),
            done_selector=required("MUSE_DONE_SELECTOR"),
            send_selector=os.getenv("MUSE_SEND_SELECTOR", "").strip(),
            body_selector=os.getenv("MUSE_BODY_SELECTOR", "").strip(),
        )


class MuseError(Exception):
    pass


class MuseChat:
    def __init__(self, page: Page, settings: MuseSettings):
        self.page = page
        self.settings = settings
        self.lock = asyncio.Lock()
        self.pending_reply: int | None = None

    async def open(self) -> None:
        await self.page.goto(self.settings.url, wait_until="domcontentloaded")
        try:
            await self.page.locator(self.settings.input_selector).wait_for(state="visible")
        except BrowserTimeout:
            raise MuseError(
                "Muse の入力欄が見つかりません。ログイン状態と入力欄の設定を確認してください。"
            ) from None

    async def ask(self, prompt: str) -> str:
        settings = self.settings
        replies = self.page.locator(settings.reply_selector)
        if self.pending_reply is not None:
            previous_done = replies.nth(self.pending_reply).locator(settings.done_selector)
            if not await previous_done.is_visible():
                raise MuseError("前回の送信結果を Muse の画面で確認してください。")
            self.pending_reply = None

        composer = self.page.locator(settings.input_selector)
        await composer.fill(prompt)
        self.pending_reply = await replies.count()
        if settings.send_selector:
            await self.page.locator(settings.send_selector).click()
        else:
            await composer.press("Enter")

        reply = replies.nth(self.pending_reply)
        try:
            async with asyncio.timeout(REPLY_TIMEOUT_SECONDS):
                await reply.locator(settings.done_selector).wait_for(state="visible", timeout=0)
                body = reply.locator(settings.body_selector) if settings.body_selector else reply
                answer = (await body.inner_text()).strip()
        except TimeoutError:
            raise MuseError("Muse の応答完了を確認できませんでした。Muse の画面を確認してください。") from None

        self.pending_reply = None
        if not answer:
            raise MuseError("Muse の応答本文を取得できませんでした。応答本文の設定を確認してください。")
        return answer


class MuseBot(discord.Client):
    def __init__(self, chat: MuseChat, guild_id: int, channel_id: int, user_id: int):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.chat = chat
        self.guild = discord.Object(id=guild_id)
        self.channel_id = channel_id
        self.user_id = user_id
        self.tree = app_commands.CommandTree(self)
        self.tree.command(name="muse", description="Muse に質問する", guild=self.guild)(self.muse)

    async def setup_hook(self) -> None:
        await self.tree.sync(guild=self.guild)

    async def on_ready(self) -> None:
        print("Discord に接続しました。設定したチャンネルの新規投稿に返信します。", flush=True)

    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.guild.id != self.guild.id or message.channel.id != self.channel_id:
            return
        if message.author.bot or message.webhook_id is not None or message.is_system():
            return

        async with self.chat.lock:
            content, files = await self.muse_reply(message.content)
            await message.reply(content, files=files, mention_author=False)

    async def muse_reply(self, prompt: str) -> tuple[str, list[discord.File]]:
        if not prompt.strip():
            return "Muse に送るテキストを入力してください。", []

        try:
            answer = await self.chat.ask(prompt)
        except MuseError as error:
            return str(error), []
        except BrowserError:
            return "Chromium で操作できませんでした。Muse の画面とセレクター設定を確認してください。", []

        if len(answer.encode("utf-16-le")) <= 4000:
            return answer, []
        attachment = discord.File(io.BytesIO(answer.encode("utf-8")), filename="muse.txt")
        return "Muse の応答を添付しました。", [attachment]

    @app_commands.describe(prompt="Muse に送るメッセージ")
    async def muse(self, interaction: discord.Interaction, prompt: app_commands.Range[str, 1, 4000]) -> None:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("このコマンドは設定されたユーザー専用です。", ephemeral=True)
            return
        if self.chat.lock.locked():
            await interaction.response.send_message("Muse が応答中です。完了後に送信してください。", ephemeral=True)
            return

        async with self.chat.lock:
            await interaction.response.defer(ephemeral=True, thinking=True)
            content, files = await self.muse_reply(prompt)
            await interaction.edit_original_response(
                content=content, attachments=files, allowed_mentions=self.allowed_mentions
            )


async def run(mode: str, prompt: str | None) -> None:
    settings = MuseSettings.from_env() if mode != "login" else None
    if mode == "run":
        token = required("DISCORD_TOKEN")
        guild_id = discord_id("DISCORD_GUILD_ID")
        channel_id = discord_id("DISCORD_CHANNEL_ID")
        user_id = discord_id("DISCORD_USER_ID")

    PROFILE_DIR.mkdir(mode=0o700, exist_ok=True)
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            PROFILE_DIR, headless=False, chromium_sandbox=True
        )
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            if mode == "login":
                await page.goto(MUSE_HOME, wait_until="domcontentloaded")
                print("Chromium で Muse にログインし、チャット画面まで進んでください。", flush=True)
                print("ログインが済んだら Chromium を終了してください。", flush=True)
                await context.wait_for_event("close", timeout=0)
                return

            chat = MuseChat(page, settings)
            await chat.open()
            if mode == "check":
                print(await chat.ask(prompt))
                return

            async with MuseBot(chat, guild_id, channel_id, user_id) as bot:
                await bot.start(token)
        finally:
            await context.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Chromium で Muse と Discord を連携します。")
    commands = parser.add_subparsers(dest="mode", required=True)
    commands.add_parser("login", help="Chromium を開いて Muse へログインする")
    commands.add_parser("run", help="Discord ボットを起動する")
    check = commands.add_parser("check", help="Discord を使わず Muse に質問する")
    check.add_argument("prompt")
    args = parser.parse_args()
    load_dotenv(PROJECT_DIR / ".env")
    try:
        asyncio.run(run(args.mode, getattr(args, "prompt", None)))
    except discord.PrivilegedIntentsRequired:
        parser.exit(1, "Discord Developer Portal の Bot タブで Message Content Intent を有効にしてください。\n")
    except (ValueError, MuseError, BrowserError, discord.DiscordException) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
