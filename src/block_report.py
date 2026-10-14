#!/usr/bin/env python3
"""
worklog - 10分ごとの作業まとめを生成するスクリプト
10分ぶんのログ（アプリ・ウィンドウタイトル・OCR）を伏せ字処理してLLMに渡し、
reports/blocks/<日付>/<HHMM>.md に保存する。日報はこのまとめから作る。
"""

import argparse
import sys
from collections import OrderedDict
from datetime import datetime, timedelta

import daily_report as dr
import redact

BLOCKS_DIR = dr.REPORTS_DIR / 'blocks'
BLOCK_MINUTES = 10
BLOCK_MODEL = 'haiku'


def block_key(timestamp: str) -> str:
    """'2026-09-04T10:37:12' → '1030'"""
    ts = datetime.fromisoformat(timestamp)
    minute = ts.minute - ts.minute % BLOCK_MINUTES
    return f'{ts.hour:02d}{minute:02d}'


def group_blocks(entries: list) -> 'OrderedDict[str, list]':
    blocks = OrderedDict()
    for entry in entries:
        try:
            blocks.setdefault(block_key(entry['timestamp']), []).append(entry)
        except (KeyError, ValueError):
            continue
    return blocks


def build_block_text(entries: list) -> str:
    """1ブロックぶんのログを、ブロック内で重複した行を除いてテキストにする"""
    seen = set()
    lines = []
    for entry in redact.hide_app_details(entries):
        time = entry['timestamp'][11:16]
        app = entry.get('app') or 'Unknown'
        title = entry.get('window_title') or ''
        lines.append(f'### {time} {app}' + (f' | {title}' if title else ''))
        if app in redact.DETAIL_HIDDEN_APPS or not (entry.get('ocr_text') or title):
            lines.append('（内容は記録対象外）')
            continue
        new_lines = []
        for line in (entry.get('ocr_text') or '').split('\n'):
            line = line.strip()
            if len(line) >= 2 and line not in seen:
                seen.add(line)
                new_lines.append(line)
        lines.append(' / '.join(new_lines) if new_lines else '（前の画面と同じ）')
    return '\n'.join(lines)


def build_prompt(date: str, key: str, text: str) -> str:
    start = f'{key[:2]}:{key[2:]}'
    end_dt = datetime.strptime(key, '%H%M') + timedelta(minutes=BLOCK_MINUTES)
    return f"""以下は {date} {start}〜{end_dt.strftime('%H:%M')} の10分間の作業ログです。
1分ごとに、アクティブなアプリ名・ウィンドウタイトルと、画面のOCRテキスト（同じ10分内で既に出た行は省略）が並んでいます。
OCRには誤認識やUIの文字（メニュー・ブックマーク・広告）が混ざります。[伏字] は個人情報を伏せた箇所です。

{text}

---
この10分間に何をしていたかを、次の形式でまとめてください。

- **主な作業**: 1〜2行（何のプロジェクト・資料・相手に対して、何をしていたか）
- **具体的な内容**: 扱っていたファイル名・ページ名・話題・判断などを箇条書きで最大5つ
- **アプリ**: 使っていたアプリと分数（例: Code 7分, Slack 3分）

注意:
- ログに根拠のあることだけを書く。推測は「〜と思われる」と明示する
- ブックマークバー・タブの見出し・広告などは、開いていただけなら作業とみなさない
- [伏字] の中身を推測しない
- 前置きや見出しは付けず、上の3項目だけを出力する"""


def process_block(date: str, key: str, entries: list, dry_run: bool) -> str:
    out_dir = BLOCKS_DIR / date
    out_dir.mkdir(parents=True, exist_ok=True)
    text = build_block_text(entries)
    text = redact.redact_regex(text)
    (out_dir / f'{key}.sent.txt').write_text(text, encoding='utf-8')
    if dry_run:
        return 'dry-run'
    prompt = build_prompt(date, key, text)
    for _ in range(2):
        summary = dr.call_claude(prompt, model=BLOCK_MODEL)
        if '主な作業' in summary:
            break
    else:
        raise RuntimeError('指定の形式でない出力が返った')
    (out_dir / f'{key}.md').write_text(summary, encoding='utf-8')
    return 'done'


def process_date(date: str, only: list = None, dry_run: bool = False) -> int:
    """指定日の未処理ブロックをまとめる。失敗したブロック数を返す。
    10分ごとのジョブと日報生成が同時に走らないようロックを取る"""
    import fcntl

    lock_path = dr.PROJECT_ROOT / 'tmp' / f'block_report.{date}.lock'
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, 'w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        blocks = group_blocks(dr.load_log_file(date))
        if only:
            targets = [k for k in only if k in blocks]
        else:
            targets = [k for k in blocks if not (BLOCKS_DIR / date / f'{k}.md').exists()]
        # 進行中のブロックは完了するまで処理しない
        if date == datetime.now().strftime('%Y-%m-%d'):
            current = block_key(datetime.now().isoformat())
            targets = [k for k in targets if k != current]

        print(f'{date}: {len(targets)} blocks to process')
        failed = 0
        for key in targets:
            try:
                result = process_block(date, key, blocks[key], dry_run)
                print(f'  {key}: {result}')
            except Exception as e:
                failed += 1
                print(f'  {key}: error {e}')
        return failed


def main():
    parser = argparse.ArgumentParser(description='10分ごとの作業まとめを生成する')
    parser.add_argument('date', nargs='?', help='対象日付 (YYYY-MM-DD、省略時は今日)')
    parser.add_argument('--blocks', help='対象ブロック (例: 1030,1040)。省略時は未処理の全ブロック')
    parser.add_argument('--dry-run', action='store_true',
                        help='LLMに送らず、送る予定のテキスト(.sent.txt)だけ書き出す')
    args = parser.parse_args()

    date = args.date or datetime.now().strftime('%Y-%m-%d')
    only = args.blocks.split(',') if args.blocks else None
    return 1 if process_date(date, only, args.dry_run) else 0


if __name__ == '__main__':
    sys.exit(main())
