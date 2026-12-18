"""Compatibility entry for the pinned GitHub cache."""
import argparse
from demo_resources import ensure
if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    ensure(parser.parse_args().check,profile="delivery")
