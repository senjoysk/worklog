"""
worklog - 外部LLMへ送る前の伏せ字処理
1. 詳細を送らないアプリ（WhatsApp等）はウィンドウタイトル・OCRを空にし、利用時間だけ残す
2. 形式が決まっている個人情報を正規表現で伏せる
3. 住所などをローカルLLM（Ollama）で見つけ、Python側で伏せる
"""

import json
import os
import re
import urllib.request

# 利用時間だけ残し、内容は送らないアプリ
DETAIL_HIDDEN_APPS = {'WhatsApp'}

REGEX_RULES = [
    # URLのクエリ・フラグメント（検索語やトークンが入る）
    (re.compile(r'(https?://[^\s?#]+|(?<![\w.])[\w-]+(?:\.[\w-]+)+/[^\s?#]*)[?#][^\s]*'), r'\1?[伏字]'),
    (re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+'), '[伏字]'),
    (re.compile(r'(?<!\d)(?:\d[ -]?){13,16}(?!\d)'), '[伏字]'),
    (re.compile(r'(?<!\d)(?:\+?\d{1,3}[ -]?)?0\d{1,4}[ -]\d{1,4}[ -]\d{3,4}(?!\d)'), '[伏字]'),
    (re.compile(r'(?<!\d)0[789]0-?\d{4}-?\d{4}(?!\d)'), '[伏字]'),
    (re.compile(r'(?<!\d)\+91[ -]?\d{5}[ -]?\d{5}(?!\d)'), '[伏字]'),
    (re.compile(r'(?:〒|◎)\s?\d{3}-?\d{4}'), '[伏字]'),
    (re.compile(r'(?<![\d-])\d{3}-\d{4}(?![\d-])'), '[伏字]'),
    # 日本の住所（市区町村名の後ろの番地: 梅田1-2-3、渋谷2丁目21-1 など）
    (re.compile(r'[一-龥ぁ-んァ-ヶ]{1,10}?[区市町村郡][一-龥ぁ-んァ-ヶ]{0,12}?\d+丁目(?:\d+(?:[-−]\d+)*)?'), '[伏字]'),
    (re.compile(r'[一-龥ぁ-んァ-ヶ]{1,10}?[区市町村郡][一-龥ぁ-んァ-ヶ]{0,12}?\d+[-−]\d+(?:[-−]\d+)?'), '[伏字]'),
    # パスワード・認証コードの値
    (re.compile(r'(?i)((?:password|passcode|パスワード|暗証番号|verification code is|認証コード)\s*[:：]?\s*)\S+'), r'\1[伏字]'),
    # インドの住所の番地部分（Flat 1204 / Plot No. 17 / House No 5 など）
    (re.compile(r'(?i)\b(?:flat|plot|house|h\.|door|shop|unit)\s*(?:no\.?)?\s*\d+[A-Z]?\b'), '[伏字]'),
    # インドの Aadhaar（4桁×3）と PIN コード（州・都市名の後ろの6桁）
    (re.compile(r'(?<!\d)\d{4} \d{4} \d{4}(?!\d)'), '[伏字]'),
    (re.compile(r'(?<=[A-Za-z,] )[1-8]\d{5}(?!\d)'), '[伏字]'),
]

# LLMが誤って挙げやすいが伏せる必要のないもの（作業日付など）
LLM_ALLOW = [
    re.compile(r'^20\d{2}[-/年.]\d{1,2}[-/月.]\d{1,2}日?$'),
]

LLM_TARGETS = """- 住所（番地・建物名・部屋番号を含むもの。都市名・国名だけなら伏せない）
- パスポート番号、マイナンバー、口座番号、保険証券番号、会員番号などの個人を特定できる番号
- 生年月日
- パスワード、認証コード、APIキー、トークン"""


def hide_app_details(entries: list) -> list:
    """詳細を送らないアプリの内容を空にする（件数＝利用時間は残す）"""
    result = []
    for entry in entries:
        if entry.get('app') in DETAIL_HIDDEN_APPS:
            entry = {**entry, 'window_title': '', 'ocr_text': ''}
        result.append(entry)
    return result


def redact_regex(text: str) -> str:
    for pattern, repl in REGEX_RULES:
        text = pattern.sub(repl, text)
    return text


def find_sensitive_with_llm(text: str) -> list:
    """ローカルLLMに伏せるべき文字列を列挙させる（置換はPython側で行う）"""
    host = os.getenv('OLLAMA_HOST', 'http://localhost:11434')
    model_name = os.getenv('REDACT_MODEL', 'gemma3:12b')
    prompt = f"""次のテキストから、以下に当たる文字列を探し、テキスト中の表記どおりに抜き出してください。
該当がなければ空の配列を返してください。人名・会社名・サービス名・プロジェクト名は抜き出さないでください。

対象:
{LLM_TARGETS}

テキスト:
{text}"""
    body = json.dumps({
        'model': model_name,
        'messages': [{'role': 'user', 'content': prompt}],
        'stream': False,
        'think': False,
        'format': {'type': 'object',
                   'properties': {'items': {'type': 'array', 'items': {'type': 'string'}}},
                   'required': ['items']},
        'options': {'num_ctx': 16384, 'temperature': 0},
    }).encode('utf-8')
    req = urllib.request.Request(f'{host}/api/chat', data=body,
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=1800) as res:
        content = json.loads(res.read())['message']['content']
    items = json.loads(content).get('items', [])
    # 短すぎる文字列は誤置換が多いので除外
    items = [s for s in items if isinstance(s, str) and len(s.strip()) >= 4]
    return [s for s in items if not any(p.match(s.strip()) for p in LLM_ALLOW)]


def redact_with_llm(text: str, chunk_lines: int = 60) -> tuple:
    """ローカルLLMで見つけた文字列を伏せる。(伏せ字後テキスト, 伏せた文字列) を返す"""
    lines = text.split('\n')
    found = []
    for i in range(0, len(lines), chunk_lines):
        found += find_sensitive_with_llm('\n'.join(lines[i:i + chunk_lines]))
    found = sorted(set(found), key=len, reverse=True)
    for s in found:
        text = text.replace(s, '[伏字]')
    return text, found


def redact(text: str) -> tuple:
    """正規表現→ローカルLLMの順に伏せる"""
    text = redact_regex(text)
    return redact_with_llm(text)
