# Платформы

## Матрица поддержки

| ОС | Захват | Ввод | Контроль фокуса | Статус |
|---|---|---|---|---|
| Windows | MSS (`MSSScreenCapture`) | pynput (`PynputController`) | Win32 `GetForegroundWindow` + `GetWindowTextW` (ctypes) | **Backend и offscreen GUI протестированы** в среде разработки (Windows, Python 3.14.5). Реальный клиент Roblox, реальный MSS-захват и реальный OS-ввод не проверялись |
| macOS | MSS | pynput | `MacOSFocusMonitor` через PyObjC/AppKit (`NSWorkspace.frontmostApplication`) | **Адаптеры реализованы, не запускались** в этой среде (нет macOS). Требуются разрешения и отдельный прогон чек-листа ниже |
| Linux | MSS (X11; на Wayland зависит от compositor/portal) | pynput (X11; Wayland ограничен) | `LinuxFocusMonitor` через `xdotool` (только X11) | **Экспериментально**, без гарантий; тесты платформенных адаптеров не запускались; клиент Roblox официально не гарантируется |

Общая часть (ядро, зрение, приоритеты, профили, журнал, логика безопасности, GUI) не зависит от ОС и покрыта тестами на Windows. Платформозависимый код изолирован в `capture/focus.py`, `capture/sources.py`, `controller/pynput_controller.py`.

## Windows

- Python 3.12+ (проверено на 3.14.5).
- Для реального режима: `pip install -r requirements-dev.txt`; запуск из-под пользователя, чей рабочий стол видит окно игры.
- Фокус: заголовок foreground-окна должен содержать подстроку `--window-title` (например, `Roblox`). Если окно не в фокусе или API вернул пустой заголовок — `focus_lost` → безопасная остановка.
- Захват: `--region left,top,width,height` или монитор по умолчанию (MSS monitor 1). При ошибке захвата — `capture_unavailable` → safe stop.
- Ввод: только при `--allow-real-input`; pynput шлёт обычные OS-события клавиатуры/мыши. Удерживаемые клавиши отслеживаются и отпускаются при паузе/остановке/ошибке.
- Проверено автоматически: `pytest` (187 тестов), включая offscreen GUI (`QT_QPA_PLATFORM=offscreen`), fake-проверку Win32-логики через подмену `_foreground_title`, grace-период фокуса, безопасный `probe`, Live Vision, первый запуск, single-instance, `run.py` и локализацию ru_RU/en_US.
- Локализация проверена визуально по реальным скриншотам окна (Windows platform): русский интерфейс по умолчанию и английский, отсутствие обрезанных подписей; кириллица отображается корректно.
- Реальное открытие окна GUI проверено в графической сессии Windows (окно `Phoenix Macro — Bees Farm MVP` создаётся и видно через EnumWindows) при запуске `run.py --mode simulate`.
- `start.bat` проверен в Windows: находит `.venv`, проверяет зависимости и запускает GUI без консольного окна.
- PyInstaller one-file сборка `PhoenixMacro.exe` (windowed, без консоли) проверена: `dist\PhoenixMacro.exe --mode simulate --skip-first-run --smoke-test-ms 2000` завершается кодом 0.
- PyInstaller one-file сборка тест-раннера Windows проверена: `dist\phoenix-tests.exe -q` → 187 passed (19.04 с внутри exe), код 0.

### Чек-лист ручной проверки Windows (реальная среда/разрешённая игра)

- [ ] Запустить `python -m engine.cli catalog`, убедиться, что загружены 50 токенов и 2 поля.
- [ ] `python -m engine.cli simulate` — 4 подтверждённых сбора, 0 ошибок, код возврата 0.
- [ ] `python -m engine.cli gui --mode simulate` — старт/пауза/продолжение/стоп/аварийная остановка, профиль сохраняется/загружается, предпросмотр и журнал обновляются.
- [ ] В разрешённой тестовой среде: `run --mode real --allow-real-input --window-title <...> --region ...`; проверить захват и фокус; убедиться, что переключение окна вызывает `focus_lost`, освобождение клавиш и `STOPPED`.
- [ ] Проверить, что реальные маршруты/клавиши заменены на подтверждённые (см. `docs/CONFIGURATION.md`).

## macOS

Адаптеры:

- Захват: MSS (нужно разрешение **Screen Recording** для терминала/Python/собранного приложения: System Settings → Privacy & Security → Screen Recording).
- Ввод: pynput (нужно разрешение **Accessibility**: System Settings → Privacy & Security → Accessibility; при необходимости Input Monitoring). Ошибки инициализации/ввода превращаются в `ControllerError`/`ConfigError`.
- Фокус: `MacOSFocusMonitor` использует `NSWorkspace.sharedWorkspace().frontmostApplication()` и сравнивает `localizedName`/`bundleIdentifier` с `--window-title`. Требуется `pip install pyobjc-framework-Cocoa` (extra `.[macos]`).
- PyInstaller: spec `PhoenixMacro.spec` запускается на macOS для сборки windowed one-file `dist/PhoenixMacro` (имя файла зависит от ОС); подпись/нотаризация не автоматизированы.

**Статус:** код написан, но в текущей Windows-среде не исполнялся. Ниже — обязательный чек-лист перед заявлением о поддержке macOS.

### Чек-лист macOS (документированный, требует выполнения на Mac)

- [ ] Создать venv на Python 3.12+, установить `pip install -r requirements-dev.txt && pip install -e ".[macos]"`.
- [ ] `python -m pytest -q` — ожидается прохождение всех тестов; GUI-тесты должны идти с `QT_QPA_PLATFORM=offscreen` (выставляется автоматически).
- [ ] `python -m engine.cli simulate` — полный цикл, 4 подтверждённых сбора, код 0.
- [ ] `python -m engine.cli gui --mode simulate` — проверить кнопки, сохранение/загрузку профиля, предпросмотр.
- [ ] Выдать разрешения Screen Recording и Accessibility; проверить `python -m engine.cli run --mode real --allow-real-input --window-title Roblox --region ...` в разрешённой среде.
- [ ] Проверить, что `frontmostApplication` корректно определяется для клиента Roblox; при смене приложения — `focus_lost`, освобождение клавиш, `STOPPED`.
- [ ] Проверить, что `pynput` реально отправляет ввод только после `--allow-real-input` и освобождает клавиши при остановке.
- [ ] `pyinstaller --noconfirm --clean PhoenixMacro.spec`; запустить `dist/PhoenixMacro --mode simulate --skip-first-run --smoke-test-ms 2000`; при распространении — подписать/нотаризовать.
- [ ] Зафиксировать версию macOS, архитектуру CPU (x86_64/arm64) и результаты в этом файле/CHANGELOG.

## Linux (экспериментально)

- Захват MSS зависит от окружения: X11 обычно работает; Wayland часто требует portal/разрешений и может вернуть ошибку → движок безопасно остановится (`capture_unavailable`).
- `LinuxFocusMonitor` вызывает `xdotool getactivewindow getwindowname`; без `xdotool` или в Wayland `has_focus()` возвращает `False` → безопасная остановка. Автоматического обхода ограничений Wayland нет.
- pynput на Wayland может не получать глобальный ввод; это не исправляется в проекте.
- Клиент Roblox на Linux официально не гарантируется; поддержка не заявляется.
- Ручной чек-лист (X11): `pytest`; `simulate`; `gui --mode simulate`; при наличии `xdotool` — проверка фокуса; при необходимости — реальный режим в разрешённой среде. До выполнения статус — **экспериментальный**.

## Сборка

- PyInstaller не кросс-компилирует: запускать `pyinstaller --noconfirm --clean PhoenixMacro.spec` отдельно на Windows и macOS (и, при необходимости, Linux).
- Spec включает `assets/`, `config/data/`, `profiles/` и скрытые импорты GUI/pynput.
- Готовые бинарники в репозиторий не коммитятся (`.gitignore`: `build/`, `dist/`).
- Статус фактической сборки в текущей среде см. в [CHANGELOG.md](../CHANGELOG.md).
