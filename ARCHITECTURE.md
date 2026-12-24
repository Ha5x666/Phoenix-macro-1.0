# Архитектура Phoenix / Bees Farm Macro (MVP 0.2.2)

## 1. Принципы

- **Backend first.** `engine/` и доменные пакеты не зависят от Qt. GUI — тонкий клиент, вызывающий команды `EngineRunner` и отображающий события.
- **Разделение ответственности.** Захват (`capture`) получает кадры; зрение (`vision`) распознаёт; `gather` фильтрует, приоритезирует и проверяет результат; `navigation` выбирает/исполняет маршруты и приближение к цели; `controller` отправляет ввод; `engine` координирует через конечный автомат.
- **Явные границы безопасности.** Любая ошибка фокуса/захвата/ввода/ориентации/времени ожидания освобождает удерживаемые клавиши и переводит сессию в `RECOVERING → STOPPED`. Неизвестное состояние/внутренняя ошибка — принудительный безопасный `STOPPED`.
- **Тестируемость.** Все внешние зависимости (время, захват, зрение, ввод, фокус, журнал) инжектируются. Ядро (`Engine`) синхронное и детерминированное; потоковый запуск вынесен в `EngineRunner`.

## 2. Поток данных

```
CaptureSource ──Frame──▶ Engine.tick()
                            │
                            ├─▶ FocusMonitor.has_focus()   (каждый tick; при потере — safe stop)
                            ├─▶ LandmarkDetector (в NAVIGATING)
                            ├─▶ TokenDetector    (в FARMING/TARGETING/VERIFYING)
                            │        │
                            │        ▼
                            │   list[Observation]  (тип, bbox, center, confidence, observed_at)
                            │        │
                            │        ├─▶ TargetSelector ─▶ Candidate / TargetSelection
                            │        │        (priority → cost → confidence, hysteresis)
                            │        │
                            │        ├─▶ TargetNavigator ─▶ Controller.move_mouse_to()
                            │        │
                            │        └─▶ FrameChangeVerifier (VERIFYING)
                            │
                            ├─▶ RouteNavigator ─▶ Controller (tap/hold/wait/click)
                            └─▶ Controller.click() / release_all()
                                      │
                                      ▼
                               EngineEvent ─▶ EventJournal(JSONL) + listeners ─▶ Qt Signal Bridge ─▶ GUI
```

Координаты:

- `Observation.bbox/center` — в пикселях кадра (локальные).
- `Frame.origin` — экранная позиция левого верхнего угла кадра (MSS region/monitor).
- Экранная цель для `TargetNavigator`: `frame.origin + observation.center`.
- `TargetApproach` работает в экранных координатах курсора.

## 3. Конечный автомат

`engine/states.py`: `SessionState` (`IDLE`, `NAVIGATING`, `FARMING`, `TARGETING`, `COLLECTING`, `VERIFYING`, `PAUSED`, `RECOVERING`, `STOPPED`), таблица `TRANSITIONS`, `StateMachine` с историей переходов и `force_stop()` как аварийный предохранитель.

Основной цикл:

```
IDLE/STOPPED ──start──▶ NAVIGATING ──arrived──▶ FARMING
FARMING ──target──▶ TARGETING ──reached──▶ COLLECTING ──delay──▶ VERIFYING
VERIFYING ──confirmed/unconfirmed──▶ FARMING
```

- `PAUSED` достижим из любого активного состояния. `pause()` снимает удерживаемые клавиши, приостанавливает маршрут (`RouteNavigator.suspend(now)`), не сбрасывает цель. `resume()` проверяет фокус и доступность захвата, сдвигает дедлайны на длительность паузы и возвращает сохранённое активное состояние.
- `RECOVERING` — короткая переходная фаза обработки fault: освобождение ввода → событие `fault` → `STOPPED`. Автоматического возобновления движений после fault нет (безопаснее для MVP).
- `STOPPED → NAVIGATING` разрешён для нового запуска после остановки. `start()` во время активной сессии запрещён (`InvalidTransitionError`).
- Любой неизвестный/некорректный переход или внутреннее исключение в `tick()` → `_fault()`/`_force_stop()` → `STOPPED`.

### Жизненный цикл

- `Engine.start(profile)`: валидация/нормализация профиля → выбор маршрута → создание детектора (фабрика из профиля) → сброс статистики → переход в `NAVIGATING`.
  - Ошибка конфигурации (`ConfigError`) выбрасывается до изменения состояния.
  - Валидный профиль без маршрута/без детектора → `STOPPED`, событие `fault` (`route_unavailable`/`vision_error`).
- `Engine.tick()`: проверка фокуса → проверка доступности захвата → кадр → детекция по состоянию → обработка состояния. Исключения превращаются в fault-код и безопасную остановку.
- `Engine.stop()`: освобождение ввода → `STOPPED` → событие `stopped` (`emergency: false`).
- `Engine.emergency_stop(reason)`: немедленное освобождение ввода → `STOPPED` → `stopped` (`emergency: true`), счётчик `emergency_stops`.

## 4. Потоковый запуск

`engine/runner.py: EngineRunner`:

- очередь команд (`start`, `pause`, `resume`, `stop`, `emergency_stop`), daemon-поток, `wake`-событие и периодический `Engine.tick()` с `tick_interval_s`.
- В `PAUSED` движок продолжает тикать, но выполняет только проверку фокуса; захват не вызывается.
- Ошибки команд не убивают воркер: публикуется `fault` с `fault=command_error`.
- `shutdown(timeout)` ставит `stop`, дожидается потока и закрывает адаптеры (`controller.close`, `capture.close`).
- События доставляются из фонового потока; GUI-мост `_EngineEventBridge` использует Qt Signal, поэтому обработчик в GUI-потоке вызывается через queued connection.

## 5. Компьютерное зрение (`vision/`)

### 5.1 Реестр шаблонов

`config/catalog.py: Catalog.load()`:

- сканирует `assets/*.png` (верхний уровень), id = имя файла без расширения;
- строит `TokenDefinition(id, label, asset_path, category)`;
- категория — рабочая эвристика по имени файла (`bomb`, `boost`, `mark`, `gift`, `companion`, `fetch`, `wide_effect`, `token`), не заявление об игровых эффектах;
- новые PNG автоматически становятся токенами без изменения кода; `ProfileStore.load*` и `Engine.start` нормализуют профиль, добавляя новые токены с `enabled=true, priority=50`.

`assets/landmarks/*.png` — отдельная директория для визуальных ориентиров прибытия; id ориентира = имя файла. В поставке реальных ориентиров нет.

### 5.2 TemplateMatcher

`vision/matcher.py`:

1. Шаблон читается Unicode-безопасно (`vision/image_io.py`: `np.fromfile` + `cv2.imdecode`), обрезается прозрачная рамка (alpha > 16).
2. Для каждого масштаба из `scales` (профиль: по умолчанию `[0.75, 1.0]`) и каждого шаблона заранее готовятся:
   - полноразмерные BGR + alpha-маска (`alpha >= 160` используется как `mask` для `TM_SQDIFF_NORMED`);
   - grayscale-версия для быстрой проверки;
   - уменьшенная grayscale-версия для coarse-этапа (`coarse_factor=0.4`).
3. **Coarse pass**: кадр переводится в grayscale и уменьшается; для каждого шаблона ищутся локальные максимумы `1 - SQDIFF_NORMED` выше `coarse_threshold = threshold - coarse_threshold_margin` (по умолчанию `margin=0.05`), до `max_per_template` кандидатов.
4. **Refinement**: кандидат переводится в полноразмерные координаты; в ROI вокруг него выполняется быстрая grayscale-проверка (`threshold - gray_refine_margin`, `margin=0.05`), затем цветовая проверка `TM_SQDIFF_NORMED` с alpha-маской. Итоговая уверенность = `1 - нормализованный SQDIFF` (0..1), порог `threshold`.
5. **NMS**: результаты сортируются по уверенности; подавляются боксы с IoU > `nms_iou` (0.35), лимит `max_detections=128`.

Почему так: точное сравнение с эталонами из `assets/` без обучения; alpha-маска исключает прозрачный фон; coarse-to-fine снижает стоимость полного перебора 50×2 шаблонов; цветовая проверка сохраняет устойчивость к фону. Ускоряться дальше можно кэшированием масштабов/шаблонов и ROI-детекцией, но это не входит в MVP.

`TemplateTokenDetector.detect(frame)` возвращает `Observation(token_type, bbox, confidence, observed_at=frame.timestamp)`.

### 5.3 Ограничения CV

- Нет поворота/перспективных искажений/сильной окклюзии; масштаб только из `detection_scales`.
- Похожие иконки могут давать ложные совпадения на пёстром фоне; порог 0.90 предварительный.
- Реальная точность не измерена: для неё нужны размеченные кадры игры (precision/recall по типам, калибровка порога и масштабов).
- Производительность зависит от разрешения/фона (см. `tools/benchmark_vision.py`, `docs/TESTING.md`).

## 6. AI Gather и приоритеты (`gather/`)

`TargetSelector`:

- отбрасывает неизвестные/выключенные типы, наблюдения ниже `confidence_threshold`, устаревшие (`now - observed_at > stale_after_ms`), нефинитную стоимость;
- стоимость по умолчанию — евклидово расстояние от центра кадра (якоря игрока) до центра наблюдения (`anchor_cost`); это **заглушка оценки навигации**, а не реальная длина пути;
- ранжирование: больший `priority` → меньшая стоимость → большая `confidence` → тип/координаты (детерминированно);
- переключение с текущей валидной цели: требуется прирост приоритета `>= switch_margin` и истечение `min_switch_interval_ms` с прошлого выбора/переключения; при `switch_margin=0` возможно переключение на равный приоритет, если кандидат ближе; если текущая цель пропала/выключена/устарела — выбирается лучшая доступная без ожидания cooldown;
- возвращает обновлённое наблюдение текущей цели (координаты/уверенность обновляются каждый кадр).

### Ограниченные повторы

`Engine._failure_records` хранит записи о неудачных попытках в окрестности (`match_radius_px=64`):

- каждая попытка клика увеличивает `attempts`;
- после неподтверждённого результата включается `retry_cooldown_ms`;
- при `attempts >= max_collect_attempts` цель исключается, пока она наблюдается; после исчезновения дольше `stale_after_ms` запись удаляется, и новое появление цели может быть обработано снова;
- успешное подтверждение удаляет запись.

Это предотвращает бесконтрольный повтор команд.

## 7. Проверка результата (`gather/verifier.py`)

`FrameChangeVerifier.verify(before_image, after_image, target, after_observations)`:

1. Проверяет, осталась ли цель видна рядом с прежним bbox (`token_type`, радиус `max(8, 0.3*max(w,h))` или IoU ≥ 0.15). Если да — `target_still_visible`, не подтверждено.
2. Считает среднюю абсолютную разницу grayscale кадров (0..1), **исключая** расширенный bbox цели (margin 8 px), чтобы исчезновение самой цели не считалось «наблюдаемым изменением».
3. Подтверждает только если цель не видна **и** `scene_change >= min_scene_change` (по умолчанию 0.015).

Это геометрическая эвристика MVP: она отделяет «токен просто исчез» от «в сцене что-то изменилось», но не знает игровой механики; порог нужно калибровать на реальных записях. Подтверждённые и неподтверждённые результаты раздельно учитываются в `SessionStats` и журнале.

## 8. Навигация (`navigation/`)

- `select_route(field, cannon_enabled)`:
  - пушка включена → пушечный маршрут, иначе пеший, иначе ошибка;
  - пушка выключена → только пеший, иначе `RouteUnavailableError`.
- `RouteNavigator` исполняет шаги (`tap`, `hold`, `wait`, `click`) по одному за `tick`, без `sleep`:
  - `hold` удерживает клавишу между тиками и отпускает по истечении `duration_ms`;
  - `arrival_landmark` проверяется каждый тик; при появлении маршрут завершается досрочно, удерживаемая клавиша отпускается;
  - если ориентир не появился за `arrival_timeout_ms` (или шаги не завершились) → `OrientationLostError` → fault `orientation_lost` → safe stop;
  - `suspend(now)`/`resume(now)`: отпускает активную клавишу, текущий шаг перезапускается, дедлайн сдвигается на длительность паузы;
  - `abort()`: отпускает активную клавишу.
- `TargetNavigator`: за один тик перемещает курсор к экранной цели не более чем на `max_step_px=240`, возвращает `True` при попадании в `tolerance_px=12`; каждый тик использует свежие координаты цели (коррекция направления).
- Застревание: `targeting_timeout_ms` (по умолчанию 4000) → `StuckError` → `RECOVERING → STOPPED`.

Маршруты в `config/data/fields.json` — иллюстративные заготовки, требующие замены после проверки в разрешённой среде.

## 9. Безопасность ввода

- `PynputController` отслеживает нажатые клавиши в `_held`; `release_all()` пытается отпустить все и только затем агрегирует ошибки; `tap_key` при ошибке release пытается очистить состояние повторно.
- Движок вызывает `controller.release_all()` при: `pause`, `stop`, `emergency_stop`, любом fault, ошибке старта.
- При ошибке ввода/освобождения во время паузы пауза не считается успешной — выполняется safe stop.
- Никаких инъекций в процесс игры, обхода античита, скрытия автоматизации; только OS-ввод через pynput после явного `--allow-real-input`.

## 10. Конфигурация и профили

- Модели: `config/models.py` (dataclasses + явная валидация, `ConfigError`).
- `ProfileStore`: атомарная запись (временный файл в той же директории + `os.replace`), UTF-8 JSON, список профилей, загрузка по имени или пути.
- Поля и маршруты: `config/data/fields.json` (можно заменить/расширить без изменения кода).
- Новые токены: PNG в `assets/`.
- Новые ориентиры: PNG в `assets/landmarks/`.

## 11. GUI (`ui/`)

`MainWindow` не содержит игровой логики:

- читает/применяет `Profile` к виджетам, формирует профиль через `normalize_profile`+`validate_profile`;
- `EngineRunner.start(profile)` по кнопке «Старт»; пауза/продолжение/стоп/аварийная остановка — соответствующие команды;
- подписан на события через `_EngineEventBridge`;
- обновляет статус, счётчики (из `engine.stats`), журнал, список наблюдений и предпросмотр (аннотированный последний кадр через `vision.annotate_frame`);
- во время активной/приостановленной сессии элементы конфигурации блокируются;
- `closeEvent` вызывает `RuntimeBundle.close()` → `EngineRunner.shutdown()` → безопасная остановка и освобождение ввода.

## 12. Runtime-режимы (`engine/runtime.py`)

- `simulate`: `SyntheticWorld` + `CallableCapture` + `SimulatedController`, реальное зрение OpenCV, `AlwaysFocusedMonitor`.
- `replay`: `RecordedFramesCapture` + `SimulatedController` (никогда не шлёт реальный ввод), `AlwaysFocusedMonitor`.
- `real`: требует `--allow-real-input` и `--window-title`; `MSSScreenCapture`, `PynputController`, платформенный `FocusMonitor`.
- Во всех режимах создаётся `EventJournal` (файл или память) и `TemplateLandmarkDetector` из `assets/landmarks/`.

## 13. Опциональный Roblox API (`roblox_api/`)

Read-only клиент Open Cloud v2 (`get_universe`, `get_place`) через HTTPX с ключом из `ROBLOX_OPEN_CLOUD_API_KEY`; не является зависимостью движка; методов управления персонажем нет. Подробнее — [docs/ROBLOX_API.md](docs/ROBLOX_API.md).

## 14. Известные архитектурные ограничения

- `Engine` использует один RLock на сессию; долгая детекция задерживает выполнение следующей команды (но не блокирует GUI-поток). Аварийная остановка в очереди обрабатывается после текущего тика; на реальных кадрах с медленным CV задержка может быть заметна. Для MVP это документировано; дальнейшее улучшение — прерываемый захват/детекция и отдельный safety-канал освобождения ввода.
- Проверка результата и оценка расстояния — эвристики, не связанные с игровой механикой.
- `RobloxOpenCloudClient` не проверялся против живого API (только MockTransport).
- Нет хранения/редактирования маршрутов в GUI (по ТЗ каталог задаётся конфигурацией).

## 15. Изменения версии 0.2.0

- **Точка входа и запуск**: `run.py` (frozen entry для `PhoenixMacro.exe`) нормализует аргументы: без аргументов → `gui --mode simulate`; опции без подкоманды → GUI; известные подкоманды (`gui`, `simulate`, `replay`, `run`, `probe`, `catalog`) передаются в `engine.cli` без изменений. `main.py` — совместимый алиас. `start.bat`/`start.sh` создают `.venv`, устанавливают зависимости и запускают GUI; `start.command` держит окно Terminal при ошибке.
- **Пути**: `config/paths.py` — `source_root`/`bundle_root`/`user_data_dir`; frozen-сборка использует `_MEIPASS` только для чтения ресурсов, а профили/журналы/состояние пишет в `%LOCALAPPDATA%\PhoenixMacro` (или аналоги на других ОС). Конфиг-каталог и `assets/` ищутся автоматически, переменные `PHOENIX_*` переопределяют пути.
- **Live Vision**: `engine/live_vision.py: LiveVisionSession` — независимый от Qt фоновый цикл (поток + Event) или синхронный `process_once()`. Захват → `TemplateTokenDetector` → `TargetSelector.select(current=None)` → `LiveVisionSnapshot(frame, observations, proposed)`. Контроллер не создаётся; `live_vision_sends_input()` всегда `False`.
- **GUI**: `MainWindow` создаёт runtime bundle только по нажатию «Старт» через инжектируемую фабрику `(RuntimeOptions, Profile) -> RuntimeBundle`; режим Live Vision использует отдельную фабрику `(Profile, RuntimeOptions, on_snapshot, on_error) -> LiveVisionSession`. События движка и снимки Live Vision доставляются в GUI-поток через Qt Signals (`_GuiBridge`). Для Live Vision список объектов и подпись «→ ЦЕЛЬ» показывают предлагаемую цель; в предпросмотре цель выделяется рамкой `TARGET`.
- **Single-instance**: `engine/single_instance.py` — Windows named mutex `Local\PhoenixMacro_GUI`, POSIX advisory lock; второй GUI завершается с информационным сообщением.
- **Первый запуск**: `config/diagnostics.py` собирает `EnvironmentReport` (ресурсы, зависимости, ограничения), `ui/first_run.py` показывает диалог; отметка хранится в `state.json`. `--skip-first-run` и `--smoke-test-ms` используются CI/проверками.
- **Сборка**: `PhoenixMacro.spec` — one-file windowed PyInstaller (`console=False`, `name="PhoenixMacro"`), datas: `assets/`, `config/data/`, `profiles/`; hidden imports всех пакетов. `phoenix_tests.spec`/`run_tests.py` — автономный тест-раннер.
- **CI (подготовлен)**: шаблон `ci/github-actions-ci.yml` — Windows runner: pytest под Python 3.12, сборка EXE, offscreen smoke-запуск, artifact, GitHub Release для тегов `v*`. Публикация в `.github/workflows/ci.yml` требует OAuth scope `workflow`, которого нет у текущего токена; шаблон нужно скопировать и отправить после `gh auth refresh -s workflow`.
- **Поток данных GUI Live Vision**:

```
MSSScreenCapture → TemplateTokenDetector → TargetSelector(profile.tokens, threshold, stale)
       │                                           │
       ▼                                           ▼
   Frame ──────── LiveVisionSnapshot(frame, observations, proposed Candidate)
                                │ (worker thread)
                         Qt Signal live_snapshot
                                ▼
             MainWindow: annotate_frame(+proposed) → preview, object list,
                         target label, journal, status; NO Controller call
```

## 16. Локализация (0.2.1)

- **Модуль `i18n/`**: `Translator` хранит текущую локаль (`ru_RU` по умолчанию, `en_US`), безопасно форматирует шаблоны, предоставляет методы для названий токенов/категорий/полей/профилей/состояний/режимов/пакетов, причин, ошибок и форматирования `EngineEvent` (`format_event`). Словари `RU`/`EN` в `i18n/strings.py` используют стабильные ключи; переведённые строки не используются как идентификаторы.
- **Совместимость**: `field_id`, `token_type`, значения состояний (`IDLE`, `NAVIGATING`, …), режимы (`simulate`, `replay`, `live_vision`, `real`), имена файлов профилей и параметры JSON не изменены. Русские названия токенов/полей и отображаемые имена встроенных профилей — только слой представления; при отсутствии перевода используется `humanize_identifier` для токенов или исходное имя поля/профиля.
- **Хранение языка**: `config/diagnostics.py: get_language()/save_language()` читают/пишут поле `language` в `state.json` (пользовательские данные `%LOCALAPPDATA%\PhoenixMacro` для EXE). Неизвестное значение трактуется как `ru_RU`. Язык не хранится в профилях, поэтому существующие профили и конфигурации остаются полностью совместимыми.
- **GUI**: `MainWindow` получает `Translator` (в `run_gui` — из `--language` или сохранённого состояния); `_retranslate_ui()` обновляет все статические тексты, заголовки колонок, `itemData`-сохраняющие списки режимов/полей/профилей, названия токенов/категорий, подсказки; `_change_language` сохраняет выбор, очищает языкозависимые динамические области (журнал/объекты/предпросмотр), не затрагивая несохранённые значения виджетов. Переключение доступно только когда конфигурация не заблокирована активной сессией.
- **События и ошибки**: `Engine`/`LiveVisionSession` не знают о локализах и возвращают внутренние коды/структурированные данные; `Translator.format_event()` и `live_error_text()`/`error_message()` формируют русский или английский текст для журнала и диалогов. Технические журналы `phoenix.log`/`journal.jsonl` сохраняют машинные идентификаторы для диагностики.
- **Локализация первого запуска и ограничений**: `EnvironmentReport.localized_limitations(translator)` и `ui/first_run.py: format_first_run_html(report, translator)` строят отчёт на выбранном языке; диалог обёрнут в прокручиваемую область.
- **Проверка вёрстки**: реальные скриншоты окна под Windows (`ru_RU`/`en_US`, режимы Симуляция/Реальное управление) проверены: кириллица корректна, обрезаний нет; колонка категорий имеет фиксированную ширину 130 px, длинные статусы и подсказки переносятся.

## 17. Развитие backend и диагностики (0.2.2)

### 17.1 Готовность реального управления

- `engine/preflight.py`: `check_real_mode_readiness(catalog, profile, region, window_title, allow_real_input, windows, packages) -> RealModeReadiness` — чистые проверки без создания контроллера и без ввода. Коды проверок: `consent`, `profile`, `route` (с учётом `cannon_enabled`), `window_title`, `window_visible` (предупреждение, если заголовок не найден среди видимых окон), `capture` (область + MSS), `focus_monitor` (платформа/PyObjC/разрешения), `controller` (pynput). Статусы `ok`/`warning`/`blocked`; только `blocked` запрещает запуск.
- GUI: панель «Проверить готовность» под подтверждением Real обновляется при вводе; «Запустить» при наличии блокирующих пунктов показывает локализованный список причин и не создаёт runtime. `build_runtime` дополнительно закрывает уже созданный захват, если инициализация фокуса/контроллера не удалась.
- При потере фокуса/паузе/стопе/аварийной остановке/исключении движок и `ControllerDiagnostics` вызывают `release_all()`; удерживаемые клавиши отпускаются.

### 17.2 Контроллер и движение

- `controller/movement.py`: `DIRECTION_KEYS` (`w/s/a/d`) и `CAMERA_KEYS` (`left/right/up/down`) — явные обычные клавиши; `FrameProgressFeedback` сравнивает кадры и возвращает наблюдаемый прогресс/отсутствие изменений (не мировые координаты); `MovementSupervisor` считает шаги без прогресса и определяет застревание. `TargetNavigator` по-прежнему корректирует направление курсора по свежему наблюдению цели каждый tick; таймаут приближения → `StuckError`.
- `controller/diagnostics.py`: `ControllerDiagnostics` — неблокирующая диагностика отдельных действий (`forward/back/left/right/stop/camera_left/camera_right/sequence`): удержание клавиши с отпусканием по `tick(now)`, камера — tap, `stop()` отпускает активную клавишу, очищает очередь и вызывает `release_all()`. `DiagnosticResult.movement_verified` всегда `False`; отправка команды не считается подтверждённым перемещением. CLI: `controller-diagnostic` (реальный режим требует `--allow-real-input`, `--window-title` и фокус выбранного окна).

### 17.3 Механика сбора и приоритеты

- `gather/mechanic.py`: `CollectionMechanic` с явными реализациями `pointer_click` (иллюстративный клик, по умолчанию для совместимости) и `proximity` (без клика, для проверки механики физического приближения). Профиль хранит `collection.mechanic` (`COLLECTION_MECHANICS` в `config/models.py`); старые профили без секции загружаются как `pointer_click`.
- Результат сбора в любом случае проверяется `FrameChangeVerifier`: исчезновение токена без изменения сцены вне его bbox — не подтверждение. Счётчики: `collect_attempts`, `confirmed_collections`, `unconfirmed_collections` (+ алиасы `failed_collect_attempts`, `confirmed_results`, `unconfirmed_results`).
- **Исправление приоритета в событиях**: `_before_target` теперь хранит `Candidate` (а не `Observation`), поэтому события `collect_confirmed`/`collect_unconfirmed` содержат исходные `priority` и `cost` выбранной цели; раньше отсутствие поля давало приоритет 0 в журнале.

### 17.4 Диагностика зрения и сохранение сессий

- `vision/metrics.py: VisionMetricsTracker` — rolling-метрики: `capture_fps` (измеренный темп цикла захвата), `process_fps` (`1 / среднее время OpenCV`), `process_ms`, разрешение, число шаблонов, порог, найдено объектов, пропущенные кадры (переполнение интервала). Используется в `Engine` (с `tick_interval_s`) и `LiveVisionSession`; поля добавлены в `LiveVisionSnapshot` со значениями по умолчанию (обратная совместимость).
- `vision/matcher.py`/`vision/models.py`: `RawMatch.scale` и `Observation.scale` (масштаб шаблона, давший лучшее совпадение) пробрасываются из `TemplateMatcher` через `TemplateTokenDetector`; `Observation.to_dict()` включает `scale` и `bbox`/`center`/`confidence`.
- `vision/diagnostics.py: DiagnosticRecorder` — фоновая очередь (по умолчанию 64 задачи, при переполнении фиксируется `dropped_records` и вызывающий не блокируется). Артефакты сессии: `session.json` (настройки/сводка/классы), `detections.jsonl` (кадр, объекты с bbox/center/confidence/scale, предлагаемая цель, метрики), `events.jsonl`, `journal.jsonl`, опционально `replay_frames/frame_XXXXXX.png` (источник для Replay) и `annotated_frames/` (разметка). PNG пишутся только при явном флаге; `max_frames` ограничивает запись.
- `probe` получил `--record-dir`, `--save-frames`, `--save-annotated`; `LiveVisionSession.add_recorder()/remove_recorder()`; GUI — кнопки «Сохранить кадр», «Запись диагностики», флажок «Сохранять кадры (PNG)», «Экспорт диагностики», «Скопировать журнал», «Очистить журнал», строка метрик зрения.
- `telemetry/export.py`: `export_diagnostics_bundle()` — JSON с окружением, локализованными ограничениями, статистикой, метриками, профилем и структурированным журналом.

### 17.5 Журнал

- `EngineEvent` получил `wall_time`; `Translator.journal_prefix()` выводит `[ЧЧ:ММ:СС]` и уровень `[ИНФО]`/`[ВНИМАНИЕ]`/`[ОШИБКА]`; `event_level()` относит `fault/error` к ошибкам, `collect_unconfirmed/waiting_for_focus/target_lost` и аварийную остановку — к предупреждениям. `EventJournal`/JSONL-формат и технические поля не изменены.

### 17.6 Калибровка и оценка

- `navigation/calibration.py`: `build_calibration_report()` проверяет маршруты в `fields.json` и наличие PNG-ориентиров в `assets/landmarks/`, перечисляет некалиброванные маршруты и конкретные материалы (разрешённый сервер, ориентиры, записи пеших/пушечных маршрутов, кадры сбора до/после, размеченный датасет). Новые поля по-прежнему добавляются через `config/data/fields.json`.
- `vision/evaluation.py`: загрузка аннотаций JSON, one-to-one сопоставление по типу и IoU, TP/FP/FN, precision/recall/F1, per-class, false positives, missed, время обработки (mean/median/p95/FPS). `tools/evaluate_vision.py` и CLI `evaluate-vision` не меняют параметры распознавания, только измеряют выбранные.

### 17.7 Проверки

- Автотесты: 222 (187 исходных + 35 новых v0.2.2) на исходниках и в frozen-тест-раннере. Реальный ввод/MSS в тестах не используется: real-runtime проверяется с подменёнными адаптерами; pynput — через fake-объекты. Реальное практическое тестирование в Roblox остаётся за пользователем.

## 18. Исправления реального управления и производительности (0.2.3)

По диагностическому JSON реального запуска (1920×1080, 50 шаблонов, 0.75 FPS, 1336.61 мс/кадр, 520 пропущенных кадров) подтверждены причины ложных успехов: `TargetNavigator` двигал курсор мыши и считал достижением цели попадание курсора в экранную координату, затем `pointer_click` кликал; персонаж при этом не перемещался. Маршрут `dandelion_field_walk` с `arrival_landmark: null` считал прибытием завершение последовательности клавиш. При 1.3 с/кадр токены успевали смещаться/меняться, а проверка сбора по одному кадру «исчезла + изменилась сцена» давала ложные подтверждения. Постоянные переключения целей происходили из-за `current_lost` между медленными кадрами (без трекинга и с `stale_after_ms=1000`).

### 18.1 Контроллер и журналирование

- `controller/observed.py: InstrumentedController` оборачивает любой `Controller` (внутри `Engine` используется `_control`, публичный `engine.controller` остаётся исходным) и пишет `controller_command` на каждое `move_mouse_to/click/key_down/key_up/tap_key/release_all` с фазой, ошибкой, удерживаемыми клавишами и длительностью удержания (`duration_ms`). Ошибки не скрываются и пробрасываются.
- `Engine._on_controller_command` добавляет структурированное событие в журнал/JSONL и счётчик `controller_commands`. Команда контроллера — факт отправки, а не подтверждение движения.

### 18.2 Движение персонажа с обратной связью (`navigation/movement.py`)

- `MovementSettings` в `config/models.py` (`profiles` JSON -> `movement`): `calibrated` (по умолчанию `false`), `player_anchor` (нормированные `x,y`), `camera_heading` (`screen_relative`), `arrive_radius_px`, `arrive_confirm_frames` (по умолчанию 2), `pulse_ms`, `max_pulses`, `stuck_after_pulses`, `min_progress_px`, `approach_timeout_ms`. Старые профили без секции загружаются некалиброванными.
- `CharacterMover` активируется в `Engine(vision_movement=True)` (RuntimeOptions `mode="real"` по умолчанию; можно переопределить `vision_movement`). Без калибровки поднимает `MovementCalibrationError` (`fault=movement_uncalibrated`) до отправки клавиш. При калибровке выбирает W/A/S/D по вектору от `player_anchor` к центру цели, отправляет импульсы через `_control.key_down`, отпускает по `pulse_ms` на следующем свежем кадре, считает прогресс по уменьшению расстояния (`min_progress_px`), прибытие — только после `arrive_confirm_frames` последовательных свежих кадров в радиусе. Нет прогресса N импульсов/таймаут/лимит импульсов → `MovementNoProgressError` (`fault=movement_stuck`) с освобождением клавиш; потеря цели/`pause`/`stop`/`emergency` → `abort()` и освобождение клавиш.
- События: `movement_command` (ключи, `pulse_ms`, `movement_verified=False`), `movement_progress`/`movement_no_progress`, `target_reached` (с `approach_confirmed=True` и координатами персонажа/цели/дистанцией). Курсор мыши при движении не используется; только после подтверждённого прибытия и только для механики `pointer_click` курсор перемещается в экранную точку цели.
- Старый `TargetNavigator` остаётся для Simulation/Replay и обратной совместимости; в Real он больше не используется.

### 18.3 Навигация и тестовые режимы

- `Engine(require_visual_arrival=True)` (Real-режим): маршрут с `arrival_landmark is None` отклоняется до отправки клавиш (`fault=route_unverified`, счётчик `route_unverified`); маршрут с ориентиром завершает шаги только ожиданием ориентира, при таймауте — `orientation_lost`, событие `navigation_arrived` без ориентира не публикуется.
- `Engine.start(profile, start_at_field=True)` и `RuntimeOptions.start_at_field`/CLI `--start-at-field` — тестовый сбор на текущем поле без навигации: переходы `IDLE -> NAVIGATING -> FARMING` с reason `start_at_field`, событие `field_session_started`, ни одной клавиши навигации не отправляется.
- `single_target=True`/`--single-target` — после первого `collect_confirmed`/`collect_unconfirmed` сессия переходит в `STOPPED` (`stopped` с `single_target=True`, `outcome`), удобно для теста одного токена.

### 18.4 Строгая проверка сбора

- В `vision_movement`-режиме `verify_min_absence_frames = max(2, profile.verify_min_absence_frames)`: после действия сбора цель должна отсутствовать на нескольких последовательных свежих кадрах и сцена — измениться вне bbox цели. Промежуточные кадры публикуют `verify_pending` и остаются в `VERIFYING`; один кадр исчезновения или только изменение сцены не подтверждают сбор. Если цель снова видна — `collect_unconfirmed` (`target_still_visible`).
- `collect_confirmed` в строгом режиме содержит `approach_confirmed=True` и `absence_frames`; события `collect_attempt`/`collect_confirmed`/`collect_unconfirmed` сохраняют приоритет `Candidate`. Регрессионные тесты подтверждают отсутствие подтверждений при неподвижном персонаже (`movement_stuck`), некалиброванном движении, естественном исчезновении цели и одиночном кадре до подтверждения.

### 18.5 Ускорение компьютерного зрения

- `vision/matcher.py`: адаптивный coarse-поиск (`adaptive_coarse=True`, `target_coarse_px=20` по умолчанию): каждый масштабированный шаблон приводится к примерно постоянному coarse-размеру, поэтому крупные шаблоны (до 657 px) ищутся на сильно уменьшенном кадре; coarse-кадры разных коэффициентов кэшируются на время кадра; подготовленные шаблоны/маски/grayscale создаются один раз при инициализации. `TemplateMatcher.match_tracked()` повторно ищет один шаблон в малом ROI вокруг предыдущего bbox.
- `vision/detectors.py: TemplateTokenDetector`: `roi` (нормированный прямоугольник) и `exclude_regions` (список нормированных прямоугольников HUD/исключений), координаты всегда возвращаются в пикселях полного кадра; `tracking` с `full_scan_interval` (по умолчанию 10), `search_margin_px=48`, `track_threshold_margin=0.03`, `max_missed_frames=1`; трекам присваивается `track_id`, который сохраняется в `Observation.to_dict()`; полное сканирование раз в N кадров и при отсутствии треков, между ними — только локальный трекинг. `build_token_detector` передаёт ROI/исключения/трекинг из профиля.
- `engine/pipeline.py: LatestFramePipeline`: отдельные потоки захвата и распознавания, единственный слот `pending` (новый кадр перезаписывает непроцессированный, счётчик `skipped_frames`/`missed_frames`), последний готовый `PipelineSnapshot` читается без блокировки; ошибки захвата/распознавания публикуются без падения потока. `LiveVisionSession.start()` теперь использует этот конвейер; `process_once()` оставлен для детерминированных тестов. `EngineRunner` использует фиксированное расписание без добавления полного `tick_interval_s` после медленного кадра; GUI Real/Simulation использует `tick_interval_s=0.02`, CLI `--tick-ms` по умолчанию 20.
- `Observation`/`RawMatch`: `scale`, `track_id`; в GUI список объектов показывает `bbox` и масштаб.

### 18.6 AI Gather

- `TargetSelector._same_target` при наличии `track_id` у обоих кандидатов сравнивает id трека (цель, сместившаяся по экрану, не теряется между кадрами); без трекинга остаётся прежняя проверка по расстоянию.
- `set_processing_latency_ms()`: эффективный `stale_after_s = max(base_stale_after_s, (processing_latency_ms + 250)/1000)`. `Engine.tick` штампует кадр временем начала захвата, выбирает наблюдения по времени завершения обработки и передаёт реальную задержку; свежий кадр не отбрасывается из-за 1.3 с обработки, а старые наблюдения с истёкшим временем по-прежнему исключаются. Приоритеты, `switch_margin`, `min_switch_interval_ms` и логика `current_lost` сохранены.

### 18.7 GUI и локализация

- Добавлена группа «Тесты и калибровка»: поля «Позиция персонажа (x,y 0..1)» и «ROI распознавания (x,y,w,h 0..1)», кнопки «Применить калибровку» (валидация, сохранение в профиль, перевод `movement.calibrated=true`), «Тест перемещения» (без калибровки отказ с причиной, с калибровкой — пробный импульс с явным «перемещение НЕ подтверждено»), «Тест сбора одного токена», «Сбор на текущем поле», «Калибровка камеры» (пробный поворот + инструкция), «Калибровка маршрута» (отчёт `logs/diagnostics/route_calibration_<field>.json`).
- В панели состояния строка «Персонаж · Цель · Команда · Причина»: обновляется по событиям `controller_command`, `movement_command`, `movement_progress/no_progress`, `target_reached`, `target_lost`, `fault`; показывает координаты персонажа/цели, последнюю команду и локализованную причину отсутствия движения. Все новые строки добавлены в `i18n/strings.py` (ru_RU/en_US), включая события `field_session_started`, `controller_command`, `movement_*`, `target_reached`, `verify_pending`, `stopped_single_target` и причины `route_unverified`, `movement_uncalibrated`, `movement_stuck`, `movement_pulse_started`, `within_arrive_radius`.
- `Translator.format_event` форматирует новые события; уровни: `movement_no_progress`/`verify_pending` — предупреждения.

### 18.8 Проверки 0.2.3

- Автотесты: **239** (222 предыдущих + 17 новых в `tests/test_v023.py` и `tests/test_v023_gui.py`): модели/совместимость профилей, логирование контроллера и длительностей, трекинг/ROI/исключения/координаты, `LatestFramePipeline` (последний кадр, перезапись, ошибки, остановка), гистерезис по `track_id` и латентность stale, полный CV-цикл движения к цели с подтверждением 2 кадров, отказ без калибровки, неподвижный персонаж → `movement_stuck`, потеря цели, естественное исчезновение, `single_target`, `route_unverified`, `start_at_field` и GUI-калибровка/кнопки/локализация.
- Замеры синтетического 1920×1080 (50 шаблонов, 25 кадров, 1 токен, `tools/benchmark_vision.py`): до оптимизации в нашей среде полный кадр ~1675 мс (пользовательская диагностика: 1336.61 мс, 0.75 FPS); после: полный скан ~403 мс, трекинг ~6.1 мс, среднее 53.8 мс (18.6 FPS) по всему кадру; с ROI 0.05,0.12,0.90,0.78 и исключением HUD: полный скан ~294 мс, среднее 41.1 мс (24.3 FPS). Это синтетический замер скорости, не точность и не гарантия FPS в реальном Roblox.


## 19. CV-02 (0.2.4): распознавание всех токенов и наблюдаемость

- **Каталог и валидация**: `TemplateTokenDetector.from_catalog()` загружает выбранные PNG, проверяет файл, пишет `load_errors` (повреждённые/нечитаемые шаблоны исключаются с диагностикой) и `loaded_token_ids`. `selected_token_ids(catalog, profile)` реализует фильтр `detection.token_filter`: `all` — все включённые типы, `single` — один токен для диагностики; пустой фильтр даёт `EmptyTokenDetector` без исключений. Внутренние ID и локализованные имена разделены (`Translator.token_name`).
- **Конкуренция классов**: `TemplateMatcher` сравнивает перекрывающиеся кандидатов разных классов; при разнице score меньше `ambiguity_margin` матч получает `ambiguous=True`, `runner_up`, `margin` и не выдаётся за уверенное имя. `Observation.status` — `candidate`/`confirmed`/`ambiguous`/`lost`.
- **Временная стабильность**: `TemplateTokenDetector` подтверждает класс после `confirm_frames` совпадений, не переключает подпись мгновенно (нужно `label_switch_frames` подтверждений нового класса, промежуточно — `ambiguous`), сохраняет `track_id` при смещении и выдаёт потерянные треки отдельно (`lost_observations`, TTL `lost_ttl_frames`) только для диагностики, не для AI Gather.
- **Overlay (`ui/overlay.py`)**: прозрачное click-through окно (`WindowTransparentForInput`, `WindowDoesNotAcceptFocus`, `WA_TransparentForMouseEvents`, `WA_ShowWithoutActivating`), геометрия пересчитывается через DPR и origin кадра (мультимониторные отрицательные координаты поддержаны); цвета: зелёный confirmed, жёлтый candidate, оранжевый ambiguous, серый lost. На Windows вызывается `SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE)`; если исключить окно из захвата не удалось, overlay скрывается и используется встроенный предпросмотр. На macOS сохранена Qt-архитектура; платформенные ограничения отражаются в `overlay_support()`.
- **Встроенный предпросмотр (`ui/preview.py`, `vision/annotate.py`)**: `PreviewLabel` с `fit_rect`/`widget_to_frame`/`frame_rect_to_widget` (letterbox-отступы и соотношение сторон), клик выбирает объект, drag выделяет область для пропущенного токена. `annotate_frame` рисует локализованное имя, уверенность, статус, Track ID, масштаб и подсветку выбранного bbox.
- **Уведомления (`ui/notifications.py`)**: `DetectionNotifier` уведомляет только `confirmed`, не повторяет один `track_id`, ограничивает частоту (`min_interval_s`), поддерживает фильтр разрешённых типов и отключение; GUI показывает баннер и журнал обнаруженных объектов (без всплывающего окна на кадр).
- **Разметка (`vision/annotation.py`)**: `AnnotationSession` сохраняет исходный PNG (`images/`), размеченный PNG (`annotated/`) и `annotations.json`; предсказания детектора не считаются эталоном до подтверждения/исправления; поддержаны `accept_detection`, `reject_detection`, `relabel_detection`, `add_manual_object`, `remove_object`, экспорт датасета для `evaluate-vision`. `vision/evaluation.py` дополнен `confusion_matrix` (ошибки класса, `<missed>`, `<false_positive>`).
- **Профилирование**: `VisionMetricsTracker`/`Engine`/`LatestFramePipeline`/`LiveVisionSession` учитывают `p95_ms`, `full_scan_ms`, `tracking_ms`, `roi_used`, `class_counts`, `missed_frames`, capture/detection FPS; GUI выводит строку профилирования.
- **GUI-вкладки**: `QTabWidget` — «Обзор», «Компьютерное зрение», «Управление», «Автофарм», «Диагностика»; существующие элементы сохранены (кнопки запуска остаются вверху), настройки OpenCV/фильтр/Overlay/уведомления/разметка — во вкладке CV, логи/журнал обнаружений — в «Диагностике». Все новые строки локализованы ru_RU/en_US.
- **Проверки**: 251 автотест (239 предыдущих + 12 в `tests/test_cv02.py`).
