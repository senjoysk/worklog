# worklog

macOSで作業ログを自動記録し、LLMで日報を生成するツール。

## 機能

- **毎分実行**: アクティブウィンドウの情報をキャプチャ
  - アプリ名・ウィンドウタイトルの取得
  - アクティブディスプレイのスクリーンショット
  - Vision Framework による OCR テキスト抽出
  - JSONL 形式でログ保存
  - **アイドル検出**: 5分以上操作がない場合は自動スキップ
  - **画面ロック検出**: ロック中は自動スキップ

- **10分ごとの実行**: 直近10分のログ（アプリ名・ウィンドウタイトル・OCR）をまとめる
  - 正規表現で個人情報を伏せ字にし、WhatsApp は利用時間だけを残す
  - Claude Code（`claude -p`、Haiku）で `reports/blocks/<日付>/<HHMM>.md` に保存

- **日次実行**: 10分ごとのまとめから日報を自動生成
  - Claude Code（Sonnet）が作業ごとにブロックを分類し、時間はブロック数から計算
  - Markdown 形式で保存
  - 18:00 に当日の仮日報、00:05 に前日の正式な日報
  - **Slack自動投稿**: 設定すればプライベートチャンネルに自動投稿

- **週次実行**: 金曜18時に月〜金の日報から週報を自動生成
  - 月〜金の作業サマリー
  - 学習・調査メモ
  - 振り返り
  - 来週の準備事項

- **メニューバーアプリ**: サービスの状態管理
  - メニューバーにアイコン表示（●実行中 / ○停止中）
  - キャプチャ・日報生成サービスの停止/再開
  - ログイン時に自動起動

## セットアップ

### 1. Claude Code の準備

日報・週報の生成には [Claude Code](https://claude.com/claude-code) を使います。
`claude` コマンドが `~/.local/bin/claude` にあり、ログイン済みであることを確認してください。

```bash
claude auth login
echo "hi" | claude -p --model haiku
```

launchd から実行するため、plist の `PATH` に `~/.local/bin`、`USER` にユーザー名を設定しています。

### 2. 環境変数の設定（Slack投稿する場合のみ）

```bash
cp .env.example .env
```

`.env` を編集:
```env
SLACK_BOT_TOKEN=xoxb-your-bot-token
SLACK_CHANNEL_ID=C0123456789
```

### 3. Slack連携の設定（オプション）

日報をSlackに自動投稿する場合:

1. [Slack App](https://api.slack.com/apps) を作成
2. **OAuth & Permissions** で `chat:write` スコープを追加
3. ワークスペースにインストールして **Bot User OAuth Token** を取得
4. プライベートチャンネルを作成し、Botを招待（`/invite @your-bot`）
5. チャンネルIDを取得（チャンネル名を右クリック → 「リンクをコピー」→ 末尾のID）
6. `.env` に `SLACK_BOT_TOKEN` と `SLACK_CHANNEL_ID` を設定

### 4. ビルド

```bash
# ビルドスクリプトで全バイナリをビルド（venv作成・依存関係インストールも自動）
./scripts/build.sh

# 日報・週報・10分ごとのまとめのバイナリだけをビルド（画面収録の権限に影響しない）
./scripts/build.sh reports
```

キーチェーンに自己署名のコード署名証明書 `worklog-codesign` があれば、それで署名します
（adhoc署名だと再ビルドのたびに画面収録の権限が外れるため）。
それでも再許可を求められることがあるので、`worklog` を作り直したあとは `logs/worklog.log` で記録の再開を確認してください。

ビルドスクリプトは自動的に:
- `.venv/` にPython仮想環境を作成
- `requirements.txt` の依存関係をインストール
- PyInstallerでバイナリをビルド

<details>
<summary>手動でビルドする場合</summary>

```bash
# venv作成・有効化
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip install pyinstaller

# Swiftバイナリをビルド
swiftc -O -o dist/ocr_tool src/ocr_tool.swift

# Pythonバイナリをビルド
pyinstaller --onefile --name worklog --distpath dist --workpath build --specpath build --paths src --hidden-import window_info src/main.py
pyinstaller --onefile --name worklog-daily --distpath dist --workpath build --specpath build --paths src --hidden-import block_report src/daily_report.py
pyinstaller --onefile --name worklog-block --distpath dist --workpath build --specpath build --paths src src/block_report.py
pyinstaller --onefile --name worklog-weekly --distpath dist --workpath build --specpath build --paths src --hidden-import block_report src/weekly_report.py
pyinstaller --onefile --windowed --name worklog-menubar --distpath dist --workpath build --specpath build src/menubar_app.py

# コード署名（画面収録権限維持のため）
codesign --force --sign worklog-codesign --identifier "com.user.worklog" dist/worklog
codesign --force --sign worklog-codesign --identifier "com.user.worklog.ocr" dist/ocr_tool
```

</details>

### 5. インストール

```bash
chmod +x scripts/install.sh scripts/uninstall.sh
./scripts/install.sh
```

### 6. macOS権限の設定

初回実行時に以下の権限が必要です:

1. **システム設定 > プライバシーとセキュリティ > 画面収録**
   - `worklog` と `ocr_tool` を許可

2. **システム設定 > プライバシーとセキュリティ > アクセシビリティ**（任意）
   - `worklog` を許可（ウィンドウタイトルは画面収録の権限だけでも取得できる）

## 使い方

### 手動実行

```bash
# キャプチャを1回実行
./dist/worklog

# 10分ごとのまとめを作成（省略時は今日の未処理分）
./dist/worklog-block 2025-01-15

# 特定日付の日報を生成（未処理のまとめを先に作る。--no-slack で投稿しない）
./dist/worklog-daily 2025-01-15

# 日報を再生成（スクリプト使用）
./scripts/regenerate-report.sh 2025-01-15

# 週報を生成（指定日を含む週）
./dist/worklog-weekly 2025-01-15
```

### サービスの管理

```bash
# 状態確認
launchctl list | grep worklog
# 出力例: -  0  com.user.worklog
# 最初の列: PID（待機中は -）
# 2番目の列: 終了コード（0=正常）

# 全サービスを再起動（スクリプト使用）
./scripts/restart.sh

# 手動で停止
launchctl unload ~/Library/LaunchAgents/com.user.worklog.plist
launchctl unload ~/Library/LaunchAgents/com.user.worklog.block.plist
launchctl unload ~/Library/LaunchAgents/com.user.worklog.daily.plist
launchctl unload ~/Library/LaunchAgents/com.user.worklog.menubar.plist

# 手動で再開
launchctl load ~/Library/LaunchAgents/com.user.worklog.plist
launchctl load ~/Library/LaunchAgents/com.user.worklog.block.plist
launchctl load ~/Library/LaunchAgents/com.user.worklog.daily.plist
launchctl load ~/Library/LaunchAgents/com.user.worklog.menubar.plist
```

### ログの確認

```bash
# 実行ログ
tail -f logs/worklog.log

# エラーログ
tail -f logs/worklog.error.log

# キャプチャされたデータ（今日分）
tail -f logs/$(date +%Y-%m-%d).jsonl
```

### アンインストール

```bash
./scripts/uninstall.sh
```

## ファイル構成

```
worklog/
├── src/
│   ├── main.py           # キャプチャスクリプト（ソース）
│   ├── block_report.py   # 10分ごとのまとめ（ソース）
│   ├── redact.py         # 送信前の伏せ字処理
│   ├── daily_report.py   # 日報生成スクリプト（ソース）
│   ├── weekly_report.py  # 週報生成スクリプト（ソース）
│   ├── menubar_app.py    # メニューバーアプリ（ソース）
│   ├── window_info.py    # ウィンドウ情報取得
│   └── ocr_tool.swift    # Vision Framework OCR（ソース）
├── dist/                 # ビルド成果物（Git管理外）
│   ├── worklog           # キャプチャ用バイナリ
│   ├── worklog-block     # 10分ごとのまとめ用バイナリ
│   ├── worklog-daily     # 日報生成用バイナリ
│   ├── worklog-weekly    # 週報生成用バイナリ
│   ├── worklog-menubar.app  # メニューバーアプリ
│   └── ocr_tool          # OCR用バイナリ
├── logs/
│   └── YYYY-MM-DD.jsonl  # 日付ごとのログ
├── reports/
│   ├── blocks/YYYY-MM-DD/HHMM.md  # 10分ごとのまとめ（.sent.txt は送信したテキスト）
│   ├── YYYY-MM-DD.md     # 生成された日報
│   └── YYYY-WXX.md       # 生成された週報
├── tmp/                  # 一時ファイル（スクリーンショット等）
├── launchd/
│   ├── com.user.worklog.plist        # 毎分実行用
│   ├── com.user.worklog.block.plist  # 10分ごとのまとめ用
│   ├── com.user.worklog.daily.plist  # 日次実行用
│   ├── com.user.worklog.preliminary.plist  # 仮日報（18時）
│   ├── com.user.worklog.weekly.plist # 週次実行用（金曜18時）
│   └── com.user.worklog.menubar.plist  # メニューバーアプリ自動起動用
├── scripts/
│   ├── build.sh          # 全バイナリのビルド
│   ├── install.sh        # インストール
│   ├── uninstall.sh      # アンインストール
│   ├── restart.sh        # サービス再起動
│   └── regenerate-report.sh  # 日報再生成
├── .env                  # 環境変数（Git管理外）
├── .env.example
└── requirements.txt
```

## ログ形式（JSONL）

```json
{"timestamp": "2025-01-15T14:32:00", "app": "Visual Studio Code", "window_title": "main.py - worklog", "display": 1, "ocr_text": "..."}
```

## 日報形式

```markdown
# 2025-01-15 日報

## 作業内容
- worklogプロジェクトの開発 (3時間0分)
    - 時間帯: 09:00〜11:30, 14:00〜14:30
    - 日報生成を10分ごとのまとめ方式に変更
- ドキュメント作成 (2時間0分)
    - 時間帯: 15:00〜17:00
    - README を更新

記録のある時間: 5時間0分（30ブロック）

## 得られた知見・メモ
- Vision Frameworkは日本語OCRも対応

## 作業中のもの
- README.mdの完成

## 使用アプリ
| アプリ名 | 使用時間 |
|---------|---------|
| Code | 4時間30分 |
| Chrome | 2時間0分 |
```

## トラブルシューティング

### スクリーンショットが取れない
→ 画面収録の権限を確認

### ウィンドウ名が取れない
→ 画面収録の権限を確認

### 日報が生成されない
→ `echo hi | claude -p --model haiku` が動くか（ログイン状態）を確認
→ `logs/block_report.log` を確認
→ `logs/daily_report.error.log` を確認

### launchdが動かない
```bash
# ログを確認
cat ~/Work/senjoysk/worklog/logs/worklog.error.log

# plistの文法チェック
plutil ~/Library/LaunchAgents/com.user.worklog.plist
```
