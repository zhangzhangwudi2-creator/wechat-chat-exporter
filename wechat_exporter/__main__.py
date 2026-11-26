"""Module entrypoint: `python -m wechat_exporter`."""
import sys
from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
