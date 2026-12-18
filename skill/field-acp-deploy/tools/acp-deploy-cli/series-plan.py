#!/usr/bin/env python3
"""Show version-specific local steps or check an exact deployment."""
import argparse
import json
from acp_deploy_common.series_plan import plan, preflight

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--delivery", action="store_true")
    args = parser.parse_args()
    try:
        output = preflight(args.version, delivery=args.delivery) if args.check or args.delivery else plan(args.version)
    except (ValueError, FileNotFoundError) as exc:
        parser.error(str(exc))
    print(json.dumps(output, indent=2, ensure_ascii=False))
