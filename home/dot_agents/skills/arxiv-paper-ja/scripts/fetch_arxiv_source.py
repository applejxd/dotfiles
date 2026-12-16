#!/usr/bin/env python3
"""Fetch arXiv metadata, abstract HTML, license info, and source into a local directory."""

from __future__ import annotations

import argparse
import gzip
import io
import json
import re
import tarfile
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath
from typing import Any

ARXIV_ID = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf|html|src)/)?"
    r"(?P<id>(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?)"
    r"(?:\.pdf)?$",
    re.IGNORECASE,
)

LICENSE_URL_RE = re.compile(
    r"https?://(?:arxiv\.org/licenses/|creativecommons\.org/(?:licenses|publicdomain/zero)/)[^\"'\s<>]+",
    re.IGNORECASE,
)

MAX_ARCHIVE_MEMBERS = 4096
MAX_EXTRACTED_BYTES = 200 * 1024 * 1024  # 200 MiB


def parse_arxiv_id(value: str) -> str:
    cleaned = value.strip()
    if "://" in cleaned or "?" in cleaned or "#" in cleaned:
        parsed = urllib.parse.urlsplit(cleaned)
        if parsed.scheme and parsed.netloc:
            cleaned = f"{parsed.netloc}{parsed.path}"
        else:
            cleaned = parsed.path
    match = ARXIV_ID.search(cleaned.rstrip("/"))
    if not match:
        raise ValueError(f"arXiv ID を抽出できません: {value}")
    return match.group("id")


def download(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "arxiv-paper-ja/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


LICENSE_ANCHOR_RE = re.compile(
    r'(?:class=["\'][^"\']*abs-license[^"\']*["\']|rel=["\']license["\'])',
    re.IGNORECASE,
)


def _classify_license_url(url: str) -> tuple[str, str]:
    low = url.lower()
    if "publicdomain/zero/" in low:
        return "CC0 1.0", "allowed"
    if "creativecommons.org/licenses/by-nc-nd/" in low:
        return "CC BY-NC-ND", "forbidden"
    if "creativecommons.org/licenses/by-nd/" in low:
        return "CC BY-ND", "forbidden"
    if "creativecommons.org/licenses/by-nc-sa/" in low:
        return "CC BY-NC-SA", "noncommercial_only"
    if "creativecommons.org/licenses/by-nc/" in low:
        return "CC BY-NC", "noncommercial_only"
    if "creativecommons.org/licenses/by-sa/" in low:
        return "CC BY-SA", "allowed"
    if "creativecommons.org/licenses/by/" in low:
        return "CC BY", "allowed"
    if "arxiv.org/licenses/nonexclusive-distrib/" in low:
        return "arXiv.org perpetual, non-exclusive license 1.0", "forbidden"
    return url, "unknown"


def extract_license(abs_html: bytes) -> dict[str, Any]:
    """abs.html から原著ライセンス URL と再配布可否区分を抽出する。"""
    text = abs_html.decode("utf-8", errors="replace")
    match = None
    anchor = LICENSE_ANCHOR_RE.search(text)
    if anchor:
        tag_start = text.rfind("<", 0, anchor.start())
        start = tag_start if tag_start != -1 else anchor.start()
        end = min(len(text), anchor.end() + 400)
        match = LICENSE_URL_RE.search(text[start:end])
    if match is None:
        match = LICENSE_URL_RE.search(text)
    if not match:
        return {
            "url": None,
            "label": "unknown",
            "public_redistribution": "unknown",
            "private_use_translation": "allowed",
        }
    url = match.group(0).rstrip(".,);")
    label, pub = _classify_license_url(url)
    return {
        "url": url,
        "label": label,
        "public_redistribution": pub,
        "private_use_translation": "allowed",
    }


def safe_decompress_gzip(data: bytes, *, max_bytes: int = MAX_EXTRACTED_BYTES) -> bytes:
    chunks: list[bytes] = []
    total = 0
    with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as gz:
        while True:
            chunk = gz.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise ValueError(f"gzip 展開サイズが上限を超えます: > {max_bytes} bytes")
            chunks.append(chunk)
    return b"".join(chunks)


def safe_extract_tar(
    data: bytes,
    destination: Path,
    *,
    max_members: int = MAX_ARCHIVE_MEMBERS,
    max_bytes: int = MAX_EXTRACTED_BYTES,
) -> None:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as archive:
        members = archive.getmembers()
        if len(members) > max_members:
            raise ValueError(f"アーカイブ内の項目数が上限を超えます: {len(members)} > {max_members}")
        total_size = 0
        for member in members:
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"安全でないアーカイブパス: {member.name}")
            if member.issym() or member.islnk():
                raise ValueError(f"リンクを含むアーカイブは展開しません: {member.name}")
            if not (member.isfile() or member.isdir()):
                raise ValueError(f"通常ファイル・ディレクトリ以外は展開しません: {member.name}")
            total_size += max(0, member.size)
            if total_size > max_bytes:
                raise ValueError(f"アーカイブ展開サイズが上限を超えます: {total_size} > {max_bytes}")
        archive.extractall(destination, filter="data")


def extract_source_payload(data: bytes, destination: Path) -> str:
    """e-print の応答を tar / gzip 単一ファイル / PDF / 単一 TeX として安全に展開する。"""
    is_tar = False
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as probe:
            probe.getmembers()
            is_tar = True
    except tarfile.ReadError:
        is_tar = False

    if is_tar:
        safe_extract_tar(data, destination)
        return "tar"

    if data.startswith(b"\x1f\x8b"):
        payload = safe_decompress_gzip(data)
        if len(payload) >= 262 and payload[257:262] == b"ustar":
            raise ValueError("破損した tar.gz アーカイブのため単一 TeX として展開しません")
        if payload.startswith(b"%PDF-"):
            (destination / "source.pdf").write_bytes(payload)
            return "pdf"
        (destination / "source.tex").write_bytes(payload)
        return "single_tex_gz"

    if data.startswith(b"%PDF-"):
        (destination / "source.pdf").write_bytes(data)
        return "pdf"

    (destination / "source.tex").write_bytes(data)
    return "single_tex"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("url_or_id")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    arxiv_id = parse_arxiv_id(args.url_or_id)
    output = args.output.resolve()
    source = output / "source"
    source.mkdir(parents=True, exist_ok=True)

    (output / "metadata.xml").write_bytes(
        download(f"https://export.arxiv.org/api/query?id_list={arxiv_id}")
    )
    abs_html = download(f"https://arxiv.org/abs/{arxiv_id}")
    (output / "abs.html").write_bytes(abs_html)
    license_info = extract_license(abs_html)
    (output / "license.json").write_text(
        json.dumps(license_info, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    source_data = download(f"https://export.arxiv.org/e-print/{arxiv_id}")
    (output / "source.download").write_bytes(source_data)
    source_kind = extract_source_payload(source_data, source)

    print(f"arXiv ID: {arxiv_id}")
    print(f"Source kind: {source_kind}")
    print(f"License: {license_info['label']} (public={license_info['public_redistribution']})")
    print(f"Output: {output}")


if __name__ == "__main__":
    main()
