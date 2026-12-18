"""Live release page for the ACP delivery pipeline."""
import html
import json
import os
from pathlib import Path

VERSION = "1.0.0"

PAGE = """<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>ACP · 发布验证</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#0a1726;color:#e9f2fa;font-family:system-ui,sans-serif}
main{width:min(880px,90%);margin:10vh auto}header,section,footer{display:flex;align-items:center;justify-content:space-between;gap:18px;flex-wrap:wrap}
header{letter-spacing:2px;font-weight:650}small{letter-spacing:1px;color:#9fb6ce}
section{margin:52px 0 26px;background:linear-gradient(135deg,#163956,#10233b);border:1px solid #244866;border-radius:24px;padding:clamp(24px,6vw,64px)}
h1{font-size:clamp(54px,10vw,112px);margin:8px 0 22px;letter-spacing:-3px}
b{color:#57e2bd}code{font-size:16px;color:#b5cde1;overflow-wrap:anywhere}
footer{color:#a5bcd3;font-size:14px;line-height:2}svg{width:154px}
</style><main><header>ACP / 4.4.2 <b>● 服务在线</b></header>
<section><div><small>当前发布版本</small><h1>v{version}</h1><code>Git · {revision}</code></div>
<svg viewBox="0 0 120 120" fill="none" stroke="#57e2bd" stroke-width="4"><circle cx="60" cy="60" r="53" opacity=".22"/><circle cx="60" cy="60" r="42"/><path d="M39 60l14 14 29-30"/></svg></section>
<footer>GitLab → SonarQube → Nexus → Harbor → ACP <span>Tekton · workload-1</span></footer></main></html>"""

def render(folder, commit):
    folder.mkdir(exist_ok=True)
    page = PAGE.replace("{version}", html.escape(VERSION)).replace("{revision}", html.escape(commit[:12]))
    metadata = {"version": VERSION, "commit": commit}
    (folder / "version").write_text(json.dumps(metadata), encoding="utf-8")
    (folder / "index.html").write_text(page, encoding="utf-8")
    (folder / "healthz").write_text("ok", encoding="utf-8")

if __name__ == "__main__":
    render(Path("/srv/site"), os.environ["RELEASE_COMMIT"])
