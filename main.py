"""Starts Muse: ``python main.py``."""
import traceback

from muse.app import main


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
