# Changelog

Все заметные изменения проекта Phoenix / Bees Farm Macro.

## [0.1.0] — 2026-12-23

Первая версия MVP по ТЗ `Bees_Farm_TZ_v0.2` (backend-first, минимальный GUI).

### Добавлено

- **Ядро (`engine/`)**: конечный автомат состояний с историей и `force_stop`; синхронный `Engine` с детерминированным `tick()`; фоновый `EngineRunner` с очередью команд, wake-событием и безопасным `shutdown`; runtime-сборка для режимов `simulate`, `replay`, `real`; CLI (`simulate`, `replay`, `run`, `gui`, `catalog`); синтетический мир `SyntheticWorld` с рендером реальных PNG из `assets/`.
- **Захват (`capture/`)**: `Frame`, `MSSScreenCapture`, `SequenceFrameCapture`, `CallableCapture`, `RecordedFramesCapture`; Unicode-безопасное чтение изображений; мониторинг фокуса: Windows (ctypes/Win32), macOS (PyObjC/AppKit), Linux (xdotool, экспериментально), `AlwaysFocusedMonitor` для replay/тестов.
- **Зрение (`vision/`)**: автоматический реестр 50 PNG из `assets/`; `TemplateMatcher` с alpha-маской, `TM_SQDIFF_NORMED`, многомасштабным поиском, coarse-to-fine (grayscale coarse → grayscale/цветовое уточнение ROI), IoU NMS; `TemplateTokenDetector`; `TemplateLandmarkDetector` (`assets/landmarks/`); `annotate_frame`; Unicode-безопасные `imread/imwrite`.
- **AI Gather (`gather/`)**: `TargetSelector` (приоритет 0–100, отключение типов, порог уверенности, stale-фильтр, стоимость по расстоянию до якоря, tie-break по уверенности, `switch_margin`, `min_switch_interval_ms`, обработка потери текущей цели); `FrameChangeVerifier` (подтверждение только по исчезновению + изменению сцены вне bbox цели).
- **Навигация (`navigation/`)**: `select_route` (walk/cannon, fallback и ошибки отсутствия маршрута); неблокирующий `RouteNavigator` (`tap/hold/wait/click`), раннее прибытие по landmark, таймауты → `OrientationLostError`, suspend/resume со сдвигом дедлайна, abort; `TargetNavigator` с ограничением шага и коррекцией; защита от застревания по таймауту.
- **Управление (`controller/`)**: `Controller` ABC, `SimulatedController` (запись действий, удержания, инъекция ошибок), `PynputController` (ленивый импорт, маппинг клавиш/кнопок, отслеживание удерживаемых клавиш, `release_all` с попыткой освободить всё даже при ошибке).
- **Безопасность сессии**: освобождение ввода при pause/stop/emergency/fault; `PAUSED → RECOVERING → STOPPED`; потеря фокуса, недоступность/ошибка захвата, ошибка ввода, потеря ориентира, застревание, невалидный переход и внутренние ошибки → безопасная остановка; ограниченные повторы сбора (`max_collect_attempts`, `retry_cooldown_ms`, забывание после исчезновения дольше stale); подтверждённые и неподтверждённые сборы учитываются раздельно.
- **Конфигурация (`config/`)**: dataclass-модели, строгая валидация, `Catalog` с автообнаружением новых шаблонов, `ProfileStore` с атомарной записью и нормализацией, `config/data/fields.json` с иллюстративными маршрутами; примеры `profiles/default.json`, `profiles/mass_gather_example.json`.
- **Телеметрия (`telemetry/`)**: JSONL-журнал событий (`EventJournal`), счётчики сессии (`SessionStats`), логирование с ротацией.
- **Roblox API (`roblox_api/`)**: опциональный read-only клиент Open Cloud v2 (`get_universe`, `get_place`) через HTTPX; без gameplay-методов и без зависимости движка.
- **GUI (`ui/`)**: минимальное окно PySide6 с выбором поля, переключателем пушки, таблицей токенов (вкл./приоритет), кнопками Старт/Пауза/Продолжить/Стоп/Аварийная остановка, статусом, счётчиками, предпросмотром CV, списком обнаруженных объектов, журналом, сохранением/загрузкой профиля; потокобезопасный Qt Signal мост; остановка при закрытии.
- **Тесты (`tests/`)**: 144 теста (модульные, интеграционные, offscreen GUI, полный цикл с реальным OpenCV на синтетическом мире, `probe`, grace-период фокуса, HTTPX MockTransport для Roblox API). Прогон на Windows/Python 3.14.5: `144 passed`.
- **Безопасная диагностика реального экрана**: `engine/probe.py` + CLI `probe` — MSS-захват и OpenCV-детекция без создания контроллера и без отправки ввода; вывод обнаружений, остановка при потере фокуса, аннотированный снимок (`--snapshot`), стартовый grace-период (`--startup-grace-ms`, по умолчанию 5 с), чтобы успеть переключиться из терминала в окно игры.
- **Grace-период фокуса в движке**: `Engine(..., focus_grace_s)` и `--focus-grace-ms` для реального режима — до первого получения фокуса движок не захватывает кадры и не отправляет ввод; после первого фокуса потеря фокуса по-прежнему останавливает сессию немедленно.
- **Автономный запускатель тестов для Windows**: `run_tests.py` + `phoenix_tests.spec`; собран однофайловый `dist\phoenix-tests.exe` (~115 МБ), не требующий Python/venv. Запуск без аргументов (двойной клик) прогоняет все 144 теста и ждёт Enter; `-q`, `-k ...`, `--no-pause` поддерживаются. Проверено: `dist\phoenix-tests.exe -q` → **144 passed** (код 0).
- **Документация**: `README.md`, `ARCHITECTURE.md`, `docs/CONFIGURATION.md`, `docs/TESTING.md`, `docs/PLATFORMS.md`, `docs/ROBLOX_API.md`, этот `CHANGELOG.md`; `pyproject.toml`, `requirements*.txt`, `tools/benchmark_vision.py`, `phoenix_macro.spec`, `main.py`.

### Проверено

- Windows, Python 3.14.5, зависимости: numpy 2.5.5, opencv-python 5.1.0.95, PySide6 6.12.1, mss 10.2.0, pynput 1.8.2, httpx 0.29.0, pytest 9.2.0.
- `python -m engine.cli simulate` (исходники): полный цикл, 4 подтверждённых сбора, 0 ошибок, код 0.
- Сборка PyInstaller для Windows (`pyinstaller --noconfirm --clean phoenix_macro.spec`) и запуск `dist\phoenix-macro\phoenix-macro.exe simulate --duration 20 --no-log-file --no-journal`: 4 подтверждённых сбора, 0 ошибок, код 0.
- Сборка и запуск автономного тест-раннера: `dist\phoenix-tests.exe -q` → 144 passed, код 0.
- `python -m pytest -q`: 144 passed.
- Offscreen GUI-тесты (без реального экрана).

### Не проверено / ограничения

- Реальная игра Roblox, правила режима, реальные маршруты, механика сбора и эффекты токенов не проверялись. Маршруты/клавиши/порог 0.90 — предварительные заготовки.
- Точность распознавания на реальных размеченных кадрах не измерялась; есть только синтетические кадры/записи.
- Реальный OS-ввод через pynput и реальный захват MSS не тестировались автотестами (только fake backend/логика).
- macOS-адаптеры (MSS, pynput, PyObjC-фокус) и PyInstaller-сборка под macOS не запускались; Linux-адаптеры экспериментальные и не запускались.
- Опциональный `RobloxOpenCloudClient` проверен только через `httpx.MockTransport`; живой Open Cloud не вызывался.
- Автоматического возврата к улью/переработки/учёта вместимости инвентаря нет (по ТЗ не согласовано).
- PyInstaller-сборка подписывается/нотаризуется вручную; в репозиторий бинарники не добавляются.
