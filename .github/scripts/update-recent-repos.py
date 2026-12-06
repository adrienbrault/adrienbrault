#!/usr/bin/env python3
"""Regenerates the repository index in README.md (between the RECENT markers).

Run locally or from the update-recent workflow. Requires python3 and curl; set
GITHUB_TOKEN to raise the GitHub API rate limit.

Each row leads with the first non-badge image from the repository's README,
scaled to fit a 160x90 box. Repositories without a usable image get a blank
cell.
"""

import base64
import html
import json
import os
import posixpath
import re
import subprocess
import sys
import urllib.parse

OWNER = os.environ.get("GITHUB_REPOSITORY_OWNER", "adrienbrault")
# Repositories shown expanded; everything up to LIMIT goes behind a <details>.
PRIMARY = int(os.environ.get("PRIMARY", "10"))
LIMIT = int(os.environ.get("LIMIT", "20"))
README = os.environ.get("README", "README.md")
TOKEN = os.environ.get("GITHUB_TOKEN", "")

THUMB_WIDTH, THUMB_HEIGHT = 160, 90
DESCRIPTION_LIMIT = 160
MAX_CANDIDATES = 8
MAX_IMAGE_BYTES = 8 * 1024 * 1024
USER_AGENT = f"{OWNER}-profile-readme"

API = "https://api.github.com"
RAW = "https://raw.githubusercontent.com"

CODE_FENCE = re.compile(r"```.*?```", re.S)
HTML_COMMENT = re.compile(r"<!--.*?-->", re.S)
INLINE_CODE = re.compile(r"`[^`\n]+`")
IMAGE = re.compile(
    r"!\[[^\]]*\]\(\s*<?([^)\s>]+)>?(?:\s+[\"'][^\"']*[\"'])?\s*\)"
    r"|<img\b[^>]*?\bsrc\s*=\s*[\"']([^\"']+)[\"']",
    re.I,
)
BADGE_HOST = re.compile(
    r"shields\.io|badgen\.net|badge\.fury\.io|badges\.gitter\.im|api\.codacy\.com"
    r"|codecov\.io|coveralls\.io|travis-ci\.(?:org|com)|circleci\.com"
    r"|semaphoreci\.com|sonarcloud\.io|deps\.rs|data\.jsdelivr\.com"
    r"|codeclimate\.com|snyk\.io/badge|bundlephobia\.com|packagephobia\.com"
    r"|libraries\.io|goreportcard\.com|opencollective\.com|liberapay\.com"
    r"|buymeacoffee\.com|ko-fi\.com|paypal\.com"
    r"|github\.com/[^/]+/[^/]+/(?:actions/)?workflows/[^/]+/badge",
    re.I,
)
BADGE_WORD = re.compile(r"(?:^|[/_.-])badges?(?:[/_.-]|$)", re.I)


def curl(url, headers=(), extra=()):
    """Fetches URL and returns (status code, body). Raises on transport errors."""
    command = ["curl", "-sS", "-L", "--max-time", "30", "--retry", "2"]
    command += ["--retry-delay", "1", "-w", "\n%{http_code}"]
    for header in headers:
        command += ["-H", header]
    command += list(extra)
    command.append(url)
    result = subprocess.run(command, capture_output=True)
    if result.returncode != 0:
        message = result.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"curl failed ({result.returncode}) for {url}: {message}")
    body, _, status = result.stdout.rpartition(b"\n")
    return int(status or 0), body


def api_headers(accept=None):
    headers = [f"User-Agent: {USER_AGENT}"]
    if accept:
        headers.append(f"Accept: {accept}")
    if TOKEN:
        headers.append(f"Authorization: Bearer {TOKEN}")
    return headers


def is_badge(src):
    low = src.lower()
    if low.startswith(("data:", "javascript:")):
        return True
    path = low.split("?", 1)[0].split("#", 1)[0]
    if BADGE_HOST.search(low):
        return True
    if path.endswith(".svg") and BADGE_WORD.search(path.rsplit("/", 1)[-1]):
        return True
    return False


def resolve(src, owner, repo, ref, base_dir=""):
    src = html.unescape(src.strip())
    if src.startswith("//"):
        src = "https:" + src
    blob = re.match(r"https?://github\.com/([^/]+)/([^/]+)/blob/([^/]+)/(.+)$", src)
    if blob:
        return f"{RAW}/{blob.group(1)}/{blob.group(2)}/{blob.group(3)}/{blob.group(4)}"
    if src.startswith(("http://", "https://")):
        return src
    if src.startswith("/"):
        path = src.lstrip("/")
    else:
        path = posixpath.normpath(posixpath.join(base_dir, src))
        # A path that climbs above the repository root is not fetchable.
        path = re.sub(r"^(?:\.\./)+", "", path)
    quoted = urllib.parse.quote(path, safe="/%:@!$&()*+,;=-._~")
    return f"{RAW}/{owner}/{repo}/{ref}/{quoted}"


def image_candidates(text, owner, repo, ref, base_dir=""):
    text = CODE_FENCE.sub("", text)
    text = HTML_COMMENT.sub("", text)
    text = INLINE_CODE.sub("", text)
    for match in IMAGE.finditer(text):
        src = match.group(1) or match.group(2)
        if not src or is_badge(src):
            continue
        yield resolve(src, owner, repo, ref, base_dir)


def parse_size(data):
    """Returns (width, height) from an image header, or None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return (
            int.from_bytes(data[16:20], "big"),
            int.from_bytes(data[20:24], "big"),
        )
    if data[:6] in (b"GIF87a", b"GIF89a") and len(data) >= 10:
        return (
            int.from_bytes(data[6:8], "little"),
            int.from_bytes(data[8:10], "little"),
        )
    if data[:2] == b"\xff\xd8":
        offset = 2
        while offset + 9 < len(data):
            if data[offset] != 0xFF:
                offset += 1
                continue
            marker = data[offset + 1]
            if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                offset += 2
                continue
            if marker == 0xDA:
                break
            length = int.from_bytes(data[offset + 2:offset + 4], "big")
            if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                return (
                    int.from_bytes(data[offset + 7:offset + 9], "big"),
                    int.from_bytes(data[offset + 5:offset + 7], "big"),
                )
            offset += 2 + length
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP" and len(data) >= 30:
        chunk = data[12:16]
        if chunk == b"VP8X":
            return (
                int.from_bytes(data[24:27], "little") + 1,
                int.from_bytes(data[27:30], "little") + 1,
            )
        if chunk == b"VP8 ":
            return (
                int.from_bytes(data[26:28], "little") & 0x3FFF,
                int.from_bytes(data[28:30], "little") & 0x3FFF,
            )
        if chunk == b"VP8L" and len(data) >= 25:
            bits = int.from_bytes(data[21:25], "little")
            return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
    head = data[:4096].decode("utf-8", "replace")
    tag = re.search(r"<svg\b[^>]*>", head, re.I | re.S)
    if tag:
        tag = tag.group(0)
        viewbox = re.search(r"\bviewBox\s*=\s*[\"']([^\"']+)", tag, re.I)
        if viewbox:
            numbers = re.findall(r"-?\d+(?:\.\d+)?", viewbox.group(1))
            if len(numbers) == 4 and float(numbers[2]) and float(numbers[3]):
                return float(numbers[2]), float(numbers[3])
        width = re.search(r"\bwidth\s*=\s*[\"']\s*([\d.]+)", tag, re.I)
        height = re.search(r"\bheight\s*=\s*[\"']\s*([\d.]+)", tag, re.I)
        if width and height:
            return float(width.group(1)), float(height.group(1))
    return None


def probe(url):
    try:
        status, data = curl(
            url,
            extra=("-r", "0-262143", "--max-filesize", str(MAX_IMAGE_BYTES)),
        )
    except RuntimeError as error:
        print(f"  image probe failed: {error}", file=sys.stderr)
        return None
    if status not in (200, 206):
        print(f"  image probe failed: HTTP {status}", file=sys.stderr)
        return None
    return parse_size(data)


def size_attribute(width, height):
    if width / height >= THUMB_WIDTH / THUMB_HEIGHT:
        return f'width="{THUMB_WIDTH}"'
    return f'height="{THUMB_HEIGHT}"'


def head_commit(owner, repo):
    """Returns the default branch's tip SHA, or None for an empty repository."""
    status, body = curl(
        f"{API}/repos/{owner}/{repo}/commits/HEAD",
        api_headers("application/vnd.github.sha"),
    )
    if status == 409:
        return None
    if status != 200:
        raise RuntimeError(f"HEAD request for {owner}/{repo} returned HTTP {status}")
    return body.decode("ascii").strip()


def thumbnail(owner, repo):
    # Relative images are pinned to the commit the README was read at: a HEAD
    # URL breaks as soon as the repository renames or deletes the file, while
    # this table is only regenerated daily.
    sha = head_commit(owner, repo)
    if not sha:
        return None
    status, body = curl(
        f"{API}/repos/{owner}/{repo}/readme?ref={sha}",
        api_headers("application/vnd.github+json"),
    )
    if status == 404:
        return None
    if status != 200:
        raise RuntimeError(f"README request for {owner}/{repo} returned HTTP {status}")
    readme = json.loads(body)
    text = base64.b64decode(readme["content"]).decode("utf-8", "replace")
    base_dir = posixpath.dirname(readme.get("path") or "")
    for index, src in enumerate(image_candidates(text, owner, repo, sha, base_dir)):
        if index >= MAX_CANDIDATES:
            break
        size = probe(src)
        if size and min(size) >= 32:
            return src, size_attribute(*size)
    return None


def clean_description(description):
    if not description:
        return ""
    text = re.sub(r"[\r\n\t]+", " ", description).replace("|", r"\|")
    if len(text) > DESCRIPTION_LIMIT:
        text = re.sub(r"[^ ]*$", "", text[:DESCRIPTION_LIMIT]).rstrip(" ") + "…"
    return text


def row(owner, repo):
    name = repo["name"]
    description = clean_description(repo.get("description"))
    meta = []
    stars = int(repo.get("stargazers_count") or 0)
    if stars > 0:
        meta.append(f"{stars} ★")
    pushed = (repo.get("pushed_at") or "").split("T")[0]
    if pushed:
        meta.append(pushed.replace("-", "&#8209;"))

    pic = thumbnail(owner, name)
    cell = ""
    if pic:
        src, size = pic
        escaped = html.escape(src, quote=True)
        cell = f'<img src="{escaped}" {size} alt="{html.escape(name, quote=True)}">'
        print(f"{name}: {src} ({size})", file=sys.stderr)
    else:
        print(f"{name}: no image", file=sys.stderr)

    description_html = f"<br>{description}" if description else ""
    meta_html = f"<sub>{'<br>'.join(meta)}</sub>" if meta else ""
    return (
        f"| {cell} | **[{name}](https://github.com/{owner}/{name})**{description_html} "
        f"| {meta_html} |"
    )


def main():
    status, body = curl(
        f"{API}/users/{OWNER}/repos?per_page=100&sort=pushed&type=owner",
        api_headers(),
    )
    if status != 200:
        sys.exit(f"repositories request returned HTTP {status}")
    repos = json.loads(body)
    if not isinstance(repos, list):
        sys.exit(f"unexpected repositories response: {repos}")
    repos = [
        repo for repo in repos if not repo.get("fork") and repo.get("name") != OWNER
    ]
    repos.sort(key=lambda repo: repo.get("pushed_at") or "", reverse=True)
    repos = repos[:LIMIT]

    primary = [row(OWNER, repo) for repo in repos[:PRIMARY]]
    more = [row(OWNER, repo) for repo in repos[PRIMARY:]]

    readme_path = os.path.abspath(README)
    with open(readme_path, encoding="utf-8") as handle:
        text = handle.read()
    start_marker, end_marker = "<!-- RECENT:START -->", "<!-- RECENT:END -->"
    start, end = text.find(start_marker), text.find(end_marker)
    if start == -1 or end == -1:
        sys.exit("markers not found in README")

    header = ["| | Repository | |", "| :-: | :-- | --: |"]
    lines = [start_marker, "", *header, *primary]
    if more:
        lines += [
            "",
            "<details>",
            f"<summary>{len(more)} more repositories</summary>",
            "",
            *header,
            *more,
            "",
            "</details>",
        ]
    lines += ["", end_marker]

    with open(readme_path, "w", encoding="utf-8") as handle:
        handle.write(text[:start] + "\n".join(lines) + text[end + len(end_marker):])


if __name__ == "__main__":
    main()
