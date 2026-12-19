"""Publish release data to Telegram without logging credentials or responses."""
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

LIMIT = 3500  # Conservative UTF-16 length, including HTML markup.


def length(text):
    return len(text.encode("utf-16-le")) // 2


def asset_label(name):
    lower = name.lower()
    if lower.endswith(".apk"):
        abi = re.search(r"app-(.+)-release\.apk", name)
        return f"Android · {abi[1]}" if abi else name
    if lower.endswith(".appimage.zsync"):
        return "Linux · AppImage update"
    if lower.endswith(".appimage"):
        return "Linux · AppImage"
    if lower.endswith(".flatpak"):
        return "Linux · Flatpak"
    if lower.endswith(".ipa"):
        return "iOS · Unsigned IPA"
    if "windows" in lower:
        return "Windows · Installer" if lower.endswith(".exe") else "Windows · Portable"
    if "linux" in lower:
        return "Linux · Portable"
    if "macos" in lower:
        return "macOS"
    return name


def uploaded_assets(release):
    return sorted((a for a in release["assets"] if a["state"] == "uploaded"
                   and a.get("browser_download_url")), key=lambda a: a["name"])


def fingerprint(release):
    assets = [(a["name"], a.get("digest") or a["size"], a["browser_download_url"])
              for a in uploaded_assets(release)]
    data = [release["id"], release["tag_name"], release["body"], assets]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


def render_notes(body):
    body = re.sub(r"<!--.*?-->", "", body or "", flags=re.DOTALL).strip()
    if not body:
        body = "No changelog entries were provided."
    for line in body.splitlines():
        line = re.sub(r"\\([\\`*_{}\[\]<>!~|])", r"\1", line)
        if line.startswith("#"):
            yield line.lstrip("# ").strip(), True
        elif line.startswith("- "):
            yield "• " + line[2:], False
        else:
            yield line, False


def split_line(line, bold):
    # Split before escaping, so neither entities nor tags can be broken.
    chunk = ""
    for char in line:
        escaped = html.escape(char)
        if length(chunk) + length(escaped) > LIMIT - 250:
            yield f"<b>{chunk}</b>" if bold else chunk
            chunk = ""
        chunk += escaped
    yield f"<b>{chunk}</b>" if bold else chunk


def messages(release):
    tag = release["tag_name"]
    kind = "Alpha" if "-alpha." in tag else "Stable"
    assets = uploaded_assets(release)
    title = f"🆕 <b>ShonenX Custom Build — {html.escape(tag)}</b>"
    summary = f"<i>{kind} release · {len(assets)} downloadable assets</i>"
    first = f"{title}\n{summary}\n\n"
    continuation = f"<b>{html.escape(tag)} · Changelog continued</b>\n\n"
    chunks = [first]
    for line, bold in render_notes(release.get("body")):
        for fragment in split_line(line, bold):
            if length(chunks[-1]) + length(fragment) + 1 > LIMIT:
                chunks.append(continuation)
            chunks[-1] += fragment + "\n"
    rows = [[{"text": "View GitHub release & all assets", "url": release["html_url"]}]]
    for asset in assets:
        rows.append([{"text": asset_label(asset["name"]), "url": asset["browser_download_url"]}])
    # Current builds produce at most 11 assets; the release link remains the fallback.
    chunks[-1] = chunks[-1].rstrip()
    downloads = "\n\n<b>Downloads</b>\nChoose an asset below." if assets else "\n\nNo downloadable assets."
    if length(chunks[-1] + downloads) > LIMIT:
        chunks.append(continuation.rstrip())
    chunks[-1] += downloads
    return [{"text": chunk.strip(), "parse_mode": "HTML",
             "link_preview_options": {"is_disabled": True},
             **({"reply_markup": {"inline_keyboard": rows}} if i == len(chunks) - 1 else {})}
            for i, chunk in enumerate(chunks)]


def send(payload, token, chat_id):
    request = Request(f"https://api.telegram.org/bot{token}/sendMessage",
                      data=json.dumps({**payload, "chat_id": chat_id}).encode(),
                      headers={"Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=30) as response:
                result = json.load(response)
        except HTTPError as error:
            if error.code == 429 and attempt < 2:
                try:
                    delay = int(json.load(error).get("parameters", {}).get("retry_after", 5))
                except (ValueError, TypeError):
                    delay = 5
                if 0 <= delay <= 60:
                    time.sleep(delay)
                    continue
            raise RuntimeError(f"Telegram HTTP {error.code}.") from None
        except (URLError, OSError, ValueError):
            raise RuntimeError("Telegram request failed or returned invalid JSON.") from None
        if not isinstance(result, dict) or result.get("ok") is not True:
            raise RuntimeError("Telegram API rejected the message.")
        return
    raise RuntimeError("Telegram rate limit exceeded.")


def main():
    mode = sys.argv[1]
    if mode == "fingerprint":
        release = json.loads(Path(sys.argv[2]).read_text())
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            print(f"fingerprint={fingerprint(release)}", file=output)
        return
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("Telegram configuration is missing.")
    if mode == "release":
        release = json.loads(Path(sys.argv[2]).read_text())
        payloads = messages(release)
    elif mode == "started":
        repo = html.escape(os.environ["GITHUB_REPOSITORY"])
        run_id = os.environ["GITHUB_RUN_ID"]
        branch = html.escape(os.environ["GITHUB_REF_NAME"])
        actor = html.escape(os.environ["GITHUB_ACTOR"])
        payloads = [{"text": f"<b>ShonenX build started</b>\nBranch: {branch}\nTriggered by: {actor}",
                     "parse_mode": "HTML", "link_preview_options": {"is_disabled": True},
                     "reply_markup": {"inline_keyboard": [[{"text": "View build logs",
                         "url": f"https://github.com/{repo}/actions/runs/{run_id}"}]]}}]
    else:
        raise RuntimeError("Unknown Telegram notification mode.")
    for index, payload in enumerate(payloads, 1):
        try:
            send(payload, token, chat_id)
        except RuntimeError as error:
            raise RuntimeError(f"Message {index}/{len(payloads)}: {error}") from None
        if index < len(payloads):
            time.sleep(3)
    print(f"Telegram delivered {len(payloads)} message(s).")


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        print(f"::error::{error}", file=sys.stderr)
        sys.exit(1)
    except Exception:
        print("::error::Telegram notification failed; check release data and configuration.", file=sys.stderr)
        sys.exit(1)
