"""Backward-compatible launcher alias for ``python main.py``."""

from run import main

if __name__ == "__main__":
    raise SystemExit(main())
