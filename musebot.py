import argparse
import asyncio
from contextlib import suppress
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

import discord
from discord import app_commands
from dotenv import load_dotenv
from playwright.async_api import (
    Error as BrowserError,
    Locator,
    Page,
    TimeoutError as BrowserTimeout,
    async_playwright,
)


PROJECT_DIR = Path(__file__).resolve().parent
PROFILE_DIR = PROJECT_DIR / ".muse-profile"
MUSE_HOME = "https://muse.ai/"
MUSE_INPUT = "[data-hatch-composer-input-row] textarea"
MUSE_READY = '[data-hatch-shell-hydration-state="hydrated"] [data-hatch-shell-content-state="ready"]'
MUSE_MESSAGE = "[data-message-item][data-message-id]"
MUSE_USER_MESSAGE = f'{MUSE_MESSAGE}[data-message-role="user"]'
MUSE_BODY = "[data-hatch-assistant-message-body]"
MUSE_REPLY = f'{MUSE_MESSAGE}[data-message-role="assistant"]:has({MUSE_BODY})'
MUSE_STREAMING = '[data-hatch-markdown-streaming="true"]'
MUSE_DONE = '[data-hatch-markdown-streaming="false"], [data-hatch-plain-text="true"]'
INPUT_TIMEOUT_MS = 12_000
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
        reply = os.getenv("MUSE_REPLY_SELECTOR", "").strip() or MUSE_REPLY
        done = os.getenv("MUSE_DONE_SELECTOR", "").strip()
        body = os.getenv("MUSE_BODY_SELECTOR", "").strip()
        if reply == MUSE_REPLY:
            done = done or MUSE_DONE
            body = body or MUSE_BODY
        elif not done:
            done = required("MUSE_DONE_SELECTOR")
        return cls(
            url=url,
            input_selector=os.getenv("MUSE_INPUT_SELECTOR", "").strip() or MUSE_INPUT,
            reply_selector=reply,
            done_selector=done,
            send_selector=os.getenv("MUSE_SEND_SELECTOR", "").strip(),
            body_selector=body,
        )


class MuseError(Exception):
    pass


class MuseChat:
    def __init__(self, page: Page, settings: MuseSettings):
        self.page = page
        self.settings = settings
        self.lock = asyncio.Lock()
        self.pending_done: Locator | None = None

    async def open(self, *, wait_for_login: bool = False) -> None:
        await self.page.goto(self.settings.url, wait_until="domcontentloaded")
        composer = self.page.locator(self.settings.input_selector)
        if wait_for_login:
            try:
                await composer.wait_for(state="visible", timeout=3_000)
            except BrowserTimeout:
                print(
                    "Chromium を開いたまま、Muse にログインして同じタブでチャット画面を開いてください。"
                    "入力欄が表示されると Discord ボットが起動します。",
                    flush=True,
                )
                await composer.wait_for(state="visible", timeout=0)
            return

        try:
            await composer.wait_for(state="visible")
        except BrowserTimeout:
            raise MuseError(
                "Muse の入力欄が見つかりません。python musebot.py login でログインし、"
                "チャット画面が開くことを確認してください。"
            ) from None

    def following_message(self, message_id: str) -> Locator:
        message = self.page.locator(f"[data-message-id={json.dumps(message_id)}]")
        return message.locator("xpath=following::*")

    def completion_marker(self, reply: Locator) -> Locator:
        if self.settings.done_selector == MUSE_DONE:
            reply = reply.filter(has_not=self.page.locator(MUSE_STREAMING))
        return reply.locator(self.settings.done_selector).first

    async def ask(self, prompt: str) -> str:
        if self.pending_done is not None:
            if not await self.pending_done.is_visible():
                raise MuseError("前回の送信結果を Muse の画面で確認してください。")
            self.pending_done = None

        settings = self.settings
        print("Muse のチャット入力を準備しています。", flush=True)
        composer = self.page.locator(settings.input_selector)
        if settings.input_selector == MUSE_INPUT:
            composer = self.page.locator(f"{MUSE_READY} {MUSE_INPUT}")
        try:
            await composer.fill(prompt, timeout=INPUT_TIMEOUT_MS)
        except BrowserTimeout:
            raise MuseError("Muse の入力欄を操作できませんでした。開いているタブでチャットが使えるか確認してください。") from None

        replies = self.page.locator(settings.reply_selector)
        submitted = None
        if settings.reply_selector == MUSE_REPLY:
            messages = self.page.locator(MUSE_MESSAGE)
            submitted = self.page.locator(MUSE_USER_MESSAGE)
            if await messages.count():
                previous_id = await messages.last.get_attribute("data-message-id", timeout=INPUT_TIMEOUT_MS)
                if previous_id:
                    following = self.following_message(previous_id)
                    replies = replies.and_(following)
                    submitted = submitted.and_(following)
            reply = replies.first
            submitted = submitted.first
        else:
            reply = replies.nth(await replies.count())

        self.pending_done = self.completion_marker(reply)
        print("Muse の送信操作を実行しています。", flush=True)
        try:
            if settings.send_selector:
                await self.page.locator(settings.send_selector).click(timeout=INPUT_TIMEOUT_MS)
            else:
                await composer.press("Enter", timeout=INPUT_TIMEOUT_MS)
        except BrowserTimeout:
            self.pending_done = None
            raise MuseError("Muse の送信操作がタイムアウトしました。チャット画面を確認してください。") from None

        if submitted is not None:
            try:
                await submitted.wait_for(state="attached", timeout=INPUT_TIMEOUT_MS)
            except BrowserTimeout:
                if settings.input_selector == MUSE_INPUT:
                    with suppress(BrowserTimeout):
                        if await composer.input_value(timeout=1_000) == prompt:
                            self.pending_done = None
                raise MuseError("Muse のチャットに投稿が表示されませんでした。ブラウザーで送信結果を確認してください。") from None
            reply = replies.and_(submitted.locator("xpath=following::*")).first
            self.pending_done = self.completion_marker(reply)
            print("Muse のチャットに投稿が表示されました。", flush=True)

        failure = "Muse の応答が画面に表示されませんでした。"
        print("Muse の応答を待っています。", flush=True)
        try:
            async with asyncio.timeout(REPLY_TIMEOUT_SECONDS):
                await reply.wait_for(state="attached", timeout=0)
                failure = "Muse の応答が表示されましたが、生成完了を確認できませんでした。"
                print("Muse の応答を検出しました。生成完了を待っています。", flush=True)
                await self.pending_done.wait_for(state="visible", timeout=0)
                body = reply.locator(settings.body_selector) if settings.body_selector else reply
                failure = "Muse の応答本文を取得できませんでした。"
                answer = (await body.inner_text(timeout=0)).strip()
        except TimeoutError:
            raise MuseError(failure) from None

        self.pending_done = None
        if not answer:
            raise MuseError("Muse の応答本文を取得できませんでした。応答本文の設定を確認してください。")
        print("Muse の応答を取得しました。", flush=True)
        return answer


class MuseBot(discord.Client):
    def __init__(self, chat: MuseChat, guild_id: int, channel_id: int):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.message_content = True
        super().__init__(intents=intents, allowed_mentions=discord.AllowedMentions.none())
        self.chat = chat
        self.guild = discord.Object(id=guild_id)
        self.channel_id = channel_id
        self.tree = app_commands.CommandTree(self)
        self.tree.command(name="muse", description="Muse に質問する", guild=self.guild)(self.muse)

    async def setup_hook(self) -> None:
        try:
            await self.tree.sync(guild=self.guild)
        except discord.Forbidden as error:
            if error.code != 50001:
                raise
            print(
                f"Discord がサーバー {self.guild.id} への /muse の登録を拒否しました（50001）。"
                "DISCORD_GUILD_ID と、ボットをサーバーに追加したアプリのインストール設定を確認してください。"
                "通常投稿を受け取るための接続は続けます。",
                flush=True,
            )

    async def on_ready(self) -> None:
        guild = self.get_guild(self.guild.id)
        if guild is None:
            print(
                f"Discord には接続できましたが、ボットはサーバー {self.guild.id} を参照できません。"
                "DISCORD_GUILD_ID を確認し、DISCORD_TOKEN を発行したアプリをそのサーバーに追加してください。",
                flush=True,
            )
            return

        channel = guild.get_channel_or_thread(self.channel_id)
        if channel is None:
            print(
                f"サーバー {guild.id} でチャンネル {self.channel_id} が見つかりません。"
                "DISCORD_CHANNEL_ID とボットの『チャンネルを見る』権限を確認してください。",
                flush=True,
            )
            return

        permissions = channel.permissions_for(guild.me)
        can_send = permissions.send_messages_in_threads if isinstance(channel, discord.Thread) else permissions.send_messages
        if not (permissions.view_channel and permissions.read_message_history and can_send):
            print(
                f"ボットのチャンネル {channel.id} への返信に必要な権限がありません。"
                "『チャンネルを見る』『メッセージを送信』『メッセージ履歴を読む』を確認してください。",
                flush=True,
            )
            return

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
            print(str(error), flush=True)
            return str(error), []
        except BrowserError:
            return "Chromium で操作できませんでした。Muse の画面とセレクター設定を確認してください。", []

        if len(answer.encode("utf-16-le")) <= 4000:
            return answer, []
        attachment = discord.File(io.BytesIO(answer.encode("utf-8")), filename="muse.txt")
        return "Muse の応答を添付しました。", [attachment]

    @app_commands.describe(prompt="Muse に送るメッセージ")
    async def muse(self, interaction: discord.Interaction, prompt: app_commands.Range[str, 1, 4000]) -> None:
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

    PROFILE_DIR.mkdir(mode=0o700, exist_ok=True)
    async with async_playwright() as playwright:
        context = await playwright.chromium.launch_persistent_context(
            PROFILE_DIR, headless=False, chromium_sandbox=True, no_viewport=True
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
            await chat.open(wait_for_login=mode == "run")
            if mode == "check":
                print(await chat.ask(prompt))
                return

            async with MuseBot(chat, guild_id, channel_id) as bot:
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
