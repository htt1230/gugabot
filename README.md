# MuseBot

指定した Discord チャンネルに誰かがメッセージを投稿すると、本文を Chromium 上の Meta Muse に送り、応答をボット自身の新規メッセージとして同じチャンネルに投稿します。Muse が生成した画像はファイルとして添付します。相槌だけで済むと Muse が判断した投稿には、絵文字リアクションを一つ付けます。登録したサーバーでは、スラッシュコマンドを使える全員が `/muse` から自分だけに見える応答も受け取れます。応答が長い場合は、全文を `muse.txt` で返します。

## セットアップ

Python 3.11 以降と、Chromium のウィンドウを開けるデスクトップ環境を使います。

### Windows のコマンドプロンプト（cmd.exe）

ZIP を使う場合は、先に展開してください。`requirements.txt` と `musebot.py` があるフォルダーに移動してから実行します。下の `cd` は、ユーザーフォルダーの直下に `musebot` フォルダーを置いた場合の例です。

```bat
cd /d "%USERPROFILE%\musebot"
dir requirements.txt musebot.py
python -m venv .venv
.venv\Scripts\activate.bat
python -m pip install -r requirements.txt
python -m playwright install chromium
if not exist .env copy .env.example .env
```

以降の `python` コマンドは、プロンプトの先頭に `(.venv)` が表示されている同じウィンドウで実行します。新しいコマンドプロンプトを開いた場合は、プロジェクトフォルダーに移動して `.venv\Scripts\activate.bat` を実行します。

### macOS / Linux

`requirements.txt` と `musebot.py` があるフォルダーで実行します。

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m playwright install chromium
test -e .env || (umask 077 && cp .env.example .env)
```

### Discord

1. Discord Developer Portal でアプリを作成し、**Bot** タブで発行したトークンを `.env` の `DISCORD_TOKEN` に設定します。
2. **Bot → Privileged Gateway Intents** の **Message Content Intent** をオンにして保存します。通常のメッセージ本文を受け取るために必要です。 [Discord の Gateway ガイド](https://docs.discord.com/developers/events/gateway#message-content-intent)
3. **Installation** で **Guild Install** の `bot` と `applications.commands` を有効にして、対象サーバーへアプリをインストールします。**Interactions Endpoint URL** は空欄にします。対象チャンネルでは、ボットに **チャンネルを見る**、**メッセージを送信**、**ファイルを添付**、**メッセージ履歴を読む**、**リアクションを追加** の権限を付けます。 [Discord のセットアップガイド](https://docs.discord.com/developers/quick-start/getting-started) [リアクションの権限](https://docs.discord.com/developers/resources/message#create-reaction)
4. Discord の **ユーザー設定 → 詳細設定 → 開発者モード** をオンにします。右クリックでコピーしたサーバーと返信先チャンネルの ID を、それぞれ `DISCORD_GUILD_ID` と `DISCORD_CHANNEL_ID` に設定します。通常の投稿への返信は、指定チャンネルに書き込める全員が使えます。

起動時に Discord の `50001 Missing Access` が出る場合は、`DISCORD_GUILD_ID` が招待先のサーバー ID か確認します。Developer Portal で `DISCORD_TOKEN` を発行したアプリの **Installation** を開き、招待リンクからそのサーバーにボットを追加します。スラッシュコマンドの登録が拒否されても、通常投稿を受け取るための接続を続け、サーバーやチャンネルが見えない場合は起動画面に表示します。 [Discord のエラーコード](https://docs.discord.com/developers/topics/opcodes-and-status-codes#json-json-error-codes) [サーバーへの追加方法](https://docs.discord.com/developers/quick-start/getting-started#install-to-server)

#### ニックネームの変更

指定チャンネルでは「自分の名前をググに変えて」「MuseBot の名前をググガガに変えて」のように文章でも依頼できます。他の人の名前を変える依頼では、対象者に確認を送り、その人が3分以内に確認メッセージへ `OK` とリプライすると、権限とロール順を再確認して変更します。

`/nickname name:新しい名前` で自分のサーバーニックネームを変更します。`member` で対象を選ぶと、他のメンバーや MuseBot のニックネームを変更できます。`name` を省略すると対象のニックネームを解除します。変更結果は実行者に表示され、操作はサーバーの監査ログに記録されます。

実行者には、自分を変更する場合は **ニックネームの変更**、他のメンバーを変更する場合は **ニックネームの管理** が必要です。ボットのロールには、メンバーを変更するための **ニックネームの管理** と、ボット自身に付いたニックネームを変更するための **ニックネームの変更** を付けます。権限を持つ実行者とボットのロール順に従って、変更できる相手が決まります。 [Discord の権限](https://docs.discord.com/developers/topics/permissions#permissions-bitwise-permission-flags) [Discord のロール階層](https://support.discord.com/hc/en-us/articles/214836687-Discord-Roles-and-Permissions)

#### カスタム絵文字と投票

指定チャンネルでは通常の文章で依頼できます。たとえば「次のお題、猫か宇宙で投票作って」、画像を添えて「これ絵文字にして」、または「笑ってる白猫の絵文字を作って」です。Muse が依頼の内容を読み取り、情報が足りないときは質問します。同じ投稿者が3分以内に答えると、依頼の続きを処理します。操作には実行者とボットの権限が必要です。

- `/emoji name:gugacat` で `image` に画像を添付するか、`prompt` に「白い猫が笑っている」のような説明を入れます。画像を128×128の静止 PNG にしてサーバーに登録します。実行者とボットの両方に **エクスプレッションの作成** が必要です。 [Discord のカスタム絵文字 API](https://docs.discord.com/developers/resources/emoji#create-guild-emoji)
- `/poll question:次のお題は？ options:猫|宇宙|ラーメン` で同じチャンネルに投票を出します。選択肢は2〜10件で、`hours` の初期値は24時間です。`multiple` をオンにすると複数回答を許可します。実行者とボットの両方に **投票を送信** が必要です。 [Discord の投票 API](https://docs.discord.com/developers/resources/poll#poll-create-request-object)

### Muse

```sh
python musebot.py login
```

開いた Chromium の画面で Meta アカウントにログインし、チャット画面まで進みます。チャットの URL を `.env` の `MUSE_URL` に設定します。ログイン状態はこのプロジェクト専用の `.muse-profile/` に保存されます。実際の画面で要素を確認したら、Chromium を終了します。

Muse のチャット画面用のセレクターは組み込み済みです。`.env` の `MUSE_*_SELECTOR` は空欄のまま起動できます。画面構造が変わって個別の指定が必要な場合は、チャット画面の要素を右クリックして **検証** を開きます。空白や `#` を含む値は `.env` で引用符で囲みます。 [Playwright のセレクターガイド](https://playwright.dev/python/docs/locators)

| 設定 | 対象 |
| --- | --- |
| `MUSE_INPUT_SELECTOR` | チャット入力欄。`textarea` または `contenteditable` 要素そのものを指定します。 |
| `MUSE_SEND_SELECTOR` | 送信ボタン。空欄の場合は入力欄で Enter を押します。 |
| `MUSE_REPLY_SELECTOR` | Muse が送った各応答の外枠。ユーザーの発言や入力中のインジケーターを含めず、古い応答から新しい応答の順にマッチするようにします。 |
| `MUSE_DONE_SELECTOR` | 個別の応答の生成完了を示す要素。独自の `MUSE_REPLY_SELECTOR` を使用する場合は、こちらも指定します。 |
| `MUSE_BODY_SELECTOR` | 個別の応答内の本文。独自の `MUSE_REPLY_SELECTOR` を指定してこちらを空欄にした場合は、応答の外枠から表示テキストを取得します。 |

同じ Muse チャットに別の端末やウィンドウから同時に送信すると、どの応答がボットへの返信か判別できなくなります。既存の会話を残したい場合は、Muse のサイドチャットをボット用に用意できます。 [Meta の Muse 利用ガイド](https://www.meta.com/help/superintelligence/1331373868832401/)

## 起動

Windows では `start-musebot.bat` をダブルクリックして起動します。プロジェクトの `.venv` を使い、そこに Python がなければ `%USERPROFILE%\.venv` を探します。依存パッケージや Chromium が不足している場合は、起動前にダウンロードしてインストールします。

起動時にログイン画面が表示されたら、開いた Chromium で Meta アカウントにログインし、同じタブで Muse のチャット画面を開きます。チャットの入力欄が表示されるとボットが Discord に接続します。そのまま Chromium を開いておいてください。

まず Discord を介さず、Muse への送信と応答の取得を確認します。

```text
python musebot.py check "接続できました、とだけ返してください。"
python musebot.py run
```

指定チャンネルにテキストや画像を投稿すると、Muse が会話に関係がない、または返事をしなくてよいと判断した投稿は無視します。返事が必要な投稿には同じチャンネルへ応答を投稿します。MuseBot の発言へのリプライでは、返信先の発言も会話の文脈として Muse に渡します。ほかのユーザーへのリプライや、ほかのユーザー・ロール、`@everyone`・`@here` 宛ての投稿はスキップします。

投稿に添付した PNG、JPEG、WebP、GIF、AVIF は、1投稿あたり合計24 MiBまで Muse に添付します。画像だけの投稿にも反応します。「猫のイラストを生成して」「写真送って」のような依頼では、チャット内に生成画像が表示されるまで待って添付します。複数の投稿は順番に処理し、本文と画像は同じ Muse チャットに送られます。

同じ人が同じ文章を20秒以内に3回投稿したり、ひとつの投稿で同じ表現を3回以上繰り返したりすると、ボットがその人に `@メンション お前うるさい` と投稿します。警告は同じ人につき60秒に1回です。

通常の投稿と `/muse` では、投稿者の Discord ユーザー ID と表示名を Muse に渡します。表示名が変わっても、同じ ID の人として会話や好みを覚えるよう Muse に指示します。

Muse が画像を生成できないと返答した場合は、その文章を投稿して次の依頼に進みます。画像も生成不可の返答も時間内に確認できない場合は、画像の待機を打ち切って次の依頼を処理します。

起動画面には Muse の入力準備、送信操作、投稿の表示、応答の取得が順に表示されます。止まった場合は、Chromium を最大化して入力欄と投稿を確認します。ボットの処理中は、同じチャットに手動で送信せず、処理が終わってから手動の短いメッセージで動作を確認してください。ログインの有効期限が切れた場合は、ボットを再起動して Chromium でログインし直します。

## 生成済みの画像を再送する

ボットを停止してから Windows のコマンドプロンプトで `start-musebot.bat send-image <Muse画像のメッセージID>` を実行します。`<Muse画像のメッセージID>` には画像の外枠にある `data-message-id` を指定します。開いた Chromium で画像のある Muse チャットを表示して、必要なら画像までスクロールします。指定した画像を `.env` の `DISCORD_CHANNEL_ID` に一度投稿し、投稿リンクを表示します。
