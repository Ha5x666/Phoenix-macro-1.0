# Конфигурация

## 1. Профиль (`profiles/*.json`)

Профиль хранит выбранное поле, переключатель пушки, настройки каждого токена и параметры распознавания/сбора. Схема версионируется (`schema_version: 1`); неизвестная версия отклоняется. Все значения проверяются до запуска (`config/models.py: validate_profile`).

Пример структуры:

```json
{
  "schema_version": 1,
  "name": "default",
  "field_id": "pine_field",
  "cannon_enabled": false,
  "tokens": [
    {"token_type": "bomb_sync", "enabled": true, "priority": 95},
    {"token_type": "blue_bomb", "enabled": true, "priority": 40}
  ],
  "detection": {
    "confidence_threshold": 0.9,
    "stale_after_ms": 1000,
    "scales": [0.75, 1.0]
  },
  "targeting": {
    "switch_margin": 5,
    "min_switch_interval_ms": 800,
    "collect_action_ms": 120,
    "max_collect_attempts": 2,
    "retry_cooldown_ms": 1000,
    "targeting_timeout_ms": 4000
  },
  "verification": {
    "min_scene_change": 0.015
  }
}
```

| Поле | Смысл | Допустимые значения |
|---|---|---|
| `name` | имя профиля (при сохранении из GUI заменяется именем файла) | непустая строка |
| `field_id` | id поля из каталога полей | должен существовать |
| `cannon_enabled` | включать ли пушечный маршрут | bool |
| `tokens[].token_type` | id шаблона (имя PNG без расширения) | должен быть в `assets/` |
| `tokens[].enabled` | собирать ли тип | bool |
| `tokens[].priority` | приоритет, больше — важнее | целое 0–100 |
| `detection.confidence_threshold` | минимальная уверенность CV | 0.0–1.0 (предварительно 0.90) |
| `detection.stale_after_ms` | максимальный возраст наблюдения | целое ≥ 1 |
| `detection.scales` | масштабы шаблонов | непустой список чисел 0.05–4.0 |
| `targeting.switch_margin` | минимальный прирост приоритета для переключения | целое 0–100 |
| `targeting.min_switch_interval_ms` | антидребезг переключений | целое ≥ 0 |
| `targeting.collect_action_ms` | задержка между действием сбора и проверкой | целое ≥ 0 |
| `targeting.max_collect_attempts` | максимум попыток на одну цель до её исчезновения | целое ≥ 1 |
| `targeting.retry_cooldown_ms` | пауза перед повтором после неподтверждённого сбора | целое ≥ 0 |
| `targeting.targeting_timeout_ms` | таймаут приближения к цели (застревание) | целое ≥ 1 |
| `verification.min_scene_change` | порог изменения сцены вне bbox цели | 0.0–1.0 |

При загрузке профиль нормализуется: отсутствующие в нём текущие токены добавляются с `enabled=true, priority=50`; неизвестные типы не удаляются молча, а приводят к ошибке валидации. Сохранение атомарное (временный файл + `os.replace`).

Готовые примеры:

- `profiles/default.json` — все 50 токенов включены с нейтральным приоритетом 50, поле `pine_field`, пушка выключена.
- `profiles/mass_gather_example.json` — **иллюстрация настройки**: поле `dandelion_field`, пушка выключена; `bomb_sync`/`pulse` = 95, `glob` = 88, все токены категории `bomb` = 40, остальные = 50. Это не подтверждение игровых эффектов и не обязательный порядок.

## 2. Каталог полей и маршрутов (`config/data/fields.json`)

```json
{
  "schema_version": 1,
  "fields": [
    {
      "id": "pine_field",
      "name": "Сосновое поле (Pine Field)",
      "description": "Иллюстративная заготовка",
      "routes": [
        {
          "id": "pine_field_walk",
          "method": "walk",
          "description": "Пеший маршрут (заготовка)",
          "arrival_landmark": null,
          "arrival_timeout_ms": 12000,
          "steps": [
            {"action": "hold", "key": "w", "duration_ms": 400, "description": "Идти вперёд"},
            {"action": "wait", "duration_ms": 150},
            {"action": "hold", "key": "w", "duration_ms": 600}
          ]
        },
        {
          "id": "pine_field_cannon",
          "method": "cannon",
          "steps": [
            {"action": "tap", "key": "1"},
            {"action": "wait", "duration_ms": 250},
            {"action": "hold", "key": "w", "duration_ms": 500}
          ],
          "arrival_landmark": null,
          "arrival_timeout_ms": 12000
        }
      ]
    }
  ]
}
```

- `method`: `walk` или `cannon`; для поля допускается не более одного маршрута каждого метода.
- Шаги:
  - `tap` — `key` (обязателен), нажать и отпустить;
  - `hold` — `key` и `duration_ms > 0`, удерживать;
  - `wait` — `duration_ms > 0`;
  - `click` — `button`: `left` (по умолчанию), `right`, `middle`.
- `arrival_landmark`: id шаблона из `assets/landmarks/` (имя файла без `.png`) или `null`. Если задан:
  - появление ориентира на кадре завершает маршрут досрочно (удерживаемая клавиша отпускается);
  - если ориентир не появился за `arrival_timeout_ms`, возникает `OrientationLostError` → безопасная остановка.
- Если `arrival_landmark = null`, прибытием считается завершение всех шагов (без визуального подтверждения — это отражается в событии `navigation_arrived` полем `landmark_confirmed=false`).

**Текущие маршруты в репозитории — иллюстративные.** Клавиши/тайминги/пушка не проверены в игре. Замените их на подтверждённые в разрешённой тестовой среде.

Выбор маршрута:

- пушка включена: `cannon`-маршрут, если есть; иначе `walk`;
- пушка выключена: только `walk`;
- если подходящего маршрута нет → запуск завершается безопасно (`route_unavailable`), ввод не отправляется.

## 3. Токены и шаблоны (`assets/`)

- Каждый `*.png` в корне `assets/` автоматически становится токеном: `id = stem`, отображаемое имя = `humanize(id)`, путь = файл.
- Оригинальные 50 PNG не изменяются. Поддерживаются RGBA (рекомендуется), RGB и grayscale; прозрачная рамка обрезается, alpha используется как маска.
- Рабочая категория определяется по имени файла (`config/catalog.py: classify_token`):
  - содержит `bomb` → `bomb`; `boost` → `boost`; `mark` → `mark`; `gift` → `gift`; `love` → `companion`; `fetch` → `fetch`;
  - `bomb_sync`, `pulse`, `glob`, `melody`, `scratch` → `wide_effect`;
  - иначе `token`.
  Это только удобная группировка для UI, а не описание эффектов.
- Чтобы добавить новый шаблон, положите PNG в `assets/`. Ядро и профили менять не нужно: при следующем запуске/загрузке профиля новый токен появится с параметрами по умолчанию. При необходимости задайте приоритет/включение в GUI и сохраните профиль.
- Шаблоны ищутся в масштабах `detection.scales`. Подбирайте масштабы под реальные размеры иконок; для производительности уменьшайте число масштабов и отключайте ненужные типы (селектор их игнорирует, но детектор по-прежнему ищет все шаблоны).

## 4. Визуальные ориентиры (`assets/landmarks/`)

- Положите PNG-шаблон ориентира в `assets/landmarks/`; id = имя файла без расширения.
- В маршруте укажите `"arrival_landmark": "<id>"`.
- Детектор ориентиров использует те же OpenCV-механизмы (порог по умолчанию 0.82, масштабы 0.5/0.75/1.0/1.25).
- В репозитории реальные ориентиры отсутствуют; тесты создают временные шаблоны самостоятельно.

## 5. Runtime-настройки CLI

Общие параметры `simulate`, `replay`, `run`, `gui`:

| Параметр | Назначение |
|---|---|
| `--profile PATH_OR_NAME` | JSON-файл или имя в `--profiles-dir` |
| `--profiles-dir DIR` | директория профилей (по умолчанию `profiles/`) |
| `--field ID`, `--cannon`/`--walk` | переопределить поле/пушку из профиля |
| `--frames DIR` | кадры для `replay` (PNG/JPEG/BMP) |
| `--region L,T,W,H` | область захвата для `real` |
| `--window-title TITLE` | подстрока заголовка/приложения для контроля фокуса (`real`) |
| `--allow-real-input` | явное разрешение реального OS-ввода |
| `--focus-grace-ms N` | `real`: сколько миллисекунд даётся на переключение в окно игры до требования фокуса (по умолчанию 5000; 0 — требовать фокус сразу) |
| `--tick-ms N` | период цикла движка (по умолчанию 60 мс) |
| `--no-loop` | не зацикливать кадры `replay` |
| `--journal PATH` / `--no-journal` | JSONL-журнал (по умолчанию `logs/journal.jsonl`) |
| `--log-dir DIR` / `--no-log-file` | файл лога с ротацией |
| `--duration SEC` | авто-остановка (`simulate` по умолчанию 15 с; иначе до Ctrl+C/остановки) |
| `--verbose` | подробный вывод, включая каждое наблюдение |

`--mode simulate|replay|real` используется в `run` и `gui` (по умолчанию `simulate`).

## 6. Журналы

- `logs/journal.jsonl` — события движка: `state_changed`, `route_selected`, `navigation_started/arrived`, `targets_observed`, `target_selected/switched/lost`, `collect_attempt`, `collect_confirmed/unconfirmed`, `paused`, `resumed`, `stopped`, `fault`, `error`. Каждая запись содержит `wall_time`, монотонный `timestamp`, `kind`, `state`, `message`, `data`.
- `logs/phoenix.log` — текстовый лог с ротацией (2 МБ × 3 файла), если не указан `--no-log-file`.

## 7. Механика сбора и новые команды v0.2.2

- В профиле появилась секция `"collection": {"mechanic": "pointer_click" | "proximity"}`:
  - `pointer_click` (по умолчанию, совместимость со старыми профилями) — иллюстративный клик левой кнопкой после приближения курсора;
  - `proximity` — без клика, для проверки механики сбора физическим приближением.
  В обоих случаях подтверждение сбора требует исчезновения цели и изменения сцены вне bbox; параметры `verification.min_scene_change`, `targeting.max_collect_attempts`, `targeting.retry_cooldown_ms` сохраняются.
- Новые команды CLI:
  - `controller-diagnostic --mode simulate|real --action forward|back|left|right|stop|camera_left|camera_right|sequence [--sequence forward,back,...] [--hold-ms N] [--allow-real-input --window-title TITLE]`;
  - `probe ... --record-dir DIR [--save-frames] [--save-annotated]` — диагностическая сессия: `session.json`, `detections.jsonl`, `events.jsonl`, `journal.jsonl`, опционально `replay_frames/` (для `replay --frames`) и `annotated_frames/`;
  - `calibrate-routes [--json] [--output FILE]` — статус маршрутов и список материалов для калибровки без выдуманных координат;
  - `evaluate-vision --dataset FILE [--profile ...] [--threshold ...] [--scales ...] [--iou ...] [--output FILE]` — precision/recall/F1/FP/FN и производительность на размеченных кадрах;
  - `gui --language ru_RU|en_US` (без изменений) и `--mode live_vision|real|...`.
- Формат датасета для оценки: `{"images": [{"file": "frame.png", "objects": [{"token_type": "blue_bomb", "bbox": [x, y, w, h]}]}]}`; пути относительно JSON-файла.
- `export_diagnostics_bundle()` (`telemetry/export.py`) и кнопка «Экспорт диагностики» сохраняют JSON с окружением, ограничениями, статистикой, метриками зрения и структурированным журналом.


## 8. Настройки движения, ROI и тестовые режимы v0.2.3

Секция `movement` профиля (старые профили без неё загружаются с `calibrated=false`):

```json
"movement": {
  "calibrated": false,
  "player_anchor": null,
  "camera_heading": "screen_relative",
  "arrive_radius_px": 70.0,
  "arrive_confirm_frames": 2,
  "pulse_ms": 180,
  "max_pulses": 20,
  "stuck_after_pulses": 5,
  "min_progress_px": 4.0,
  "approach_timeout_ms": 8000
}
```

- `player_anchor`: нормированная точка положения персонажа на кадре `[x, y]` в `0..1`. Задаётся в GUI («Тесты и калибровка» → «Позиция персонажа») и подтверждается кнопкой «Применить калибровку» (`calibrated=true`). Без калибровки Real-режим не отправляет клавиши движения (`movement_uncalibrated`).
- Screen-relative движение: цель левее/правее персонажа → A/D, выше/ниже → W/S (короткие импульсы `pulse_ms`). Прибытие подтверждается только `arrive_confirm_frames` последовательными свежими кадрами в радиусе `arrive_radius_px`; прогресс — уменьшение дистанции не меньше `min_progress_px`; отсутствие прогресса `stuck_after_pulses` импульсов или таймаут → `movement_stuck` с освобождением клавиш.
- `detection.roi`: нормированный прямоугольник `[x,y,w,h]` области поиска токенов; `detection.exclude_regions`: список таких прямоугольников для исключения HUD/элементов интерфейса. Координаты наблюдений всегда возвращаются в пикселях полного кадра. `detection.tracking` (по умолчанию `true`) и `detection.full_scan_interval` (по умолчанию `10`) управляют трекингом: полное сканирование раз в N кадров, между ними локальный трекинг по `track_id`.
- `verification.min_absence_frames`: в Real/vision-movement режиме эффективно не меньше 2 последовательных свежих кадров отсутствия цели с изменением сцены; иначе `verify_pending`/`collect_unconfirmed`.
- Новые CLI-флаги: `--start-at-field` (сбор на текущем поле без навигации), `--single-target` (останов после первого результата сбора), `--tick-ms` по умолчанию 20. В Real-режиме маршрут без `arrival_landmark` отклоняется (`route_unverified`); завершение последовательности клавиш не считается прибытием.


## 9. CV-02: фильтр токенов, статусы, Overlay и разметка

- `detection.token_filter`: `{"mode": "all", "token_id": null}` — анализируются все включённые токены; `{"mode": "single", "token_id": "<id>"}` — только выбранный токен (диагностический режим, допускается даже для отключённого типа). Отключённые в таблице токены не анализируются в режиме `all`.
- `detection.ambiguity_margin` (по умолчанию 0.03): если другой класс перекрывает тот же объект с разницей score меньше margin, результат получает `status="ambiguous"`, `runner_up` и `margin` и не выдаётся за подтверждённое имя.
- `detection.confirm_frames` (2), `label_switch_frames` (2), `lost_ttl_frames` (3): подтверждение класса по нескольким кадрам, защита от мгновенной смены подписи, время показа потерянных треков (только диагностика).
- Overlay (Windows) — прозрачные рамки поверх выбранного окна; не перехватывает ввод; при невозможности исключить себя из захвата скрывается и используется встроенный размеченный предпросмотр. На других ОС доступен встроенный предпросмотр.
- Разметка: `logs/diagnostics/dataset/annotations.json` + `images/` + `annotated/`; `evaluate-vision --dataset logs/diagnostics/dataset/annotations.json` выдаёт precision/recall/F1 по классам и confusion_matrix.
