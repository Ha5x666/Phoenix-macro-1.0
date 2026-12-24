#!/usr/bin/env bash
# Phoenix Macro launcher for macOS/Linux (source checkout).
set -u

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)" || exit 1
cd "$SCRIPT_DIR" || exit 1
LOG_DIR="$SCRIPT_DIR/logs"
mkdir -p "$LOG_DIR" 2>/dev/null || true
BOOT_LOG="$LOG_DIR/bootstrap.log"
VENV="$SCRIPT_DIR/.venv"
PY="$VENV/bin/python"

python_ok() {
    "$1" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 12) else 1)' >/dev/null 2>&1
}

if [ ! -x "$PY" ]; then
    BASE=""
    for candidate in python3.12 python3.13 python3; do
        if command -v "$candidate" >/dev/null 2>&1 && python_ok "$candidate"; then
            BASE="$candidate"
            break
        fi
    done
    if [ -z "$BASE" ]; then
        echo "[ОШИБКА] Не найден Python 3.12+."
        echo "Установите Python 3.12 с https://www.python.org/downloads/ (macOS) или через пакетный менеджер (Linux)."
        exit 1
    fi
    echo "[Phoenix] Создание виртуального окружения .venv ..."
    echo "=== $(date) create venv ===" >>"$BOOT_LOG"
    if [ -d "$VENV" ]; then
        "$BASE" -m venv --clear "$VENV" >>"$BOOT_LOG" 2>&1 || {
            echo "[ОШИБКА] Не удалось пересоздать .venv. Подробности: $BOOT_LOG"
            exit 1
        }
    else
        "$BASE" -m venv "$VENV" >>"$BOOT_LOG" 2>&1 || {
            echo "[ОШИБКА] Не удалось создать .venv. Подробности: $BOOT_LOG"
            exit 1
        }
    fi
    if [ ! -x "$PY" ]; then
        echo "[ОШИБКА] Python не найден в $VENV. Подробности: $BOOT_LOG"
        exit 1
    fi
fi

if ! "$PY" -c 'import PySide6, cv2, numpy, mss, pynput, httpx' >/dev/null 2>&1; then
    echo "[Phoenix] Установка зависимостей. Это может занять несколько минут..."
    echo "[Phoenix] Ход установки: $BOOT_LOG"
    echo "=== $(date) pip install ===" >>"$BOOT_LOG"
    "$PY" -m pip install --upgrade pip >>"$BOOT_LOG" 2>&1
    if ! "$PY" -m pip install -r "$SCRIPT_DIR/requirements.txt" >>"$BOOT_LOG" 2>&1; then
        echo "[ОШИБКА] Не удалось установить зависимости. Подробности: $BOOT_LOG"
        echo "Проверьте подключение к интернету и повторите запуск."
        exit 1
    fi
    if ! "$PY" -c 'import PySide6, cv2, numpy, mss, pynput, httpx' >/dev/null 2>&1; then
        echo "[ОШИБКА] Зависимости установлены не полностью. Подробности: $BOOT_LOG"
        exit 1
    fi
fi

echo "[Phoenix] Запуск графического интерфейса..."
exec "$PY" "$SCRIPT_DIR/run.py" "$@"
