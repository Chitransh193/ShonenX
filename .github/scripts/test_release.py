import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError

import release
import telegram


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


class Versions(unittest.TestCase):
    def test_bumps(self):
        for current, alpha, expected in [
            ("v2.1.8", True, "v2.1.8-alpha.1"),
            ("v2.1.8-alpha.1", True, "v2.1.8-alpha.2"),
            ("v2.1.8-alpha.2", True, "v2.1.8-alpha.3"),
            ("v2.1.8-alpha.2", False, "v2.1.8"),
            ("v2.1.8", False, "v2.1.9"),
            ("v2.1.9-alpha.1", False, "v2.1.9"),
            ("v2.1.9", True, "v2.1.9-alpha.1"),
        ]:
            with self.subTest(current=current, alpha=alpha):
                self.assertEqual(release.bump_version(current, True, alpha), expected)
                self.assertEqual(release.bump_version(current, False, alpha), current)

    def test_current_and_validation(self):
        self.assertEqual(release.resolve_current("2.1.7", ["v2.1.8-alpha.9", "v2.1.8-alpha.19"]),
                         "v2.1.8-alpha.19")
        self.assertEqual(release.resolve_current("2.1.9", ["v2.1.8-alpha.19"]), "v2.1.9")
        self.assertEqual(release.resolve_current("2.1.8", ["v2.1.8-alpha.19"]), "v2.1.8-alpha.19")
        for invalid in ["v2.1", "v2.1.8-alpha.0", "v2.1.8+4", "v2.1.8;echo"]:
            with self.assertRaises(ValueError):
                release.version_key(invalid)


class Changelog(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "source"
        self.custom = Path(self.temp.name) / "custom"
        for repo in (self.source, self.custom):
            repo.mkdir()
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "Test")
            git(repo, "config", "user.email", "test@example.com")
        self.releases = {}
        self.add("v2.1.7", "Stable baseline")
        self.add("v2.1.8-alpha.1", "First alpha change")
        self.add("v2.1.8-alpha.2", "Second alpha & <fix>")

    def add(self, tag, subject):
        git(self.source, "commit", "--allow-empty", "-qm", subject)
        sha = git(self.source, "rev-parse", "HEAD")
        git(self.custom, "commit", "--allow-empty", "-qm", f"Build {tag}")
        git(self.custom, "tag", tag)
        self.releases[tag] = {"body": f"<!-- source-commit: {sha} -->", "draft": False}

    def notes(self, target):
        return release.notes(target, self.custom, self.source, self.releases.get)

    def test_alpha_incremental(self):
        git(self.source, "commit", "--allow-empty", "-qm", "Third alpha change")
        notes = self.notes("v2.1.8-alpha.3")
        self.assertIn("Changes since v2.1.8-alpha.2.", notes)
        self.assertIn("Third alpha change", notes)
        self.assertNotIn("First alpha change", notes)
        self.assertNotIn("Second alpha", notes)

    def test_first_alpha(self):
        notes = self.notes("v2.1.8-alpha.1")
        self.assertIn("Changes since v2.1.7.", notes)
        self.assertIn("First alpha change", notes)
        self.assertNotIn("Stable baseline", notes)

    def test_stable_aggregates_alphas(self):
        notes = self.notes("v2.1.8")
        self.assertIn("Changes since v2.1.7.", notes)
        self.assertIn("First alpha change", notes)
        self.assertIn("Second alpha", notes)
        self.add("v2.1.8", "Stable promotion")
        self.add("v2.1.9-alpha.1", "Next version change")
        notes = self.notes("v2.1.9")
        self.assertIn("Changes since v2.1.8.", notes)
        self.assertIn("Next version change", notes)
        self.assertNotIn("First alpha change", notes)

    def test_initial_and_empty(self):
        self.assertIn("Initial release notes", self.notes("v1.0.0"))
        self.assertIn("No new application commits.", self.notes("v2.1.8-alpha.3"))

    def test_missing_and_legacy_tags(self):
        sha = git(self.source, "rev-parse", "--short", "HEAD")
        self.releases["v2.1.8-alpha.2"]["body"] = f"## What's changed\n- Second alpha ({sha})"
        self.assertIn("Changes since v2.1.8-alpha.2.", self.notes("v2.1.8-alpha.3"))
        git(self.custom, "tag", "v2.1.8-alpha.3")
        self.assertIn("Changes since v2.1.8-alpha.2.", self.notes("v2.1.8-alpha.4"))
        self.releases.clear()
        git(self.source, "tag", "v2.1.7", "HEAD~2")
        self.assertIn("Changes since v2.1.7.", self.notes("v2.1.8-alpha.4"))


class Telegram(unittest.TestCase):
    def release(self, body):
        return {
            "id": 123, "tag_name": "v2.1.8-alpha.1", "body": body,
            "html_url": "https://github.com/example/build/releases/tag/v2.1.8-alpha.1",
            "assets": [
                {"name": "app-arm64-v8a-release.apk", "state": "uploaded", "size": 10,
                 "browser_download_url": "https://github.com/example/build/releases/download/v2.1.8-alpha.1/app-arm64-v8a-release.apk"},
                {"name": "ShonenX-windows-installer.exe", "state": "new", "size": 0,
                 "browser_download_url": "https://github.com/example/build/releases/download/v2.1.8-alpha.1/ShonenX-windows-installer.exe"},
            ],
        }

    def test_html_and_actual_assets(self):
        body = "## What's changed\n- " + release.escape_markdown("Fix <tag> & *markdown* [link]") + "\n<!-- source-commit: " + "a"*40 + " -->"
        data = self.release(body)
        message = telegram.messages(data)[0]
        self.assertIn("Alpha release", message["text"])
        self.assertIn("Fix &lt;tag&gt; &amp; *markdown* [link]", message["text"])
        self.assertNotIn("source-commit", message["text"])
        self.assertEqual(message["parse_mode"], "HTML")
        self.assertTrue(message["link_preview_options"]["is_disabled"])
        buttons = message["reply_markup"]["inline_keyboard"]
        self.assertEqual([r[0]["url"] for r in buttons],
                         [data["html_url"], data["assets"][0]["browser_download_url"]])
        self.assertNotIn("Windows", str(buttons))
        data["tag_name"] = "v2.1.8"
        self.assertIn("Stable release", telegram.messages(data)[0]["text"])

    def test_long_and_empty(self):
        data = self.release("## Changes\n- " + "<&😀>" * 3000 + "\n- final entry")
        messages = telegram.messages(data)
        self.assertGreater(len(messages), 1)
        self.assertTrue(all(telegram.length(m["text"]) <= telegram.LIMIT for m in messages))
        self.assertEqual(sum(m["text"].count("&lt;") for m in messages), 3000)
        self.assertIn("final entry", messages[-1]["text"])
        self.assertIn("reply_markup", messages[-1])
        self.assertNotIn("reply_markup", messages[0])
        self.assertIn("No changelog", telegram.messages(self.release(""))[0]["text"])

    def test_fingerprint(self):
        data = self.release("notes")
        first = telegram.fingerprint(data)
        data["assets"].reverse()
        self.assertEqual(first, telegram.fingerprint(data))
        data["body"] = "new notes"
        self.assertNotEqual(first, telegram.fingerprint(data))

    @patch("telegram.urlopen")
    def test_api(self, urlopen):
        token, chat = "TOKEN-secret", "CHAT-secret"
        urlopen.return_value.__enter__.return_value = io.StringIO('{"ok": true}')
        telegram.send({"text": "test"}, token, chat)
        request = urlopen.call_args.args[0]
        self.assertEqual(json.loads(request.data)["chat_id"], chat)
        for error in [HTTPError(f"https://api.telegram.org/bot{token}", 400, chat, {}, None),
                      URLError(token)]:
            urlopen.side_effect = error
            with self.assertRaises(RuntimeError) as ctx:
                telegram.send({"text": "test"}, token, chat)
            self.assertNotIn(token, str(ctx.exception))
            self.assertNotIn(chat, str(ctx.exception))
        urlopen.side_effect = None
        urlopen.return_value.__enter__.return_value = io.StringIO('{"ok": false, "description": "TOKEN-secret"}')
        with self.assertRaisesRegex(RuntimeError, "Telegram API rejected"):
            telegram.send({"text": "test"}, token, chat)


if __name__ == "__main__":
    unittest.main()
