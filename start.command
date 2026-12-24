#!/usr/bin/env bash
# macOS double-click launcher. Keeps Terminal open if startup fails.
cd "$(dirname "$0")" || exit 1
./start.sh "$@"
status=$?
if [ "$status" -ne 0 ]; then
    echo
    read -r -p "Нажмите Enter, чтобы закрыть окно..." _
fi
exit "$status"
