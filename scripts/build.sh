#!/bin/bash
# worklog ビルドスクリプト

set -e

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_DIR="$(dirname "$SCRIPT_DIR")"
VENV_DIR="$PROJECT_DIR/.venv"

cd "$PROJECT_DIR"

echo "=== worklog ビルド ==="
echo ""

# 1. venv作成・有効化
if [ ! -d "$VENV_DIR" ]; then
    echo "venv を作成中..."
    python3 -m venv "$VENV_DIR"
fi

echo "venv を有効化中..."
source "$VENV_DIR/bin/activate"

echo "依存関係をインストール中..."
pip install -q --upgrade pip
pip install -q -r requirements.txt
pip install -q pyinstaller

# 2. ビルドディレクトリ準備
echo "ビルドディレクトリを準備中..."
mkdir -p dist build

# 画面収録の権限が要るのは worklog と ocr_tool だけ。
# 再ビルドすると権限の再許可を求められることがあるため、
# 引数 reports のときは日報・週報・まとめのバイナリだけを作り直す
if [ "$1" != "reports" ]; then
# 3. Swiftバイナリをビルド
echo "ocr_tool をビルド中..."
swiftc -O -o dist/ocr_tool src/ocr_tool.swift

# 4. Pythonバイナリをビルド
echo "worklog をビルド中..."
pyinstaller -y --onefile --name worklog --distpath dist --workpath build --specpath build --paths src --hidden-import window_info --hidden-import redact src/main.py
fi

echo "worklog-daily をビルド中..."
pyinstaller -y --onefile --name worklog-daily --distpath dist --workpath build --specpath build --paths src --hidden-import block_report src/daily_report.py

echo "worklog-block をビルド中..."
pyinstaller -y --onefile --name worklog-block --distpath dist --workpath build --specpath build --paths src src/block_report.py

if [ "$1" != "reports" ]; then
echo "worklog-menubar をビルド中..."
pyinstaller -y --onefile --windowed --name worklog-menubar --distpath dist --workpath build --specpath build src/menubar_app.py
fi

echo "worklog-weekly をビルド中..."
pyinstaller -y --onefile --name worklog-weekly --distpath dist --workpath build --specpath build --paths src --hidden-import block_report src/weekly_report.py

# 5. コード署名（画面収録権限維持のため）
# adhoc署名(-)だとビルドごとに識別子が変わり権限が外れるため、
# キーチェーンの自己署名証明書で署名する（無ければadhocにフォールバック）
SIGN_IDENTITY="${WORKLOG_SIGN_IDENTITY:-worklog-codesign}"
if security find-identity -p codesigning | grep -q "\"$SIGN_IDENTITY\""; then
    echo "コード署名中（$SIGN_IDENTITY）..."
else
    echo "警告: 証明書 $SIGN_IDENTITY が見つからないためadhoc署名します（再ビルドのたびに権限の再許可が必要）"
    SIGN_IDENTITY="-"
fi
if [ "$1" != "reports" ]; then
codesign --force --sign "$SIGN_IDENTITY" --identifier "com.user.worklog" dist/worklog
codesign --force --sign "$SIGN_IDENTITY" --identifier "com.user.worklog.ocr" dist/ocr_tool
echo ""
echo "注意: 画面収録の許可を求められたら許可してください（logs/worklog.log で記録の再開を確認）"
fi

echo ""
echo "=== ビルド完了 ==="
echo ""
echo "生成されたバイナリ:"
ls -la dist/
