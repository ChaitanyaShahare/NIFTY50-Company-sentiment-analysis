"""Shared setup for the run scripts: repo root on sys.path, .env loaded, UTF-8 console."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:  # python-dotenv is optional at runtime
    pass

# -h / --help for scripts without argparse: print the calling script's docstring.
import __main__  # noqa: E402

_main_file = getattr(__main__, "__file__", None)
_main_src = Path(_main_file).read_text(encoding="utf-8", errors="ignore") if _main_file else ""
if {"-h", "--help"} & set(sys.argv[1:]) and "ArgumentParser" not in _main_src:
    print((__main__.__doc__ or "No help available.").strip())
    sys.exit(0)
