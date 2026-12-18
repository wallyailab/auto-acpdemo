"""Compare declared fields only, ignoring server defaults and generated metadata."""
import base64
from decimal import Decimal, InvalidOperation
import re


def quantity(value):
    match = re.fullmatch(r"([0-9.]+)(m|Ki|Mi|Gi|Ti|k|M|G|T)?", str(value))
    if not match:
        return value
    scales = {None: 1, "m": Decimal("0.001"), "Ki": 1024, "Mi": 1024**2, "Gi": 1024**3,
              "Ti": 1024**4, "k": 1000, "M": 1000**2, "G": 1000**3, "T": 1000**4}
    try:
        return Decimal(match[1]) * scales[match[2]]
    except InvalidOperation:
        return value


def compare(want, have, path):
    if isinstance(want, dict) and isinstance(have, dict):
        for key, value in want.items():
            if key == "acp.autodemo/run-id":
                continue
            yield from compare(value, have.get(key), path + "." + key)
    elif isinstance(want, list) and isinstance(have, list):
        if len(want) != len(have):
            yield path
            return
        named = all(isinstance(x, dict) and x.get("name") for x in want + have)
        if named:
            by_name = {x["name"]: x for x in have}
        for i, value in enumerate(want):
            actual = by_name.get(value["name"]) if named else have[i]
            yield from compare(value, actual, f"{path}[{i}]")
    elif want != have:
        if (".requests." in path or ".limits." in path) and quantity(want) == quantity(have):
            return
        yield path


def differences(expected, actual, autoscaled=False):
    fields = {k: v for k, v in expected.items() if k not in ("apiVersion", "kind", "metadata")}
    if autoscaled and expected["kind"] == "Deployment":
        fields["spec"] = {k: v for k, v in fields["spec"].items() if k != "replicas"}
    if "stringData" in fields and "stringData" not in actual:
        fields["data"] = {k: base64.b64encode(v.encode()).decode() for k, v in fields.pop("stringData").items()}
    return list(compare(fields, actual, expected["kind"] + "/" + expected["metadata"]["name"]))
