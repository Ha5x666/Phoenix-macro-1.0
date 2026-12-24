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

## CV-02 — распознавание и визуальная разметка

- Вкладки: «Обзор», «Компьютерное зрение», «Управление», «Автофарм», «Диагностика».
- «Компьютерное зрение»: фильтр токенов («Все токены (включённые)» или один токен для диагностики), порог OpenCV, ROI и исключения HUD, большой предпросмотр с рамками/названиями/уверенностью/Track ID/статусом, выбор объекта списком или кликом по рамке, Overlay поверх игры (Windows; при невозможности исключить из захвата используется встроенный предпросмотр), уведомления без повторов по Track ID, разметка кадров и сохранение JSON-датасета.
- Разметка: «Сохранить кадр в датасет», «Отметить верно», «Отметить ложное», «Исправить название», «Добавить пропущенный токен» (выделить область в предпросмотре), «Сохранить разметку JSON» → `logs/diagnostics/dataset/`. Оценка: `python -m engine.cli evaluate-vision --dataset <annotations.json> --output report.json` (precision/recall/F1 по классам и confusion matrix).
- Профилирование: `python tools/benchmark_vision.py --roi` (синтетика, не реальный Roblox).

## v0.2.3 — реальное перемещение и калибровка

- В Real-режиме маршрут без визуального ориентира не запускается (`route_unverified`): завершение последовательности клавиш больше не считается прибытием.
- Перед реальным сбором откройте «Тесты и калибровка», укажите позицию персонажа (x,y 0..1) и ROI (x,y,w,h 0..1), нажмите «Применить калибровку». Без калибровки перемещение запрещено. Кнопки «Тест перемещения», «Тест сбора одного токена», «Сбор на текущем поле» помогают проверить поведение по шагам; строка «Персонаж · Цель · Команда · Причина» показывает, что произошло.
- Реальное перемещение и сбор в Roblox нужно проверить в разрешённой среде; синтетический бенчмарк: `python tools/benchmark_vision.py --roi`.

## Основные режимы

- **Simulation** — безопасная проверка без Roblox и без ввода.
- **Live Vision** — захват окна + OpenCV, найденные токены и предлагаемая цель; ввод НЕ отправляется. Показывает FPS захвата/OpenCV, время кадра, разрешение, шаблоны, порог, пропущенные кадры; можно сохранить кадр, записать диагностическую сессию (с PNG-кадрами по флажку) и экспортировать диагностику.
- **Replay** — проверка на сохранённых кадрах из папки; также воспроизводит `replay_frames/` из записанной диагностической сессии.
- **Real** — реальный ввод; только в разрешённой среде. Нажмите «Проверить готовность»: панель покажет конкретные причины, мешающие запуску (подтверждение правил, профиль/маршрут, окно, область захвата, фокус, pynput). Диагностика контроллера (вперёд/назад/влево/вправо/стоп/камера/последовательность) работает отдельно от полного цикла и не выдаёт отправку команды за подтверждённое перемещение.

## Полезные команды

```powershell
python -m pytest -q          # 251 тест
python -m engine.cli catalog # список полей и шаблонов
python -m engine.cli probe --window-title "Roblox" --duration 15 --snapshot logs\probe.png
python -m engine.cli probe --window-title "Roblox" --duration 15 --record-dir logs\diag_session --save-frames
python -m engine.cli controller-diagnostic --action forward --hold-ms 300
python -m engine.cli controller-diagnostic --action sequence --sequence forward,back,left,right
python -m engine.cli calibrate-routes
python -m engine.cli evaluate-vision --dataset dataset\labels.json --output logs\eval.json
python -m engine.cli run --mode real --allow-real-input --window-title "Roblox" --duration 8
# тестовые режимы без навигации (проверять в разрешённой среде):
python -m engine.cli run --mode real --allow-real-input --window-title "Roblox" --start-at-field --single-target --duration 15
```

Диагностическая сессия (`logs\diag_session` или `logs\diagnostics\session_*`) содержит `session.json`, `detections.jsonl`, `events.jsonl`, `journal.jsonl`; при сохранении кадров — `replay_frames\` (для Replay) и `annotated_frames\`.

Реальные маршруты, клавиши и механика сбора в игре не подтверждены; сбор по умолчанию — иллюстративный `pointer_click`, альтернативный режим `proximity` (без клика) требует проверки. Подробности и ограничения в `README.md`.
