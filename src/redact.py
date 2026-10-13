"""
worklog - 外部LLMへ送る前の伏せ字処理
1. 詳細を送らないアプリ（WhatsApp等）はウィンドウタイトル・OCRを空にし、利用時間だけ残す
2. 形式が決まっている個人情報を正規表現で伏せる
"""

import re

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
