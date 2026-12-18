"""Generate a release-specific inventory from installer/res/product.yaml."""
import json
from pathlib import Path
import re
import sys
import yaml


def extract(path):
    product = yaml.safe_load(Path(path).read_text())
    version = product["productVersion"]
    if not re.fullmatch(r"v\d+\.\d+\.\d+", version):
        raise ValueError(version)
    result = dict(productVersion=version, commitId=product["commitId"],
                  source="installer/res/product.yaml", components={}, catalog={})
    for component in product["components"]:
        name = component["name"]
        defaults = [c for c in component["channels"] if c.get("defaultChannel") is True]
        if len(defaults) != 1 or name in result["components"] or name in result["catalog"]:
            raise ValueError(name + " 默认渠道或组件标识不唯一")
        channel, = defaults
        entry = {k: channel.get(k) for k in ("version","channel","categories","repository","catalogSource")}
        entry["kind"] = component["packageType"]
        key = "components" if "core" in (entry["categories"] or []) else "catalog"
        result[key][name] = entry
    return result


if __name__ == "__main__":
    index = extract(sys.argv[1])
    target = Path(__file__).with_name("core-" + index["productVersion"][1:] + ".json")
    target.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n")
    print(target, len(index["components"]), len(index["catalog"]))
