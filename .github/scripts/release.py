"""Resolve custom build versions and generate deterministic release notes."""
import argparse
import json
import os
from pathlib import Path
import re
import subprocess

VERSION = re.compile(r"v?(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-alpha\.([1-9]\d*))?")
SOURCE_MARKER = re.compile(r"<!-- source-commit: ([0-9a-f]{40}) -->")


def version_key(tag):
    match = VERSION.fullmatch(tag)
    if not match:
        raise ValueError(f"Invalid release version: {tag}")
    major, minor, patch, alpha = match.groups()
    return int(major), int(minor), int(patch), alpha is None, int(alpha or 0)


def bump_version(current, bump, alpha):
    major, minor, patch, stable, counter = version_key(current)
    if bump:
        if alpha:
            stable, counter = False, counter + 1
        elif stable:
            patch += 1
        else:
            stable = True
    base = f"v{major}.{minor}.{patch}"
    return base if stable else f"{base}-alpha.{counter}"


def version_tags(tags):
    return sorted((t for t in tags if t.startswith("v") and VERSION.fullmatch(t)),
                  key=version_key, reverse=True)


def baseline_tags(target, tags):
    key = version_key(target)
    older = [t for t in version_tags(tags) if version_key(t) < key]
    stable = [t for t in older if version_key(t)[3] and version_key(t)[:3] < key[:3]]
    if not key[3] and key[4] > 1:
        alphas = [t for t in older if not version_key(t)[3] and version_key(t)[:3] == key[:3]]
        return alphas + stable
    return stable


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True).strip()


def tags(repo):
    return git(repo, "tag", "--list").splitlines()


def ancestor(repo, ref):
    result = subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor",
                             ref, "HEAD"], capture_output=True)
    return result.returncode == 0


def release_for_tag(tag):
    result = subprocess.run(
        ["gh", "api", f"repos/{os.environ['GITHUB_REPOSITORY']}/releases/tags/{tag}"],
        capture_output=True, text=True)
    if result.returncode:
        if "HTTP 404" in result.stderr:
            return None
        raise RuntimeError("Could not retrieve previous GitHub release.")
    return json.loads(result.stdout)


def source_baseline(source, tag, release):
    body = release.get("body") or ""
    marker = SOURCE_MARKER.search(body)
    # Older releases list the newest upstream commit first, with its short SHA.
    legacy = re.search(r"^- .*\(([0-9a-f]{7,40})\)\s*$", body, re.MULTILINE)
    candidates = ([marker[1]] if marker else []) + ([legacy[1]] if legacy else []) + [f"refs/tags/{tag}"]
    for ref in candidates:
        if ancestor(source, ref):
            return git(source, "rev-parse", ref + "^{commit}")
    return None


def select_baseline(target, custom, source, lookup=release_for_tag):
    for tag in baseline_tags(target, tags(custom)):
        release = lookup(tag)
        if not release or release.get("draft"):
            continue
        sha = source_baseline(source, tag, release)
        if sha:
            return tag, sha, tag
        print(f"::warning::Cannot identify the upstream commit for {tag}; checking earlier tags.")
    # The official repository has its own tags, independent of custom builds.
    for tag in baseline_tags(target, tags(source)):
        ref = f"refs/tags/{tag}"
        if ancestor(source, ref):
            return tag, git(source, "rev-parse", ref + "^{commit}"), None
    return None, None, None


def escape_markdown(subject):
    return re.sub(r"([\\`*_{}\[\]<>!~|])", r"\\\1", subject)


def changes(repo, baseline):
    args = ["log", "--no-merges", "--format=%s (%h)"]
    if baseline:
        args.append(f"{baseline}..HEAD")
    else:
        args.extend(["-n", "30", "HEAD"])
    return [f"- {escape_markdown(line)}" for line in git(repo, *args).splitlines()]


def notes(target, custom, source, lookup=release_for_tag):
    baseline, sha, custom_tag = select_baseline(target, custom, source, lookup)
    source_sha = git(source, "rev-parse", "HEAD")
    lines = ["## What's changed", "",
             f"Changes since {baseline}." if baseline else
             "Initial release notes (up to 30 recent commits per repository).",
             "", "### ShonenX", ""]
    lines += changes(source, sha) or ["- No new application commits."]
    lines += ["", "### Custom build", ""]
    lines += changes(custom, custom_tag) or ["- No new custom build commits."]
    lines += ["", f"Upstream source: https://github.com/roshancodespace/ShonenX/commit/{source_sha}"]
    if sha:
        lines += [f"Full changelog: https://github.com/roshancodespace/ShonenX/compare/{sha}...{source_sha}"]
    lines += ["", f"<!-- source-commit: {source_sha} -->"]
    return "\n".join(lines) + "\n"


def resolve_current(upstream, existing):
    # The custom project may be ahead of the selected upstream pubspec.
    upstream = bump_version(upstream, False, False)
    custom = version_tags(existing)
    if custom and version_key(custom[0])[:3] >= version_key(upstream)[:3]:
        return custom[0]
    return upstream


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--custom", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--notes", type=Path)
    parser.add_argument("--target")
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args()
    if args.notes and args.target:
        args.notes.write_text(notes(args.target, args.custom, args.source), encoding="utf-8")
        return
    if args.plan and args.plan.exists():
        plan = json.loads(args.plan.read_text())
        target, source_sha = plan["tag"], plan["source_sha"]
        version_key(target)
        if not re.fullmatch(r"[0-9a-f]{40}", source_sha):
            raise ValueError("Invalid cached source commit.")
        write_outputs(target, source_sha)
        return
    pubspec = (args.source / "pubspec.yaml").read_text()
    upstream = re.search(r"^version:\s*(\S+)", pubspec, re.MULTILINE)[1].split("+")[0]
    existing = tags(args.custom)
    requested = os.environ.get("REQUESTED_TAG", "").strip()
    bump = os.environ["BUMP_VERSION"] == "true"
    alpha = os.environ["ALPHA_RELEASE"] == "true"
    current = requested or resolve_current(upstream, existing)
    target = bump_version(current, bump, alpha)
    if bump and target in existing:
        raise ValueError(f"Release tag already exists: {target}; choose another version.")
    source_sha = git(args.source, "rev-parse", "HEAD")
    if args.plan:
        args.plan.write_text(json.dumps({"tag": target, "source_sha": source_sha}))
    write_outputs(target, source_sha)


def write_outputs(target, source_sha):
    with open(os.environ["GITHUB_OUTPUT"], "a") as output:
        print(f"tag={target}", file=output)
        print(f"source_sha={source_sha}", file=output)
    print(f"Resolved release version: {target}")


if __name__ == "__main__":
    main()
