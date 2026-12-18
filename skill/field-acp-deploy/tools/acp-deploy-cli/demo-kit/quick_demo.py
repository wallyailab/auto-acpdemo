"""Compatibility entry for container."""
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).parent / "container/quick_demo.py"), run_name="__main__")
else:
    from container import quick_demo as implementation
    sys.modules[__name__] = implementation
