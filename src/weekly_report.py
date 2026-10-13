#!/usr/bin/env python3
"""
worklog - 週報生成スクリプト
金曜18時に実行され、月〜金の日報（10分ごとのまとめから作ったもの）から週報を生成する
"""

import os
import sys
import json
import fcntl
import re
from datetime import datetime, timedelta
from pathlib import Path
from collections import defaultdict

from dotenv import load_dotenv

import block_report
import daily_report as dr


def get_project_root() -> Path:
    """プロジェクトルートを取得（バイナリ/スクリプト両対応）"""
    if 'WORKLOG_ROOT' in os.environ:
        return Path(os.environ['WORKLOG_ROOT'])
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).parent.parent
    return Path(__file__).parent.parent


PROJECT_ROOT = get_project_root()
sys.path.insert(0, str(PROJECT_ROOT))

load_dotenv(PROJECT_ROOT / '.env')

LOGS_DIR = PROJECT_ROOT / 'logs'
REPORTS_DIR = PROJECT_ROOT / 'reports'
SLACK_POSTED_FILE = REPORTS_DIR / '.slack_posted'


def get_week_dates(target_date: datetime) -> list:
    """対象日を含む週の月〜金の日付リストを取得"""
    # 月曜日を基準に計算
    weekday = target_date.weekday()
    monday = target_date - timedelta(days=weekday)

    dates = []
    for i in range(5):  # 月〜金
        date = monday + timedelta(days=i)
        dates.append(date.strftime('%Y-%m-%d'))
    return dates


def get_week_number(target_date: datetime) -> str:
    """ISO週番号を取得 (例: 2026-W01)"""
    iso_cal = target_date.isocalendar()
    return f"{iso_cal[0]}-W{iso_cal[1]:02d}"


ACTIVITY_LINE = re.compile(r'^- (.+) \((?:(\d+)時間)?(\d+)分\)$')


def parse_daily_activities(report: str) -> list:
    """日報（block方式）の「作業内容」から作業名・時間・詳細を取り出す。
    日報はPythonで整形しているので形式は固定されている"""
    if '## 作業内容' not in report:
        return []
    section = report.split('## 作業内容', 1)[1].split('\n## ', 1)[0]
    activities = []
    for line in section.split('\n'):
        m = ACTIVITY_LINE.match(line)
        if m:
            activities.append({'name': m.group(1),
                               'minutes': int(m.group(2) or 0) * 60 + int(m.group(3)),
                               'details': []})
        elif activities and line.startswith('    - ') and not line.startswith('    - 時間帯:'):
            activities[-1]['details'].append(line[6:])
    return activities


def load_daily_report(date: str) -> str:
    """その日の日報を返す。block方式の日報が無ければ（金曜当日など）その場で作る（保存はしない）"""
    path = REPORTS_DIR / f'{date}.md'
    if path.exists() and '記録のある時間' in path.read_text(encoding='utf-8'):
        return path.read_text(encoding='utf-8')
    entries = dr.load_log_file(date)
    if not entries:
        return ''
    if block_report.process_date(date):
        block_report.process_date(date)
    summaries = dr.load_block_summaries(date)
    if not summaries:
        return ''
    return dr.generate_report_from_blocks(date, summaries, dr.estimate_app_minutes(entries))


def section_text(report: str, heading: str) -> str:
    if f'## {heading}' not in report:
        return ''
    return report.split(f'## {heading}', 1)[1].split('\n## ', 1)[0].strip()


WEEKLY_SCHEMA = {
    'type': 'object',
    'properties': {
        'themes': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {
                    'name': {'type': 'string'},
                    'items': {'type': 'array', 'items': {'type': 'string'}},
                    'summary': {'type': 'array', 'items': {'type': 'string'}},
                },
                'required': ['name', 'items', 'summary'],
            },
        },
        'daily_overview': {
            'type': 'array',
            'items': {
                'type': 'object',
                'properties': {'date': {'type': 'string'}, 'text': {'type': 'string'}},
                'required': ['date', 'text'],
            },
        },
        'learnings': {'type': 'array', 'items': {'type': 'string'}},
        'reflection': {'type': 'array', 'items': {'type': 'string'}},
        'next_week': {'type': 'array', 'items': {'type': 'string'}},
    },
    'required': ['themes', 'daily_overview', 'learnings', 'reflection', 'next_week'],
}

UNASSIGNED_NAME = 'その他（分類なし）'


def generate_weekly_report(week_number: str, dates: list, dailies: dict, app_minutes: dict) -> str:
    """日報から週報を作る。LLMには作業のテーマ分けと文章だけを任せ、時間はPythonで合計する"""
    items = {}
    blocks = []
    for date in dates:
        report = dailies.get(date)
        if not report:
            continue
        lines = [f'## {date}']
        for i, act in enumerate(parse_daily_activities(report), 1):
            item_id = f'{date[5:]}#{i}'
            items[item_id] = act
            lines.append(f"- [{item_id}] {act['name']} ({dr.format_minutes(act['minutes'])})")
            lines += [f'    - {d}' for d in act['details']]
        for heading in ('得られた知見・メモ', '作業中のもの'):
            text = section_text(report, heading)
            if text:
                lines += [f'### {heading}', text]
        blocks.append('\n'.join(lines))

    date_range = f"{dates[0]} 〜 {dates[-1]}"
    prompt = f"""以下は{date_range}の日報です。各作業の先頭の [ ] 内が作業IDです。

{chr(10).join(blocks)}

---
これをもとに週報の材料を作ってください。

- themes: 週を通した作業テーマ（プロジェクト・用件単位）
    - name: テーマ名
    - items: そのテーマに当たる作業IDの配列。各作業IDは1つのテーマだけに入れる。すべての作業IDをどこかに入れる
    - summary: 今週何を進め、何が決まった・できたかを1〜4項目（時間は書かない）
- daily_overview: 日ごとの主な作業を1〜2文で（date は YYYY-MM-DD）
- learnings: 今週の判断・気づき・学んだこと
- reflection: 振り返り（良かった点・改善点）
- next_week: 作業中のもの・来週やるべきこと

注意:
- 日報に根拠のあることだけを書く。推測は明示する
- 個人情報やセンシティブな情報は伏せる"""
    data = dr.call_claude_json(prompt, WEEKLY_SCHEMA)

    used = set()
    themes = []
    for theme in data.get('themes', []):
        ids = [i for i in theme.get('items', []) if i in items and i not in used]
        used.update(ids)
        if ids:
            themes.append({**theme, 'minutes': sum(items[i]['minutes'] for i in ids)})
    missing = [i for i in items if i not in used]
    if missing:
        themes.append({'name': UNASSIGNED_NAME, 'summary': [items[i]['name'] for i in missing],
                       'minutes': sum(items[i]['minutes'] for i in missing)})
    themes.sort(key=lambda t: (t['name'] == UNASSIGNED_NAME, -t['minutes']))

    total = sum(a['minutes'] for a in items.values())
    lines = [f'# {week_number} 週報（{date_range}）', '', '## 今週の作業サマリー']
    for theme in themes:
        lines.append(f"- {theme['name']} ({dr.format_minutes(theme['minutes'])})")
        lines += [f'    - {x}' for x in theme.get('summary', [])]
    lines += ['', f'記録のある時間: {dr.format_minutes(total)}（{len(dailies)}日分の日報から集計）']
    lines += ['', '## 使用アプリ（週間）', '| アプリ名 | 使用時間 |', '|---------|---------|']
    lines += [f'| {app} | {dr.format_minutes(round(m))} |'
              for app, m in sorted(app_minutes.items(), key=lambda x: -x[1])[:10] if m >= 1]
    lines += ['', '## 日別の活動概要']
    lines += [f"- {d.get('date', '')}: {d.get('text', '')}" for d in data.get('daily_overview', [])]
    for heading, key in (('学習・調査メモ', 'learnings'), ('振り返り', 'reflection'), ('来週の準備事項', 'next_week')):
        lines += ['', f'## {heading}']
        lines += [f'- {x}' for x in data.get(key, [])] or ['- 特になし']
    return '\n'.join(lines) + '\n'


def save_report(content: str, week_number: str):
    """週報をMarkdownファイルとして保存"""
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    report_file = REPORTS_DIR / f'{week_number}.md'

    with open(report_file, 'w', encoding='utf-8') as f:
        f.write(content)

    print(f"Report saved: {report_file}")


def markdown_to_slack(text: str) -> str:
    """MarkdownをSlack mrkdwn形式に変換"""
    import re
    lines = text.split('\n')
    result = []
    in_table = False
    table_rows = []

    for line in lines:
        if '|' in line and line.strip().startswith('|'):
            in_table = True
            if re.match(r'^\|[\s\-:]+\|', line):
                continue
            cells = [c.strip() for c in line.split('|')[1:-1]]
            if cells:
                table_rows.append(cells)
            continue
        elif in_table:
            if table_rows:
                headers = table_rows[0] if table_rows else []
                for row in table_rows[1:]:
                    if len(row) >= len(headers):
                        parts = [f"{headers[i]}: {row[i]}" for i in range(len(headers)) if row[i]]
                        result.append(f"• {' / '.join(parts)}")
                table_rows = []
            in_table = False

        if line.startswith('# '):
            result.append(f"\n*{line[2:].strip()}*")
        elif line.startswith('## '):
            result.append(f"\n*{line[3:].strip()}*")
        elif line.startswith('### '):
            result.append(f"*{line[4:].strip()}*")
        else:
            converted = re.sub(r'\*\*(.+?)\*\*', r'*\1*', line)
            result.append(converted)

    if table_rows:
        headers = table_rows[0] if table_rows else []
        for row in table_rows[1:]:
            if len(row) >= len(headers):
                parts = [f"{headers[i]}: {row[i]}" for i in range(len(headers)) if row[i]]
                result.append(f"• {' / '.join(parts)}")

    return '\n'.join(result)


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


def post_to_slack(content: str, week_number: str) -> bool:
    """週報をSlackに投稿"""
    # アトミックにチェック＆マーク（競合状態を防止）
    if not check_and_mark_slack_posted(week_number):
        print(f"Already posted to Slack for {week_number}, skipping")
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
        response = client.chat_postMessage(
            channel=channel_id,
            text=f"📊 *{week_number} 週報*\n{slack_content}",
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
    # 対象日を取得（引数で指定も可能、デフォルトは今日）
    args = [a for a in sys.argv[1:] if a != '--no-slack']
    no_slack = '--no-slack' in sys.argv[1:]
    if args:
        target_date = datetime.strptime(args[0], '%Y-%m-%d')
    else:
        target_date = datetime.now()

    week_number = get_week_number(target_date)
    dates = get_week_dates(target_date)

    print(f"Generating weekly report for: {week_number}")
    print(f"Date range: {dates[0]} to {dates[-1]}")

    # 日報を読み込み（無い日はその場で作る）
    dailies = {}
    app_minutes = defaultdict(float)
    for date in dates:
        report = load_daily_report(date)
        if report:
            dailies[date] = report
            for app, m in dr.estimate_app_minutes(dr.load_log_file(date)).items():
                app_minutes[app] += m
    if not dailies:
        print(f"No daily reports for week {week_number}")
        return 1
    print(f"Loaded daily reports for {len(dailies)} days")

    try:
        report = generate_weekly_report(week_number, dates, dailies, app_minutes)
    except Exception as e:
        print(f"Error generating report: {e}")
        return 1

    # 保存
    save_report(report, week_number)

    # Slackに投稿
    if not no_slack:
        post_to_slack(report, week_number)

    print("Done!")
    return 0


if __name__ == '__main__':
    sys.exit(main())
