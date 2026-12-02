"""Allow running via `python -m ddo_offline`."""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
