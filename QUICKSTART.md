# Phoenix Macro — быстрый старт

## Windows — самый простой способ

1. Скачайте **`PhoenixMacro.exe`** из раздела Releases репозитория:
   <https://github.com/Ha5x666/Phoenix-macro-1.0/releases>
2. Запустите файл двойным кликом (Python устанавливать не нужно).
3. В окне первого запуска нажмите **«Продолжить в Simulation»**.
4. В главном окне нажмите **«Запустить»** — пойдёт безопасная демонстрация с синтетическими токенами. Интерфейс полностью на русском; при необходимости язык меняется в поле **«Язык интерфейса»** и запоминается.
5. Для проверки на реальном экране выберите режим **Live Vision**, при необходимости нажмите **«Найти окна»**, выберите окно Roblox и нажмите **«Старт»**. Этот режим **ничего не нажимает** и не двигает мышь.

## Windows — запуск из исходников

1. Установите Python 3.12+ (галочка «Add Python to PATH»).
2. Двойной клик по **`start.bat`** в папке проекта. Скрипт сам создаст `.venv`, установит зависимости и откроет GUI.

Либо вручную:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
python -m pip install -e .
python run.py
```

## macOS / Linux

```bash
chmod +x start.sh start.command
./start.sh
```

Нужен Python 3.12+. Полная поддержка macOS/Linux пока не гарантируется (см. `docs/PLATFORMS.md`).

## Основные режимы

- **Simulation** — безопасная проверка без Roblox и без ввода.
- **Live Vision** — захват окна + OpenCV, найденные токены и предлагаемая цель; ввод НЕ отправляется.
- **Replay** — проверка на сохранённых кадрах из папки.
- **Real** — реальный ввод; только в разрешённой среде, после подтверждения и с окном игры в фокусе.

## Полезные команды

```powershell
python -m pytest -q          # тесты
python -m engine.cli catalog # список полей и шаблонов
python -m engine.cli probe --window-title "Roblox" --duration 15 --snapshot logs\probe.png
python -m engine.cli run --mode real --allow-real-input --window-title "Roblox" --duration 8
```

Реальные маршруты, клавиши и механика сбора в игре не подтверждены — подробности и ограничения в `README.md`.
