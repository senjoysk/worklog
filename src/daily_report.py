#!/usr/bin/env python3
"""
worklog - 日報生成スクリプト
前日のログを解析してLLMで日報を生成する
"""

import argparse
import os
import sys
import json
import fcntl
from datetime import datetime, timedelta
from pathlib import Path
from collections import defaultdict

from dotenv import load_dotenv


def get_project_root() -> Path:
    """プロジェクトルートを取得（バイナリ/スクリプト両対応）"""
    # 環境変数が設定されていればそれを使う
    if 'WORKLOG_ROOT' in os.environ:
        return Path(os.environ['WORKLOG_ROOT'])
    # PyInstallerでビルドされた場合
    if getattr(sys, 'frozen', False):
        # バイナリは dist/ にあるので、親がプロジェクトルート
        return Path(sys.executable).parent.parent
    # 通常のスクリプト実行
    return Path(__file__).parent.parent


PROJECT_ROOT = get_project_root()
sys.path.insert(0, str(PROJECT_ROOT))

# 環境変数を読み込み
load_dotenv(PROJECT_ROOT / '.env')

# ディレクトリ設定
LOGS_DIR = PROJECT_ROOT / 'logs'
REPORTS_DIR = PROJECT_ROOT / 'reports'
SLACK_POSTED_FILE = REPORTS_DIR / '.slack_posted'


def load_log_file(date: str) -> list:
    """指定日付のログファイルを読み込み"""
    log_file = LOGS_DIR / f'{date}.jsonl'

    if not log_file.exists():
        print(f"Log file not found: {log_file}")
        return []

    entries = []
    with open(log_file, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    entries.append(json.loads(line))
                except json.JSONDecodeError:
                    continue

    return entries


def analyze_logs(entries: list) -> dict:
    """ログを解析して統計情報を抽出"""
    if not entries:
        return {}

    # アプリ使用時間を集計（1エントリ = 1分と仮定）
    app_usage = defaultdict(int)
    app_windows = defaultdict(set)

    for entry in entries:
        app = entry.get('app', 'Unknown')
        window = entry.get('window_title', '')
        app_usage[app] += 1
        if window:
            app_windows[app].add(window)

    # 時間帯別の活動
    hourly_activity = defaultdict(list)
    for entry in entries:
        try:
            ts = datetime.fromisoformat(entry['timestamp'])
            hour = ts.strftime('%H:00')
            hourly_activity[hour].append({
                'app': entry.get('app', ''),
                'window': entry.get('window_title', '')
            })
        except (KeyError, ValueError):
            continue

    return {
        'total_entries': len(entries),
        'app_usage': dict(app_usage),
        'app_windows': {k: list(v) for k, v in app_windows.items()},
        'hourly_activity': dict(hourly_activity),
        'first_entry': entries[0].get('timestamp', '') if entries else '',
        'last_entry': entries[-1].get('timestamp', '') if entries else ''
    }


def create_summary_for_llm(entries: list, analysis: dict) -> str:
    """LLMに渡すためのサマリーを作成"""
    lines = []
    lines.append("# 作業ログデータ\n")

    # 基本情報
    lines.append(f"## 記録概要")
    lines.append(f"- 記録開始: {analysis.get('first_entry', 'N/A')}")
    lines.append(f"- 記録終了: {analysis.get('last_entry', 'N/A')}")
    lines.append(f"- 総記録数: {analysis.get('total_entries', 0)}件（約{analysis.get('total_entries', 0)}分）\n")

    # アプリ使用時間
    lines.append("## アプリ使用時間")
    app_usage = analysis.get('app_usage', {})
    sorted_apps = sorted(app_usage.items(), key=lambda x: x[1], reverse=True)
    for app, minutes in sorted_apps[:10]:  # 上位10件
        hours = minutes // 60
        mins = minutes % 60
        if hours > 0:
            lines.append(f"- {app}: {hours}時間{mins}分")
        else:
            lines.append(f"- {app}: {mins}分")

    # 主なウィンドウタイトル（ファイル名などの手がかり）
    lines.append("\n## 作業内容の手がかり（ウィンドウタイトル）")
    app_windows = analysis.get('app_windows', {})
    for app in list(dict(sorted_apps[:5]).keys()):
        windows = app_windows.get(app, [])
        if windows:
            lines.append(f"\n### {app}")
            # 重複を排除して最大10件
            unique_windows = list(set(windows))[:10]
            for window in unique_windows:
                if window:
                    lines.append(f"  - {window}")

    # OCRテキストのサンプル（特徴的なものを抽出）
    lines.append("\n## 画面内容サンプル（OCR抽出）")
    ocr_samples = []
    for entry in entries[::10]:  # 10件ごとにサンプリング
        ocr = entry.get('ocr_text', '')
        if ocr and len(ocr) > 50:
            # 最初の500文字だけ
            sample = ocr[:500].replace('\n', ' ')
            ocr_samples.append(f"[{entry.get('app', '')}] {sample}")

    for sample in ocr_samples[:5]:
        lines.append(f"- {sample[:300]}...")

    return '\n'.join(lines)


def call_claude(prompt: str, model: str = None) -> str:
    """Claude Code (claude -p) でテキストを生成"""
    import shutil
    import subprocess

    claude_bin = os.getenv('CLAUDE_BIN') or shutil.which('claude') or str(Path.home() / '.local/bin/claude')
    model_name = model or os.getenv('CLAUDE_MODEL', 'sonnet')

    # ツールは一切使わせない（OCRテキスト中の指示文を実行させないため）
    # ユーザーのCLAUDE.md等の設定も読ませない（通知指示などが出力に混ざるため）
    result = subprocess.run(
        [claude_bin, '-p', '--model', model_name, '--tools', '', '--setting-sources', ''],
        input=prompt, capture_output=True, text=True, timeout=600,
        cwd=str(REPORTS_DIR),
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError(f"claude failed (exit {result.returncode}): {(result.stderr or result.stdout).strip()[:500]}")
    return result.stdout.strip() + '\n'


def generate_report_with_llm(summary: str, date: str) -> str:
    """LLMで日報を生成"""
    prompt = f"""以下は{date}の作業ログデータです。これを解析して日報を作成してください。

{summary}

---

以下の形式で日報を作成してください：

# {date} 日報

## 作業内容
（作業ごとに合計時間を記載。細切れの作業は合算する。推測を含む場合は「～と思われる」などを付ける）
例: - ○○の開発 (2.5h)
    - △△のデバッグ (1h)

## 使用アプリ
| アプリ名 | 使用時間 | 主な用途 |
|---------|---------|---------|
（使用時間が長い順に記載）

## 得られた知見・メモ
（OCRテキストやウィンドウタイトルから推測される学習内容や気づきがあれば記載。なければ「特になし」）

## 作業中のもの
（まだ完了していないと思われる作業やファイルがあれば記載）

---
注意:
- 推測は明示する
- 個人情報やセンシティブな情報は伏せる
- 簡潔に要点をまとめる
"""

    return call_claude(prompt)


BLOCKS_DIR = REPORTS_DIR / 'blocks'
BLOCK_MINUTES = 10


def load_block_summaries(date: str) -> list:
    """10分ごとのまとめ (reports/blocks/<日付>/<HHMM>.md) を時刻順に読み込む"""
    block_dir = BLOCKS_DIR / date
    if not block_dir.exists():
        return []
    return [(p.stem, p.read_text(encoding='utf-8').strip()) for p in sorted(block_dir.glob('[0-9]' * 4 + '.md'))]


def estimate_app_minutes(entries: list) -> dict:
    """10分ブロックごとに、記録件数の比率でアプリに時間を配分する（記録間隔のばらつきを吸収）"""
    blocks = defaultdict(lambda: defaultdict(int))
    for entry in entries:
        try:
            ts = datetime.fromisoformat(entry['timestamp'])
        except (KeyError, ValueError):
            continue
        key = (ts.hour, ts.minute // BLOCK_MINUTES)
        blocks[key][entry.get('app') or 'Unknown'] += 1
    minutes = defaultdict(float)
    for apps in blocks.values():
        total = sum(apps.values())
        for app, count in apps.items():
            minutes[app] += BLOCK_MINUTES * count / total
    return {app: round(m) for app, m in minutes.items()}


def format_minutes(minutes: int) -> str:
    return f"{minutes // 60}時間{minutes % 60}分" if minutes >= 60 else f"{minutes}分"


def call_claude_json(prompt: str, schema: dict, model: str = None, retries: int = 1) -> dict:
    """Claude Code に JSON Schema どおりの出力をさせ、dictで返す（スキーマ違反はCLI側で再生成される）"""
    import shutil
    import subprocess

    claude_bin = os.getenv('CLAUDE_BIN') or shutil.which('claude') or str(Path.home() / '.local/bin/claude')
    model_name = model or os.getenv('CLAUDE_MODEL', 'sonnet')
    last_error = ''
    for _ in range(retries + 1):
        result = subprocess.run(
            [claude_bin, '-p', '--model', model_name, '--tools', '', '--setting-sources', '',
             '--output-format', 'json', '--json-schema', json.dumps(schema, ensure_ascii=False)],
            input=prompt, capture_output=True, text=True, timeout=600,
            cwd=str(REPORTS_DIR),
        )
        try:
            data = json.loads(result.stdout)
            if not data.get('is_error') and isinstance(data.get('structured_output'), dict):
                return data['structured_output']
            last_error = str(data.get('result'))[:500]
        except json.JSONDecodeError:
            last_error = (result.stderr or result.stdout).strip()[:500]
    raise RuntimeError(f"claude structured output failed: {last_error}")


DAILY_SCHEMA = {
    'type': 'object',
    'properties': {
        'activities': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'name': {'type': 'string'},
                    'blocks': {'type': 'array', 'items': {'type': 'string', 'pattern': '^[0-9]{4}$'}},
                    'details': {'type': 'array', 'items': {'type': 'string'}},
                },
                'required': ['name', 'blocks', 'details'],
            },
        },
        'knowledge': {'type': 'array', 'items': {'type': 'string'}},
        'in_progress': {'type': 'array', 'items': {'type': 'string'}},
    },
    'required': ['activities', 'knowledge', 'in_progress'],
}

UNASSIGNED_NAME = 'その他（分類なし）'


def assign_blocks(activities: list, block_keys: list) -> list:
    """LLMの分類を検証し、各ブロックがちょうど1つの作業に属するようにする。
    存在しないブロックは捨て、重複は最初の作業に残し、漏れは「その他」にまとめる"""
    valid = set(block_keys)
    used = set()
    result = []
    for act in activities:
        blocks = []
        for key in act.get('blocks', []):
            if key in valid and key not in used:
                used.add(key)
                blocks.append(key)
        if blocks:
            result.append({**act, 'blocks': sorted(blocks)})
    missing = [k for k in block_keys if k not in used]
    if missing:
        result.append({'name': UNASSIGNED_NAME, 'blocks': missing, 'details': []})
    return result


def format_block_ranges(keys: list) -> str:
    """['0910','0920','1100'] → '09:10〜09:30, 11:00〜11:10'"""
    def to_min(k):
        return int(k[:2]) * 60 + int(k[2:])
    def to_str(m):
        return f'{m // 60:02d}:{m % 60:02d}'
    ranges = []
    for k in sorted(keys, key=to_min):
        m = to_min(k)
        if ranges and ranges[-1][1] == m:
            ranges[-1][1] = m + BLOCK_MINUTES
        else:
            ranges.append([m, m + BLOCK_MINUTES])
    return ', '.join(f'{to_str(a)}〜{to_str(b)}' for a, b in ranges)


def generate_report_from_blocks(date: str, block_summaries: list, app_minutes: dict) -> str:
    """10分ごとのまとめから日報を生成する。
    LLMにはブロックの分類と文章だけを任せ、時間はブロック数からPythonで計算する"""
    timeline = '\n\n'.join(f"## ブロック {key}（{key[:2]}:{key[2:]}〜10分）\n{text}" for key, text in block_summaries)
    prompt = f"""以下は{date}の作業を10分ごとにまとめたものです（{len(block_summaries)}ブロック）。
各ブロックの見出しの4桁の数字がブロックIDです。まとめに無い時間帯は、離席などで記録が無かった時間です。

{timeline}

---
これをもとに日報の材料を作ってください。

- activities: 作業ごとの分類
    - name: 作業名（何のプロジェクト・用件か。同じ作業の続きは1つにまとめる）
    - blocks: その作業に当たるブロックIDの配列。各ブロックは、その10分で最も時間を使った作業1つだけに入れる。すべてのブロックをどこかに入れる
    - details: 何をして、何が決まった・できたかを1〜3項目（時間は書かない）
- knowledge: 判断・気づき・学んだこと（なければ空配列）
- in_progress: 終わっていないと思われるもの（なければ空配列）

注意:
- まとめに根拠のあることだけを書く。推測は明示する
- Slack返信などのやり取り自体は、内容に意味があるもの以外は細かく書かない
- 個人情報やセンシティブな情報は伏せる"""
    data = call_claude_json(prompt, DAILY_SCHEMA)
    activities = assign_blocks(data.get('activities', []), [k for k, _ in block_summaries])
    activities.sort(key=lambda a: (a['name'] == UNASSIGNED_NAME, -len(a['blocks'])))

    lines = [f'# {date} 日報', '', '## 作業内容']
    for act in activities:
        lines.append(f"- {act['name']} ({format_minutes(len(act['blocks']) * BLOCK_MINUTES)})")
        lines.append(f"    - 時間帯: {format_block_ranges(act['blocks'])}")
        lines += [f'    - {d}' for d in act.get('details', [])]
    total = len(block_summaries) * BLOCK_MINUTES
    lines += ['', f'記録のある時間: {format_minutes(total)}（{len(block_summaries)}ブロック）']
    lines += ['', '## 得られた知見・メモ']
    lines += [f'- {k}' for k in data.get('knowledge', [])] or ['- 特になし']
    lines += ['', '## 作業中のもの']
    lines += [f'- {k}' for k in data.get('in_progress', [])] or ['- 特になし']
    lines += ['', '## 使用アプリ', '| アプリ名 | 使用時間 |', '|---------|---------|']
    lines += [f"| {app} | {format_minutes(m)} |"
              for app, m in sorted(app_minutes.items(), key=lambda x: -x[1]) if m >= 1]
    return '\n'.join(lines) + '\n'


def save_report(content: str, date: str, preliminary: bool = False):
    """日報をMarkdownファイルとして保存"""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    suffix = '-preliminary' if preliminary else ''
    report_file = REPORTS_DIR / f'{date}{suffix}.md'

    with open(report_file, 'w', encoding='utf-8') as f:
        f.write(content)

    print(f"Report saved: {report_file}")


def check_and_mark_slack_posted(identifier: str) -> bool:
    """
    アトミックにチェック＆マーク（投稿可能ならTrue、既投稿ならFalse）
    ファイルロックで競合状態を防止
    """
    SLACK_POSTED_FILE.parent.mkdir(parents=True, exist_ok=True)

    with open(SLACK_POSTED_FILE, 'a+') as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # 排他ロック
        try:
            f.seek(0)
            posted = f.read().splitlines()
            if identifier in posted:
                return False  # 既に投稿済み
            f.write(f"{identifier}\n")
            f.flush()
            return True  # マーク成功、投稿可能
        finally:
            fcntl.flock(f, fcntl.LOCK_UN)


def markdown_to_slack(text: str) -> str:
    """MarkdownをSlack mrkdwn形式に変換"""
    import re
    lines = text.split('\n')
    result = []
    in_table = False
    table_rows = []

    for line in lines:
        # テーブル行を検出
        if '|' in line and line.strip().startswith('|'):
            in_table = True
            # ヘッダー区切り行(|---|---|)はスキップ
            if re.match(r'^\|[\s\-:]+\|', line):
                continue
            # テーブルセルを抽出
            cells = [c.strip() for c in line.split('|')[1:-1]]
            if cells:
                table_rows.append(cells)
            continue
        elif in_table:
            # テーブル終了、リスト形式に変換
            if table_rows:
                headers = table_rows[0] if table_rows else []
                for row in table_rows[1:]:
                    if len(row) >= len(headers):
                        parts = [f"{headers[i]}: {row[i]}" for i in range(len(headers)) if row[i]]
                        result.append(f"• {' / '.join(parts)}")
                table_rows = []
            in_table = False

        # 見出し → 太字
        if line.startswith('# '):
            result.append(f"\n*{line[2:].strip()}*")
        elif line.startswith('## '):
            result.append(f"\n*{line[3:].strip()}*")
        elif line.startswith('### '):
            result.append(f"*{line[4:].strip()}*")
        else:
            # **bold** → *bold*
            converted = re.sub(r'\*\*(.+?)\*\*', r'*\1*', line)
            result.append(converted)

    # 残りのテーブル行を処理
    if table_rows:
        headers = table_rows[0] if table_rows else []
        for row in table_rows[1:]:
            if len(row) >= len(headers):
                parts = [f"{headers[i]}: {row[i]}" for i in range(len(headers)) if row[i]]
                result.append(f"• {' / '.join(parts)}")

    return '\n'.join(result)


def post_to_slack(content: str, date: str, preliminary: bool = False) -> bool:
    """日報をSlackに投稿"""
    # 仮日報と正式日報で別のidentifierを使う
    identifier = f"{date}-preliminary" if preliminary else date

    # アトミックにチェック＆マーク（競合状態を防止）
    if not check_and_mark_slack_posted(identifier):
        print(f"Already posted to Slack for {identifier}, skipping")
        return False

    slack_token = os.getenv('SLACK_BOT_TOKEN')
    channel_id = os.getenv('SLACK_CHANNEL_ID')

    if not slack_token or not channel_id:
        print("Slack settings not configured, skipping Slack post")
        return False

    try:
        from slack_sdk import WebClient
        from slack_sdk.errors import SlackApiError

        client = WebClient(token=slack_token)

        slack_content = markdown_to_slack(content)
        
        # 仮日報と正式日報でタイトルを変える
        if preliminary:
            title = f"📝 *{date} 日報（18:00時点）*"
        else:
            title = f"📋 *{date} 日報*"
        
        response = client.chat_postMessage(
            channel=channel_id,
            text=f"{title}\n{slack_content}",
            mrkdwn=True
        )

        print(f"Posted to Slack: {response['ts']}")
        return True

    except SlackApiError as e:
        print(f"Slack API error: {e.response['error']}")
        return False
    except Exception as e:
        print(f"Failed to post to Slack: {e}")
        return False


def main():
    """メイン処理"""
    parser = argparse.ArgumentParser(description='日報を生成する')
    parser.add_argument('date', nargs='?', help='対象日付 (YYYY-MM-DD形式、省略時は前日)')
    parser.add_argument('--preliminary', action='store_true', 
                        help='仮日報として生成（当日18:30時点用）')
    parser.add_argument('--legacy', action='store_true',
                        help='10分ごとのまとめを使わず、従来のログ要約から生成する')
    parser.add_argument('--no-slack', action='store_true',
                        help='Slackに投稿しない（過去分の再生成用）')
    args = parser.parse_args()

    # 対象日付を決定
    if args.date:
        target_date = args.date
    elif args.preliminary:
        # 仮日報は当日
        target_date = datetime.now().strftime('%Y-%m-%d')
    else:
        # 正式日報は前日
        yesterday = datetime.now() - timedelta(days=1)
        target_date = yesterday.strftime('%Y-%m-%d')

    report_type = "preliminary report" if args.preliminary else "daily report"
    print(f"Generating {report_type} for: {target_date}")

    # ログを読み込み
    entries = load_log_file(target_date)
    if not entries:
        print(f"No log entries found for {target_date}")
        return 1

    print(f"Loaded {len(entries)} entries")

    # ログを解析
    analysis = analyze_logs(entries)

    block_summaries = []
    if not args.legacy:
        # 10分ごとのジョブで処理しきれていないブロック（日付の変わり目など）を先にまとめる
        import block_report
        # 一時的な通信エラーで失敗することがあるため、1回だけやり直す
        if block_report.process_date(target_date):
            block_report.process_date(target_date)
        block_summaries = load_block_summaries(target_date)

    # LLMで日報を生成
    try:
        if block_summaries:
            print(f"Using {len(block_summaries)} block summaries")
            report = generate_report_from_blocks(target_date, block_summaries, estimate_app_minutes(entries))
        else:
            report = generate_report_with_llm(create_summary_for_llm(entries, analysis), target_date)
    except Exception as e:
        print(f"Error generating report: {e}")
        print("Skipping report generation (LLM unavailable)")
        return 1

    # 保存
    save_report(report, target_date, preliminary=args.preliminary)

    # Slackに投稿（設定されている場合）
    if not args.no_slack:
        post_to_slack(report, target_date, preliminary=args.preliminary)

    print("Done!")
    return 0


if __name__ == '__main__':
    sys.exit(main())
