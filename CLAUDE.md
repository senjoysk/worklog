# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

macOSで作業ログを自動記録し、Claude Code（`claude -p`）で日報・週報を生成するツール。launchdでバックグラウンド実行される。

## Build Commands

```bash
# 依存関係インストール
pip3 install -r requirements.txt
pip3 install pyinstaller rumps

# 全バイナリをビルド（推奨）
./scripts/build.sh

# 日報・週報・まとめのバイナリだけをビルド（画面収録の権限に触れない）
./scripts/build.sh reports

# インストール/アンインストール
./scripts/install.sh
./scripts/uninstall.sh

# サービス再起動
./scripts/restart.sh

# 日報再生成
./scripts/regenerate-report.sh 2025-01-15
```

## Manual Execution

```bash
# キャプチャを1回実行
./dist/worklog

# 特定日付の日報を生成
./dist/worklog-daily 2025-01-15

# 当日の仮日報を生成（18:00時点用）
./dist/worklog-daily --preliminary

# メニューバーアプリ起動
open dist/worklog-menubar.app
```

## Architecture

### データフロー
1. **main.py** (毎分実行): アイドル/ロック検出 → ウィンドウ情報取得 → スクリーンショット → OCR → JSONL保存
   - 5分以上アイドル or 画面ロック中はスキップ
2. **block_report.py** (10分ごと): 10分ぶんのJSONL → 伏せ字(redact.py) → Haiku → `reports/blocks/<日付>/<HHMM>.md`
3. **daily_report.py** (日次実行): 未処理ブロックを処理 → まとめをSonnetで分類（JSON Schema） → 時間はブロック数からPythonで計算 → Markdown保存 → Slack投稿
4. **weekly_report.py** (週次実行): 月〜金の日報 → Sonnetでテーマ分け（JSON Schema） → 時間はPythonで合計 → Markdown保存 → Slack投稿
5. **menubar_app.py**: launchdサービスの状態監視・制御UI

### コンポーネント依存関係
```
main.py
  └── window_info.py (PyObjC経由でアクティブウィンドウ取得)
  └── ocr_tool (Swiftバイナリ、Vision Framework使用)

daily_report.py
  └── block_report.py / redact.py
  └── Claude Code CLI（--tools "" --setting-sources "" で実行。ユーザー設定を読ませない）

menubar_app.py
  └── rumps (メニューバーUI)
  └── launchctl (サービス制御)
```

### パス解決
スクリプトとPyInstallerバイナリ両方で動作するよう、`get_project_root()` で以下の順にプロジェクトルートを決定:
1. 環境変数 `WORKLOG_ROOT`
2. `sys.frozen` (PyInstallerバイナリ) → `sys.executable` の親の親
3. `__file__` の親の親

### launchdサービス
- `com.user.worklog` - 毎分実行（StartInterval: 60）
- `com.user.worklog.block` - 10分ごとに実行（StartInterval: 600）、10分ごとのまとめを生成
- `com.user.worklog.preliminary` - 毎日18:00実行、当日の仮日報を生成・Slack投稿
- `com.user.worklog.daily` - 毎日00:05実行、前日の正式日報を生成・Slack投稿
- `com.user.worklog.weekly` - 毎週金曜18:00実行（StartCalendarInterval）
- `com.user.worklog.menubar` - ログイン時起動（RunAtLoad）

## 設定値（main.py）
- `IDLE_THRESHOLD_SECONDS = 300` - アイドル検出閾値（5分）
- `MAX_OCR_TEXT_LENGTH = 5000` - OCRテキスト最大長

## macOS権限要件
- **画面収録**: worklog, ocr_tool
- **アクセシビリティ**: worklog
