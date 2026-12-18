"""Compatibility entry for the container dependency installer."""
import runpy
from pathlib import Path

if __name__ == "__main__":
    runpy.run_path(str(Path(__file__).parent / "container/global-demo.py"), run_name="__main__")
