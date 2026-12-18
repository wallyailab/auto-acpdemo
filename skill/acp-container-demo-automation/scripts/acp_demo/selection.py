from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List


class SelectionError(ValueError):
    pass


def load_selection(path: str) -> Dict[str, Any]:
    file_path = Path(path).expanduser().resolve()
    if not file_path.exists():
        raise SelectionError(f"选择文档不存在: {file_path}")
    rows: List[Dict[str, Any]] = []
    section = ""
    in_table = False
    for line_number, line in enumerate(file_path.read_text(encoding="utf-8").splitlines(), 1):
        if line.startswith("## "):
            section = line[3:].strip()
        line = line.strip()
        if not line.startswith("|"):
            in_table = False
            continue
        if line.startswith("|---"):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if cells[:2] == ["选择", "功能"]:
            in_table = True
            continue
        if not in_table or all(c.strip(":- ") == "" for c in cells):
            continue
        if len(cells) != 6 or cells[0] not in {"0", "1"}:
            raise SelectionError(f"第 {line_number} 行应有六列，选择值只能为 0 或 1")
        feature, resource, priority, focus, tags = cells[1:]
        rows.append({"line": line_number, "section": section, "selected": cells[0] == "1", "feature": feature, "resource": resource, "priority": priority, "focus": focus, "dependency_tags": [tag.strip() for tag in tags.split("、") if tag.strip()]})
    if not rows:
        raise SelectionError("选择文档中没有找到带 0/1 选择列的功能表")
    return {"file": str(file_path), "feature_count": len(rows), "selected_count": sum(row["selected"] for row in rows), "features": rows}
