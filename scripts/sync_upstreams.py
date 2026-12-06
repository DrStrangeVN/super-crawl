#!/usr/bin/env python3
"""Upstream watch, sync, and integrity verification for super-crawl."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
UPSTREAMS_MANIFEST = REPO_ROOT / "upstreams.json"
UPSTREAMS_LOCK = REPO_ROOT / "upstreams.lock.json"
UPSTREAM_WATCH_MD = REPO_ROOT / "UPSTREAM-WATCH.md"
VENDOR_ROOT = REPO_ROOT / "vendor" / "upstreams"


def _run(cmd: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        cmd,
        cwd=str(cwd) if cwd else None,
        text=True,
        capture_output=True,
        check=False,
    )


def _load_manifest() -> dict[str, Any]:
    if not UPSTREAMS_MANIFEST.exists():
        raise FileNotFoundError(f"Missing manifest: {UPSTREAMS_MANIFEST}")
    return json.loads(UPSTREAMS_MANIFEST.read_text(encoding="utf-8"))


def _load_lock() -> dict[str, Any]:
    if not UPSTREAMS_LOCK.exists():
        return {"schema_version": 1, "generated_at": None, "upstreams": {}}
    return json.loads(UPSTREAMS_LOCK.read_text(encoding="utf-8"))


def _tracked_modules_for_dir(tracked_paths: list[str], watch_dir: str) -> set[str]:
    prefix = watch_dir.rstrip("/") + "/"
    modules: set[str] = set()
    for p in tracked_paths:
        if p.startswith(prefix):
            rest = p[len(prefix) :]
            if rest:
                modules.add(f"{watch_dir.rstrip('/')}/{rest.split('/', 1)[0]}")
    return modules


def _scan_watch_dirs_local(clone_dir: Path, watch_dirs: list[str]) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for wdir in watch_dirs:
        base = clone_dir / wdir
        if not base.is_dir():
            found[wdir] = []
            continue
        entries = sorted(
            f"{wdir.rstrip('/')}/{child.name}"
            for child in base.iterdir()
            if not child.name.startswith(".")
        )
        found[wdir] = entries
    return found


def _scan_watch_dirs_remote(
    repo: str, branch: str, watch_dirs: list[str]
) -> dict[str, list[str]] | None:
    tree_data: dict[str, Any] | None = None
    if shutil.which("gh"):
        res = _run(["gh", "api", f"repos/{repo}/git/trees/{branch}?recursive=1"])
        if res.returncode == 0 and res.stdout.strip():
            try:
                tree_data = json.loads(res.stdout)
            except json.JSONDecodeError:
                tree_data = None
    if tree_data is None:
        url = f"https://api.github.com/repos/{repo}/git/trees/{branch}?recursive=1"
        req = urllib.request.Request(url, headers={"User-Agent": "super-crawl-upstream-watch/1.0"})
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                tree_data = json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return None

    tree_entries = (tree_data or {}).get("tree") or []
    found: dict[str, list[str]] = {w: [] for w in watch_dirs}
    seen: dict[str, set[str]] = {w: set() for w in watch_dirs}
    for item in tree_entries:
        path = str(item.get("path") or "")
        for wdir in watch_dirs:
            prefix = wdir.rstrip("/") + "/"
            if path.startswith(prefix):
                mod_name = path[len(prefix) :].split("/", 1)[0]
                if mod_name and not mod_name.startswith("."):
                    full = f"{wdir.rstrip('/')}/{mod_name}"
                    if full not in seen[wdir]:
                        seen[wdir].add(full)
                        found[wdir].append(full)
    for wdir in found:
        found[wdir].sort()
    return found


def _compute_untracked(
    tracked_paths: list[str],
    watch_dirs: list[str],
    discovered_by_dir: dict[str, list[str]],
) -> list[str]:
    untracked: list[str] = []
    for wdir in watch_dirs:
        tracked_mods = _tracked_modules_for_dir(tracked_paths, wdir)
        for mod in discovered_by_dir.get(wdir, []):
            if mod not in tracked_mods:
                untracked.append(mod)
    return sorted(untracked)


def _write_watch_markdown(manifest: dict[str, Any], lock: dict[str, Any]) -> None:
    lines: list[str] = [
        "# Upstream Watch & Sync",
        "",
        "Automated ledger tracking upstream repositories whose connectors, skills, or scraping",
        "patterns have been adapted into `super-crawl`.",
        "",
        f"- Last synced: `{lock.get('generated_at') or 'never'}`",
        "- Check command: `super-crawl-upstreams --check` (or `python3 scripts/sync_upstreams.py --check`)",
        "- Sync command: `super-crawl-upstreams --sync` (or `bash scripts/update.sh --sync-upstreams`)",
        "",
        "## Tracked Upstreams",
        "",
        "| ID | Repo | License | Pinned Commit | Commit Date | Integrated Modules |",
        "|---|---|---|---|---|---|",
    ]

    lock_entries = lock.get("upstreams") or {}
    for entry in manifest.get("upstreams", []):
        uid = entry["id"]
        info = lock_entries.get(uid, {})
        short_sha = info.get("short_sha") or "unpinned"
        cdate = info.get("commit_date") or "-"
        integrated = ", ".join(f"`{p}`" for p in entry.get("integrated_into", []))
        lines.append(
            f"| `{uid}` | [{entry['repo']}]({entry['url']}) | {entry.get('license', '-')} "
            f"| `{short_sha}` | `{cdate}` | {integrated} |"
        )

    lines.extend(["", "## Integrated Features & Newly Discovered Modules", ""])
    for entry in manifest.get("upstreams", []):
        uid = entry["id"]
        info = lock_entries.get(uid, {})
        lines.append(f"### `{uid}` (`{entry['repo']}` @ `{info.get('short_sha', '?')}`)")
        lines.append("")
        if info.get("commit_subject"):
            lines.append(f"- Latest synced commit: `{info['commit_subject']}`")
        lines.append(f"- Mirror directory: `vendor/upstreams/{uid}/`")
        lines.append("- Integrated capabilities:")
        for feat in entry.get("integrated_features", []):
            lines.append(f"  - {feat}")
        untracked = info.get("untracked_modules") or []
        lines.append("- Untracked modules present in `watch_dirs` (candidates for future review):")
        if untracked:
            for mod in untracked:
                lines.append(f"  - `{mod}`")
        else:
            lines.append("  - None")
        lines.append("")

    UPSTREAM_WATCH_MD.write_text("\n".join(lines), encoding="utf-8")


def cmd_sync() -> int:
    manifest = _load_manifest()
    prev_lock = _load_lock()
    lock_entries: dict[str, Any] = {}
    VENDOR_ROOT.mkdir(parents=True, exist_ok=True)

    for entry in manifest.get("upstreams", []):
        uid = entry["id"]
        url = entry["url"]
        branch = entry.get("branch", "main")
        tracked_paths: list[str] = entry.get("tracked_paths", [])
        watch_dirs: list[str] = entry.get("watch_dirs", [])

        with tempfile.TemporaryDirectory(prefix=f"sc-sync-{uid}-") as tmp:
            clone_dir = Path(tmp) / uid
            res = _run(["git", "clone", "--depth", "1", "--branch", branch, url, str(clone_dir)])
            if res.returncode != 0:
                print(f"ERROR cloning {url}: {res.stderr.strip()}", file=sys.stderr)
                return 1

            log_res = _run(
                ["git", "-C", str(clone_dir), "log", "-1", "--format=%H%n%h%n%cI%n%s"],
            )
            if log_res.returncode != 0:
                print(f"ERROR reading git log for {uid}: {log_res.stderr.strip()}", file=sys.stderr)
                return 1
            sha, short_sha, commit_date, commit_subject = (
                log_res.stdout.splitlines() + ["", "", "", ""]
            )[:4]

            dest_root = VENDOR_ROOT / uid
            if dest_root.exists():
                shutil.rmtree(dest_root)
            dest_root.mkdir(parents=True, exist_ok=True)

            copied_files: list[str] = []
            missing_files: list[str] = []
            for rel in tracked_paths:
                src_file = clone_dir / rel
                if not src_file.is_file():
                    missing_files.append(rel)
                    continue
                dst_file = dest_root / rel
                dst_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dst_file)
                copied_files.append(rel)

            (dest_root / "SOURCE.txt").write_text(
                f"repo: {entry['repo']}\n"
                f"url: {url}\n"
                f"branch: {branch}\n"
                f"commit: {sha}\n"
                f"commit_date: {commit_date}\n"
                f"license: {entry.get('license', 'MIT')}\n",
                encoding="utf-8",
            )

            discovered = _scan_watch_dirs_local(clone_dir, watch_dirs)
            untracked = _compute_untracked(tracked_paths, watch_dirs, discovered)

            lock_entries[uid] = {
                "repo": entry["repo"],
                "branch": branch,
                "commit_sha": sha,
                "short_sha": short_sha,
                "commit_date": commit_date,
                "commit_subject": commit_subject,
                "mirrored_files": copied_files,
                "missing_tracked_files": missing_files,
                "discovered_watch_modules": discovered,
                "untracked_modules": untracked,
            }
            print(
                f"Synced {uid} ({entry['repo']} @ {short_sha}): "
                f"{len(copied_files)} mirrored files, {len(untracked)} untracked watch modules"
            )

    unchanged = (
        prev_lock.get("upstreams") == lock_entries
        and bool(prev_lock.get("generated_at"))
        and UPSTREAMS_LOCK.exists()
        and UPSTREAM_WATCH_MD.exists()
    )
    if unchanged:
        print(
            "All upstreams unchanged; keeping existing upstreams.lock.json and UPSTREAM-WATCH.md."
        )
        return 0

    lock = {
        "schema_version": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "upstreams": lock_entries,
    }
    UPSTREAMS_LOCK.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8")
    _write_watch_markdown(manifest, lock)
    return 0


def cmd_check(*, as_json: bool = False, fail_on_updates: bool = False) -> int:
    manifest = _load_manifest()
    lock = _load_lock()
    lock_entries = lock.get("upstreams") or {}

    results: list[dict[str, Any]] = []
    has_updates = False
    for entry in manifest.get("upstreams", []):
        uid = entry["id"]
        url = entry["url"]
        branch = entry.get("branch", "main")
        locked = lock_entries.get(uid, {})
        pinned_sha = locked.get("commit_sha")

        ls_res = _run(["git", "ls-remote", url, f"refs/heads/{branch}"])
        if ls_res.returncode != 0 or not ls_res.stdout.strip():
            results.append(
                {
                    "id": uid,
                    "repo": entry["repo"],
                    "status": "CHECK_ERROR",
                    "error": ls_res.stderr.strip() or "empty ls-remote output",
                }
            )
            continue

        remote_sha = ls_res.stdout.strip().split()[0]
        watch_dirs: list[str] = entry.get("watch_dirs", [])
        discovered = _scan_watch_dirs_remote(entry["repo"], branch, watch_dirs)
        prev_mods = set(locked.get("untracked_modules") or [])
        for mods in (locked.get("discovered_watch_modules") or {}).values():
            prev_mods.update(mods)

        new_modules: list[str] = []
        if discovered is not None:
            curr_mods = {m for mods in discovered.values() for m in mods}
            new_modules = sorted(curr_mods - prev_mods)

        changed = pinned_sha != remote_sha or bool(new_modules)
        if changed:
            has_updates = True
        results.append(
            {
                "id": uid,
                "repo": entry["repo"],
                "branch": branch,
                "status": "UPDATE_AVAILABLE" if changed else "UP_TO_DATE",
                "pinned_sha": pinned_sha,
                "remote_sha": remote_sha,
                "new_watch_modules": new_modules,
            }
        )

    if as_json:
        print(json.dumps({"ok": True, "upstreams": results}, indent=2))
    else:
        for r in results:
            if r["status"] == "CHECK_ERROR":
                print(f"[WARN] {r['id']} ({r['repo']}): check failed ({r['error']})")
            elif r["status"] == "UPDATE_AVAILABLE":
                p = (r.get("pinned_sha") or "none")[:12]
                rem = (r.get("remote_sha") or "none")[:12]
                extra = f", new modules: {r['new_watch_modules']}" if r["new_watch_modules"] else ""
                print(f"[UPDATE] {r['id']} ({r['repo']}): {p} -> {rem}{extra}")
            else:
                p = (r.get("pinned_sha") or "none")[:12]
                print(f"[OK] {r['id']} ({r['repo']}): up-to-date @ {p}")

    if fail_on_updates and has_updates:
        return 2
    return 0


def cmd_validate() -> int:
    manifest = _load_manifest()
    if not UPSTREAMS_LOCK.exists():
        print(f"MISSING lockfile: {UPSTREAMS_LOCK}", file=sys.stderr)
        return 1
    if not UPSTREAM_WATCH_MD.exists():
        print(f"MISSING ledger: {UPSTREAM_WATCH_MD}", file=sys.stderr)
        return 1

    lock = _load_lock()
    lock_entries = lock.get("upstreams") or {}
    errors: list[str] = []
    for entry in manifest.get("upstreams", []):
        uid = entry["id"]
        if uid not in lock_entries:
            errors.append(f"Lockfile missing upstream '{uid}'")
            continue
        for rel in entry.get("tracked_paths", []):
            mirrored = VENDOR_ROOT / uid / rel
            if not mirrored.is_file():
                errors.append(f"Missing mirrored file: {mirrored}")
        src_note = VENDOR_ROOT / uid / "SOURCE.txt"
        if not src_note.is_file():
            errors.append(f"Missing SOURCE.txt: {src_note}")

    if errors:
        for err in errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print(
        f"Validation passed: {len(manifest.get('upstreams', []))} upstream(s), "
        "upstreams.lock.json, UPSTREAM-WATCH.md, and mirrored files verified."
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage upstream repo mirrors & change detection.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument(
        "--check", action="store_true", help="Check remote upstreams for new commits/modules."
    )
    group.add_argument(
        "--sync",
        action="store_true",
        help="Mirror tracked files and refresh lockfile + UPSTREAM-WATCH.md.",
    )
    group.add_argument(
        "--validate",
        action="store_true",
        help="Verify manifest, lockfile, and mirrored files on disk.",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON output (for --check).")
    parser.add_argument(
        "--fail-on-updates",
        action="store_true",
        help="Exit with code 2 if --check detects a newer upstream commit or new module.",
    )
    args = parser.parse_args(argv)

    if args.sync:
        return cmd_sync()
    if args.check:
        return cmd_check(as_json=args.json, fail_on_updates=args.fail_on_updates)
    return cmd_validate()


if __name__ == "__main__":
    raise SystemExit(main())
