"""Compatibility entry for devops."""
import runpy
import sys
from pathlib import Path

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).parent / "devops/recover.py"), run_name="__main__")
else:
    from devops import recover as implementation
    sys.modules[__name__] = implementation
