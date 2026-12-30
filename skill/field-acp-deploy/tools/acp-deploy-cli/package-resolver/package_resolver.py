#!/usr/bin/env python3
"""Resolve versioned ACP archives from a public manifest and internal browser.

The manifest contains archive names only. The internal package browser is the
only download source used by this tool; signed external URLs are never saved.
"""
from __future__ import annotations

import argparse
import json
import re
import urllib.parse
import urllib.request
from pathlib import Path


def manifest_names(path: Path) -> set[str]:
    names = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        value = line.strip()
        if value and not value.startswith("#") and re.fullmatch(r"[^/\s]+\.(?:tgz|tar)", value):
            names.add(value)
    if not names:
        raise ValueError(f"清单没有 archive 名：{path}")
    return names


def archive_metadata(archive: str) -> dict[str, str]:
    """Return the internal package name, architecture and version series.

    The browser stores normal ACP packages below ``<name>/v<major.minor>/``.
    Build packages are stored below ``<name>/build/`` and are handled by the
    fallback listing search in :func:`resolve_one`.
    """
    value = Path(archive).name
    match = re.match(
        r"^(?P<name>.+?)(?:\.(?P<channel>alpha|stable|fast|latest|beta|rc))?"
        r"(?:\.(?P<arch>amd64|arm64|ALL))?\.v(?P<version>\d+\.\d+(?:\.\d+)?(?:[-+].*)?)"
        r"\.(?P<suffix>tgz|tar)$",
        value,
        re.I,
    )
    if not match:
        return {"name": value.rsplit(".", 1)[0], "series": "", "arch": ""}
    data = match.groupdict()
    version = data.get("version", "")
    data["series"] = ".".join(version.split(".")[:2]) if version else ""
    return {k: (v or "") for k, v in data.items()}


def package_prefix(archive: str) -> str:
    """Return the normal versioned browser prefix for an archive."""
    meta = archive_metadata(archive)
    if meta["series"]:
        return f"{meta['name']}/v{meta['series']}/"
    return meta["name"] + "/"


def internal_listing_url(base: str, archive: str, prefix: str | None = None) -> str:
    query = urllib.parse.urlencode({"bucket": "example-bucket", "prefix": prefix or package_prefix(archive)})
    return base.split("?", 1)[0] + "?" + query


def find_archive(html: str, archive: str, base: str) -> str:
    """Find one exact archive download link in a browser page.

    The page has both an object link and a ``?download=1`` link. They refer to
    one object and are deliberately normalised to the download link. Checksum
    files and similarly named versions never satisfy the exact basename test.
    """
    candidates = []
    for href in re.findall(r"(?:href|data-url)=[\"']([^\"']+)[\"']", html, re.I):
        decoded = urllib.parse.unquote(href)
        parsed = urllib.parse.urlparse(decoded)
        if Path(parsed.path).name != archive:
            continue
        object_url = urllib.parse.urljoin(base.split("?", 1)[0], decoded)
        object_parts = urllib.parse.urlsplit(object_url)
        candidates.append(urllib.parse.urlunsplit((object_parts.scheme, object_parts.netloc, object_parts.path, "download=1", "")))
    if not candidates:
        # Some listing responses render object paths as plain text.
        # Match a complete path. A .tgz.sig alone must not invent a .tgz URL.
        for token in re.findall(r"""[^\s"'<>]+""", html):
            if token == archive or token.endswith("/" + archive):
                candidates.append(urllib.parse.urljoin(base, token))
    unique = sorted(set(candidates))
    if len(unique) != 1:
        raise ValueError(f"内网仓库未找到唯一 archive：{archive}，候选数={len(unique)}")
    return unique[0]


def resolve_one(archive: str, base: str, timeout: int = 30, *, open_listing=None) -> tuple[str, str]:
    """Resolve one archive, including build-package fallback listings."""
    meta = archive_metadata(archive)
    prefixes = [package_prefix(archive)]
    if meta["name"] + "/" not in prefixes:
        prefixes.append(meta["name"] + "/")
    # Some internal packages use a build directory instead of ACP versioning.
    if "build/" not in prefixes:
        prefixes.append(meta["name"] + "/build/")
    found: list[tuple[str, str]] = []
    for prefix in prefixes:
        listing = internal_listing_url(base, archive, prefix)
        with (open_listing or urllib.request.urlopen)(listing, timeout=timeout) as response:
            html = response.read().decode("utf-8", "replace")
        try:
            found.append((listing, find_archive(html, archive, base)))
        except ValueError:
            continue
    urls = sorted({url for _, url in found})
    if len(urls) != 1:
        raise ValueError(f"内网仓库未找到唯一 archive：{archive}，候选数={len(urls)}")
    listing = next(listing for listing, url in found if url == urls[0])
    return listing, urls[0]


def listing_archives(html: str) -> list[tuple[str, str]]:
    """Return ``(archive, object path)`` entries shown on one browser page."""
    entries: dict[str, str] = {}
    for href in re.findall(r"(?:href|data-url)=[\"']([^\"']+)[\"']", html, re.I):
        decoded = urllib.parse.unquote(href)
        parsed = urllib.parse.urlparse(decoded)
        archive = Path(parsed.path).name
        if not re.fullmatch(r"[^/\s]+\.(?:tgz|tar)", archive):
            continue
        entries[archive] = parsed.path
    return sorted(entries.items())


def version_sort_key(value: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", value))


def resolve(archives: list[str], base: str, timeout: int = 30) -> dict:
    result = {"base": base.split("?", 1)[0], "archives": []}
    for archive in archives:
        listing, url = resolve_one(archive, base, timeout)
        result["archives"].append({"archive": archive, "listingUrl": listing, "url": url})
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--archive", action="append", default=[])
    parser.add_argument("--base", default="https://packages.invalid/?bucket=example-bucket")
    parser.add_argument("--output", required=True)
    parser.add_argument("--resolve", action="store_true")
    parser.add_argument("--download-dir", default="", help="解析后把 exact archives 下载到目录")
    parser.add_argument("--select-component", action="append", default=[], help="按清单唯一选择组件包，格式 component[:series[:arch]]")
    args = parser.parse_args()
    names = manifest_names(Path(args.manifest))
    selected = []
    for value in args.select_component:
        parts = value.split(":")
        component, series = parts[0], parts[1] if len(parts) > 1 and parts[1] else ""
        arch = parts[2] if len(parts) > 2 and parts[2] else "amd64"
        selected.append((component, series, arch))
    archives = list(args.archive)
    for component, series, arch in selected:
        matches = []
        for filename in names:
            meta = archive_metadata(filename)
            if meta["name"] == component and meta["arch"] == arch and (not series or meta["series"] == series):
                matches.append(filename)
        if len(matches) != 1:
            raise SystemExit(f"下载清单中 {component} 匹配数量为 {len(matches)}，停止选版")
        archives.extend(matches)
    archives = sorted(set(archives or names))
    unknown = sorted(set(archives) - names)
    if unknown:
        raise SystemExit("清单不存在 archive：" + ", ".join(unknown))
    payload = resolve(archives, args.base) if args.resolve else {"base": args.base.split("?", 1)[0], "archives": [{"archive": x, "listed": x in names} for x in archives]}
    if args.download_dir and args.resolve:
        target = Path(args.download_dir); target.mkdir(parents=True, exist_ok=True)
        for item in payload["archives"]:
            destination = target / item["archive"]
            urllib.request.urlretrieve(item["url"], destination)
            item["downloadedTo"] = str(destination)
    Path(args.output).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
