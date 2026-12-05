"""Shared setup for the run scripts: repo root on sys.path, .env loaded, UTF-8 console."""
import sys
from pathlib import Path


def setup() -> Path:
    """Configure sys.path, UTF-8 console streams, .env loading, and -h docstring fallback."""
    root = Path(__file__).resolve().parents[2]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    try:
        from dotenv import load_dotenv
        load_dotenv(root / ".env")
    except ImportError:  # python-dotenv is optional at runtime
        pass

    import __main__

    main_file = getattr(__main__, "__file__", None)
    main_src = Path(main_file).read_text(encoding="utf-8", errors="ignore") if main_file else ""
    if {"-h", "--help"} & set(sys.argv[1:]) and "ArgumentParser" not in main_src:
        print((__main__.__doc__ or "No help available.").strip())
        sys.exit(0)
    return root
