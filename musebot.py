import argparse
import asyncio
import base64
from collections import deque
from contextlib import suppress
from dataclasses import dataclass
import io
import json
import os
from pathlib import Path
import re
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
MUSE_ASSISTANT_MESSAGE = f'{MUSE_MESSAGE}[data-message-role="assistant"]'
MUSE_BODY = "[data-hatch-assistant-message-body]"
MUSE_REPLY = f"{MUSE_ASSISTANT_MESSAGE}:has({MUSE_BODY})"
MUSE_IMAGE = '[data-testid="hatch-chat-attachment-presentation-image"] img[src]'
MUSE_STREAMING = '[data-hatch-markdown-streaming="true"]'
MUSE_DONE = '[data-hatch-markdown-streaming="false"], [data-hatch-plain-text="true"]'
INPUT_TIMEOUT_MS = 12_000
REPLY_TIMEOUT_SECONDS = 180
IMAGE_REPLY_TIMEOUT_SECONDS = 300
IMAGE_UNAVAILABLE = re.compile(r"\[\[image:unavailable\]\]\s*\Z")
IMAGE_DECLINED = re.compile(
    r"(?:画像|イラスト|写真|リクエスト|依頼).{0,38}"
    r"(?:生成|作成|作ること|描くこと|対応|提供|お手伝い|お応え|お答え)(?:は|が|することは|することが)?"
    r"(?:できません|出来ません|できない|できかねます|できなかった|に失敗)"
    r"|(?:画像|イラスト|写真).{0,38}(?:作れません|作れない|描けません|描けない)"
    r"|(?:cannot|can['’]t|unable to|won['’]t|could not|couldn['’]t).{0,26}"
    r"(?:generate|create|make|draw|provide).{0,38}(?:image|picture|illustration|photo)"
    r"|(?:cannot|can['’]t|unable to) (?:help with|fulfill) (?:that|this|your) request"
    r"|(?:画像|イラスト).{0,16}(?:生成|作成).{0,14}(?:エラーが発生|失敗しました)"
    r"|(?:その内容|この内容|それ)(?:は|には).{0,18}(?:できません|できない|手伝えません|対応しかねます)",
    re.IGNORECASE,
)
ALTERNATE_IMAGE = re.compile(
    r"(?:代わりに|かわりに).{0,45}(?:画像|イラスト|写真).{0,25}"
    r"(?:(?:生成|作成)(?:します|しています)|作ります|描きます|作るね|描くね)"
    r"|(?:instead|alternatively).{0,40}"
    r"(?:I['’]ll|I will|I['’]m going to) (?:generate|create|draw|make)",
    re.IGNORECASE,
)
IMAGE_UPLOAD_BUDGET = 24 * 1024**2
IMAGE_EXTENSIONS = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}
IMAGE_REQUEST = re.compile(
    r"描いて|描け|画像生成|イラスト生成|"
    r"(?:画像|イラスト|絵|写真|ロゴ|ポストカード|スクショ).{0,24}"
    r"(?:生成|作って|作成|作れ|撮って|撮影|送って|送れ|見せて|貼って|ちょうだい|ください|欲しい|ほしい)|"
    r"\b(?:generate|create|draw|make|design|send|show)\b.{0,50}\b(?:image|picture|photo|illustration|logo|artwork)\b",
    re.IGNORECASE | re.DOTALL,
)
REACTIONS = ("👍", "❤️", "😂", "🎉", "😮", "👀", "🙌")
REACTION_LINE = re.compile(r"^[ \t]*\[\[reaction:([^\]\r\n]+)\]\][ \t]*$", re.MULTILINE)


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


@dataclass(frozen=True)
class MuseAnswer:
    text: str
    images: tuple[tuple[str, bytes], ...] = ()


def extract_reaction(text: str) -> tuple[str, str | None]:
    markers = REACTION_LINE.findall(text)
    if not markers:
        return text, None
    body = REACTION_LINE.sub("", text).strip()
    if not body and len(markers) == 1 and markers[0].strip() in REACTIONS:
        return "", markers[0].strip()
    return body, None


def discord_payload(text: str, images: tuple[tuple[str, bytes], ...]) -> tuple[str | None, list[discord.File]]:
    attachments = [discord.File(io.BytesIO(data), filename=name) for name, data in images]
    if len(text.encode("utf-16-le")) > 4000:
        attachments.append(discord.File(io.BytesIO(text.encode("utf-8")), filename="muse.txt"))
        return "Muse の応答を添付しました。", attachments
    return text or None, attachments


class MuseChat:
    def __init__(self, page: Page, settings: MuseSettings):
        self.page = page
        self.settings = settings
        self.lock = asyncio.Lock()
        self.pending_done: Locator | None = None
        self.abandoned_image_turns: deque[str] = deque(maxlen=32)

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

    async def completed_text(self, reply: Locator) -> str:
        if not await self.completion_marker(reply).is_visible():
            return ""
        selector = self.settings.body_selector
        body = reply.locator(selector) if selector else reply
        return (await body.inner_text(timeout=INPUT_TIMEOUT_MS)).strip()

    async def wait_for_image_or_decline(self, images: Locator, reply: Locator) -> str | None:
        while not await images.first.is_visible():
            text = await self.completed_text(reply)
            if IMAGE_UNAVAILABLE.search(text) or (IMAGE_DECLINED.search(text) and not ALTERNATE_IMAGE.search(text)):
                return IMAGE_UNAVAILABLE.sub("", text).strip() or "Muse はこの画像を生成できませんでした。"
            await asyncio.sleep(0.3)
        return None

    async def remember_abandoned_image_turns(self, rows: Locator) -> None:
        turns = await rows.evaluate_all(
            "rows => [...new Set(rows.map(row => row.getAttribute('data-message-turn-id')))].filter(Boolean)"
        )
        self.abandoned_image_turns.extend(turn for turn in turns if turn not in self.abandoned_image_turns)

    async def read_images(self, images: Locator, byte_limit: int) -> tuple[tuple[str, bytes], ...]:
        attachments = []
        # Leave room for a text attachment and multipart metadata in the Discord upload.
        remaining_bytes = IMAGE_UPLOAD_BUDGET
        for index, image in enumerate((await images.all())[:9], start=1):
            if remaining_bytes <= 0:
                break
            try:
                async with asyncio.timeout(INPUT_TIMEOUT_MS / 1000):
                    encoded = await image.evaluate(
                        """async (image, { byteLimit, types }) => {
                            await image.decode();
                            const source = new URL(image.currentSrc);
                            let blob;
                            if (source.protocol === 'data:' || source.origin === location.origin) {
                                try {
                                    const response = await fetch(source, {redirect: 'error'});
                                    if (response.ok) blob = await response.blob();
                                } catch {
                                    // The decoded image may still be available to the canvas.
                                }
                            }
                            if (!blob || !types.includes(blob.type) || blob.size > byteLimit) {
                                const canvas = document.createElement('canvas');
                                const scale = Math.min(1, 1920 / Math.max(image.naturalWidth, image.naturalHeight));
                                canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
                                canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
                                canvas.getContext('2d').drawImage(image, 0, 0, canvas.width, canvas.height);
                                blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
                            }
                            if (!blob || !blob.size || blob.size > byteLimit) return null;
                            const reader = new FileReader();
                            return await new Promise((resolve, reject) => {
                                reader.onload = () => resolve({type: blob.type, data: reader.result.split(',')[1]});
                                reader.onerror = reject;
                                reader.readAsDataURL(blob);
                            });
                        }""",
                        {"byteLimit": min(byte_limit, remaining_bytes), "types": list(IMAGE_EXTENSIONS)},
                    )
            except (BrowserError, TimeoutError):
                print(f"Muse の画像 {index} を取得できませんでした。", flush=True)
                continue
            if encoded and encoded["type"] in IMAGE_EXTENSIONS:
                extension = IMAGE_EXTENSIONS[encoded["type"]]
                data = base64.b64decode(encoded["data"])
                attachments.append((f"muse-{index}.{extension}", data))
                remaining_bytes -= len(data)
        return tuple(attachments)

    async def image_message(self, message_id: str, *, byte_limit: int) -> tuple[tuple[str, bytes], ...]:
        if not re.fullmatch(r"[A-Za-z0-9:_-]{1,128}", message_id):
            raise MuseError("Muse の data-message-id を指定してください。")
        message = self.page.locator(f"{MUSE_ASSISTANT_MESSAGE}[data-message-id={json.dumps(message_id)}]")
        images = message.locator(MUSE_IMAGE)
        print("Chromium で対象の Muse チャットを開き、指定した画像までスクロールしてください。", flush=True)
        try:
            await images.first.wait_for(state="visible", timeout=120_000)
        except BrowserTimeout:
            raise MuseError("指定された画像が見つかりません。Muse のチャットとメッセージ ID を確認してください。") from None
        attachments = await self.read_images(images, byte_limit)
        if not attachments:
            raise MuseError("指定された画像のファイルを取得できませんでした。")
        return attachments

    async def ask(self, prompt: str, *, expect_image: bool = False, byte_limit: int = 8 * 1024**2) -> MuseAnswer:
        if self.pending_done is not None:
            if not await self.pending_done.is_visible():
                raise MuseError("前回の送信結果を Muse の画面で確認してください。")
            self.pending_done = None

        settings = self.settings
        if expect_image and settings.reply_selector == MUSE_REPLY:
            prompt = (
                f"{prompt}\n\n画像を出力せず、生成不可・拒否・失敗でこの応答を終える場合だけ、"
                "理由を説明したうえで最後の行に [[image:unavailable]] と書いてください。"
                "画像を生成中、または別の画像を添付する場合はこの記号を付けないでください。"
            )
        print("Muse のチャット入力を準備しています。", flush=True)
        composer = self.page.locator(settings.input_selector)
        if settings.input_selector == MUSE_INPUT:
            composer = self.page.locator(f"{MUSE_READY} {MUSE_INPUT}")
        try:
            await composer.fill(prompt, timeout=INPUT_TIMEOUT_MS)
        except BrowserTimeout:
            raise MuseError("Muse の入力欄を操作できませんでした。開いているタブでチャットが使えるか確認してください。") from None

        replies = self.page.locator(settings.reply_selector)
        current_replies = replies
        assistant_rows = self.page.locator(MUSE_ASSISTANT_MESSAGE)
        images = None
        submitted = None
        if settings.reply_selector == MUSE_REPLY:
            if self.abandoned_image_turns:
                exclusions = "".join(f":not([data-message-turn-id={json.dumps(turn)}])" for turn in self.abandoned_image_turns)
                assistant_rows = assistant_rows.and_(self.page.locator(exclusions))
                replies = replies.and_(assistant_rows)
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
                if expect_image:
                    self.pending_done = None
                elif settings.input_selector == MUSE_INPUT:
                    with suppress(BrowserTimeout):
                        if await composer.input_value(timeout=1_000) == prompt:
                            self.pending_done = None
                raise MuseError("Muse のチャットに投稿が表示されませんでした。ブラウザーで送信結果を確認してください。") from None
            following = submitted.locator("xpath=following::*")
            current_replies = replies.and_(following)
            reply = current_replies.first
            self.pending_done = self.completion_marker(reply)
            assistant_rows = assistant_rows.and_(following)
            images = assistant_rows.locator(MUSE_IMAGE)
            print("Muse のチャットに投稿が表示されました。", flush=True)

        completion = self.pending_done
        image_requested = expect_image and images is not None
        print("Muse の生成画像を待っています。" if image_requested else "Muse の応答を待っています。", flush=True)
        if images is not None:
            completion = completion.or_(images.first).first

        image_timed_out = False
        try:
            async with asyncio.timeout(IMAGE_REPLY_TIMEOUT_SECONDS if image_requested else REPLY_TIMEOUT_SECONDS):
                if image_requested:
                    finished = current_replies.filter(has=self.page.locator(settings.done_selector))
                    if settings.done_selector == MUSE_DONE:
                        finished = finished.filter(has_not=self.page.locator(MUSE_STREAMING))
                    reply = finished.last
                    declined = await self.wait_for_image_or_decline(images, reply)
                    if declined is not None:
                        with suppress(BrowserError):
                            await self.remember_abandoned_image_turns(assistant_rows)
                        print("Muse が画像を生成できないと返答したため、画像待ちを終了します。", flush=True)
                        return MuseAnswer(declined)
                else:
                    await completion.wait_for(state="visible", timeout=0)
        except TimeoutError:
            if image_requested:
                with suppress(BrowserError):
                    await self.remember_abandoned_image_turns(assistant_rows)
                image_timed_out = True
            else:
                if await reply.count():
                    raise MuseError("Muse の応答が表示されましたが、生成完了を確認できませんでした。") from None
                raise MuseError("Muse の応答が画面に表示されませんでした。") from None
        finally:
            if image_requested:
                self.pending_done = None

        text = IMAGE_UNAVAILABLE.sub("", await self.completed_text(reply)).strip()
        image_count = await images.count() if images is not None else 0
        attachments = await self.read_images(images, byte_limit) if image_count else ()
        self.pending_done = None
        if attachments:
            print(f"Muse の画像を {len(attachments)} 枚取得しました。", flush=True)
        if image_timed_out:
            text = f"{text}\n\nMuse の生成画像が時間内に表示されませんでした。".strip()
        elif image_count > len(attachments):
            text = f"{text}\n\nMuse の画像をすべて添付できませんでした。".strip()
        if not text and not attachments:
            raise MuseError("Muse の応答本文を取得できませんでした。応答本文の設定を確認してください。")
        print("Muse の応答を取得しました。", flush=True)
        return MuseAnswer(text, attachments)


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
        if not (permissions.view_channel and can_send):
            print(
                f"ボットのチャンネル {channel.id} への投稿に必要な権限がありません。"
                "『チャンネルを見る』『メッセージを送信』を確認してください。",
                flush=True,
            )
            return

        print("Discord に接続しました。設定したチャンネルの新規投稿を読み取ります。", flush=True)

    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.guild.id != self.guild.id or message.channel.id != self.channel_id:
            return
        if message.author.bot or message.webhook_id is not None or message.is_system():
            return

        async with self.chat.lock:
            answer = await self.muse_reply(message.content, byte_limit=message.guild.filesize_limit, allow_reaction=True)
            text, emoji = extract_reaction(answer.text)
            content, files = discord_payload(text, answer.images)
            if content or files:
                await message.channel.send(content, files=files, allowed_mentions=self.allowed_mentions)
            if emoji and not files:
                try:
                    await message.add_reaction(emoji)
                except discord.HTTPException:
                    print("Discord にリアクションを付けられませんでした。チャンネルの権限を確認してください。", flush=True)

    async def muse_reply(self, prompt: str, *, byte_limit: int, allow_reaction: bool = False) -> MuseAnswer:
        if not prompt.strip():
            return MuseAnswer("Muse に送るテキストを入力してください。")

        expect_image = bool(IMAGE_REQUEST.search(prompt))
        if allow_reaction:
            emojis = " ".join(REACTIONS)
            prompt = (
                "次は Discord チャンネルの投稿です。同じチャンネルで自然に会話する文体で応答してください。"
                "宛名やメンションは付けないでください。"
                "了解や共感など、相槌だけで会話が成立する場合はリアクション1個で返し、"
                f"[[reaction:👍]] のように絵文字を指定した行だけを出力してください。使える絵文字は {emojis} です。"
                "質問や依頼など、文章や画像で応答する場合はリアクションの記法を付けずに応答してください。\n\n"
                f"Discord の投稿\n{prompt}"
            )

        try:
            return await self.chat.ask(prompt, expect_image=expect_image, byte_limit=byte_limit)
        except MuseError as error:
            print(str(error), flush=True)
            return MuseAnswer(str(error))
        except BrowserError:
            return MuseAnswer("Chromium で操作できませんでした。Muse の画面とセレクター設定を確認してください。")

    @app_commands.describe(prompt="Muse に送るメッセージ")
    async def muse(self, interaction: discord.Interaction, prompt: app_commands.Range[str, 1, 4000]) -> None:
        if self.chat.lock.locked():
            await interaction.response.send_message("Muse が応答中です。完了後に送信してください。", ephemeral=True)
            return

        async with self.chat.lock:
            await interaction.response.defer(ephemeral=True, thinking=True)
            byte_limit = interaction.guild.filesize_limit if interaction.guild is not None else 8 * 1024**2
            answer = await self.muse_reply(prompt, byte_limit=byte_limit)
            content, files = discord_payload(answer.text, answer.images)
            await interaction.edit_original_response(
                content=content, attachments=files, allowed_mentions=self.allowed_mentions
            )


async def run(mode: str, prompt: str | None, message_id: str | None = None) -> None:
    settings = MuseSettings.from_env() if mode != "login" else None
    if mode in {"run", "send-image"}:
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
            await chat.open(wait_for_login=mode in {"run", "send-image"})
            if mode == "send-image":
                if message_id is None:
                    raise ValueError("Muse の data-message-id を指定してください。")
                async with discord.Client(intents=discord.Intents.none(), allowed_mentions=discord.AllowedMentions.none()) as client:
                    await client.login(token)
                    guild = await client.fetch_guild(guild_id)
                    channel = await guild.fetch_channel(channel_id)
                    if not isinstance(channel, discord.abc.Messageable):
                        raise ValueError("DISCORD_CHANNEL_ID にメッセージを投稿できるチャンネルを指定してください。")
                    attachments = await chat.image_message(message_id, byte_limit=guild.filesize_limit)
                    _, files = discord_payload("", attachments)
                    sent = await channel.send(files=files)
                    print(f"Discord に画像を投稿しました。 {sent.jump_url}", flush=True)
                return
            if mode == "check":
                answer = await chat.ask(prompt, expect_image=bool(IMAGE_REQUEST.search(prompt)))
                if answer.text:
                    print(answer.text)
                if answer.images:
                    print(f"Muse の画像を {len(answer.images)} 枚取得しました。")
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
    send_image = commands.add_parser("send-image", help="既存の Muse 画像を Discord に投稿する")
    send_image.add_argument("message_id", help="画像を含む Muse の data-message-id")
    check = commands.add_parser("check", help="Discord を使わず Muse に質問する")
    check.add_argument("prompt")
    args = parser.parse_args()
    load_dotenv(PROJECT_DIR / ".env")
    try:
        asyncio.run(run(args.mode, getattr(args, "prompt", None), getattr(args, "message_id", None)))
    except discord.PrivilegedIntentsRequired:
        parser.exit(1, "Discord Developer Portal の Bot タブで Message Content Intent を有効にしてください。\n")
    except (ValueError, MuseError, BrowserError, discord.DiscordException) as error:
        parser.exit(1, f"{error}\n")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
