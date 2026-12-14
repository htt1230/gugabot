# MuseBot

Discord の `/muse` で受け取った質問を Chromium 上の Meta Muse に送り、応答を元のチャンネルで質問者だけに表示します。指定した Discord ユーザー 1 人が使う構成です。Muse の応答が長い場合は、全文を `muse.txt` で返します。

## セットアップ

Python 3.11 以降と、Chromium のウィンドウを開けるデスクトップ環境を使います。

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
test -e .env || (umask 077 && cp .env.example .env)
```

### Discord

1. Discord Developer Portal でアプリを作成し、**Bot** タブで発行したトークンを `.env` の `DISCORD_TOKEN` に設定します。
2. **Installation** で **Guild Install** の `bot` と `applications.commands` を有効にして、対象サーバーへアプリをインストールします。**Interactions Endpoint URL** は空欄にします。スラッシュコマンドを Gateway 経由で受け取るので、Message Content Intent の設定は不要です。 [Discord のセットアップガイド](https://docs.discord.com/developers/quick-start/getting-started)
3. Discord の **ユーザー設定 → 詳細設定 → 開発者モード** をオンにし、右クリックでコピーしたサーバー、チャンネル、自分のユーザーの ID を、それぞれ `DISCORD_GUILD_ID`、`DISCORD_CHANNEL_ID`、`DISCORD_USER_ID` に設定します。

### Muse

```sh
python musebot.py login
```

開いた Chromium の画面で Meta アカウントにログインし、チャット画面まで進みます。チャットの URL を `.env` の `MUSE_URL` に設定します。ログイン状態はこのプロジェクト専用の `.muse-profile/` に保存されます。実際の画面で要素を確認したら、Chromium を終了します。

チャット画面の要素を右クリックして **検証** を開くと、Playwright 用の CSS セレクターを決められます。セレクターの値に空白や `#` が含まれる場合は `.env` で引用符で囲みます。 [Playwright のセレクターガイド](https://playwright.dev/python/docs/locators)

| 設定 | 対象 |
| --- | --- |
| `MUSE_INPUT_SELECTOR` | チャット入力欄。`textarea` または `contenteditable` 要素そのものを指定します。 |
| `MUSE_SEND_SELECTOR` | 送信ボタン。空欄の場合は入力欄で Enter を押します。 |
| `MUSE_REPLY_SELECTOR` | Muse が送った各応答の外枠。ユーザーの発言や入力中のインジケーターを含めず、古い応答から新しい応答の順にマッチするようにします。 |
| `MUSE_DONE_SELECTOR` | 個別の応答内で、生成完了後に初めて表示される要素。生成中と完了後を見比べて指定します。 |
| `MUSE_BODY_SELECTOR` | 個別の応答内の本文。空欄の場合は応答の外枠から表示テキストを取得します。 |

同じ Muse チャットに別の端末やウィンドウから同時に送信すると、どの応答がボットへの返信か判別できなくなります。既存の会話を残したい場合は、Muse のサイドチャットをボット用に用意できます。 [Meta の Muse 利用ガイド](https://www.meta.com/help/superintelligence/1331373868832401/)

## 起動

まず Discord を介さず、Muse への送信と応答の取得を確認します。

```sh
python musebot.py check '「接続できました」とだけ返してください。'
python musebot.py run
```

指定チャンネルで `/muse` を選び、`prompt` に質問を入力します。応答を待つ間は次の質問を受け付けません。応答完了が時間内に確認できない場合は Chromium で送信結果を確認してください。ログインの有効期限が切れた場合は、ボットを停止してから `python musebot.py login` をやり直します。
