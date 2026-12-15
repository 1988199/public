#!/usr/bin/env python3
"""每天检查官方稳定版；只有 ERPNext 自身版本前进才更新构建清单。

手动触发时可加 --force：附属组件有待随行更新也构建（自动机制不变）。
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
LOCK = ROOT / "docker/upstream.lock.json"
SOURCES = {
    "frappe": ("frappe/frappe", 16),
    "erpnext": ("frappe/erpnext", 16),
    "hrms": ("frappe/hrms", 16),
    "crm": ("frappe/crm", 16),
}


def api(path: str) -> object:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "erpnext-v16-release-builder",
    }
    if token := os.environ.get("GH_TOKEN"):
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(f"https://api.github.com/{path}", headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def version(ref: str, major: int) -> tuple[int, int, int]:
    match = re.fullmatch(rf"v({major})\.(\d+)\.(\d+)", ref)
    if not match:
        raise ValueError(f"非法 V{major} 稳定标签：{ref}")
    return tuple(map(int, match.groups()))


def tag_commit(repo: str, ref: str) -> str:
    obj = api(f"repos/{repo}/git/ref/tags/{ref}")["object"]
    for _ in range(3):
        if obj["type"] == "commit":
            return obj["sha"]
        if obj["type"] != "tag":
            break
        obj = api(f"repos/{repo}/git/tags/{obj['sha']}")["object"]
    raise ValueError(f"无法解析官方标签：{repo} {ref}")


def latest(repo: str, major: int) -> dict[str, str]:
    releases = api(f"repos/{repo}/releases?per_page=100")
    refs = [
        item["tag_name"]
        for item in releases
        if not item["draft"]
        and not item["prerelease"]
        and re.fullmatch(rf"v{major}\.\d+\.\d+", item["tag_name"])
    ]
    if not refs:
        raise ValueError(f"未找到 {repo} 的 V{major} 正式发布")
    ref = max(refs, key=lambda item: version(item, major))
    return {"repository": repo, "ref": ref, "sha": tag_commit(repo, ref)}


def replace_once(path: Path, pattern: str, replacement: str) -> None:
    original = path.read_text(encoding="utf-8")
    updated, count = re.subn(pattern, replacement, original, count=1, flags=re.M)
    if count != 1:
        raise ValueError(f"无法更新版本字段：{path}，匹配数 {count}")
    path.write_text(updated, encoding="utf-8", newline="\n")


def main(force: bool = False) -> None:
    current = json.loads(LOCK.read_text(encoding="utf-8"))
    candidate = {}
    changed = False
    for app, (repo, major) in SOURCES.items():
        selected = latest(repo, major)
        old = current[app]
        if old["repository"] != repo:
            raise ValueError(f"{app} 官方来源变更，需人工核对")
        old_major = re.fullmatch(r"v(\d+)\.\d+\.\d+", old["ref"])
        if not old_major:
            raise ValueError(f"{app} 已记录标签非法：{old['ref']}")
        if int(old_major.group(1)) != major:
            # 一次性系列切换（如 CRM v1.x -> v16.x）：不视为回退，
            # 作为附属组件更新等待下一次 ERPNext 发布时随行。
            print(f"{app}: 系列切换 {old['ref']} -> {selected['ref']}")
        elif version(selected["ref"], major) < version(old["ref"], major):
            raise ValueError(f"{app} 官方版本意外回退，拒绝自动降级")
        if selected["ref"] == old["ref"] and selected["sha"] != old["sha"]:
            raise ValueError(f"{app} 的已用标签提交发生变化，拒绝自动覆盖")
        candidate[app] = selected
        changed |= selected["ref"] != old["ref"]
        print(f"{app}: {old['ref']} -> {selected['ref']} ({selected['sha']})")

    component_changes = changed
    erpnext_changed = candidate["erpnext"]["ref"] != current["erpnext"]["ref"]
    # 自动机制：只有 ERPNext 前进才构建；手动 --force 时附属更新也构建。
    changed = erpnext_changed or (force and component_changes)
    if component_changes and not changed:
        print("仅附属组件有更新：等待下一次 ERPNext 发布，本次不修改版本清单。")
    if changed and not erpnext_changed:
        print("手动强制构建：纳入附属组件更新，ERPNext 版本不变。")

    if changed:
        replace_once(ROOT / "Dockerfile", r"^ARG FRAPPE_REF=v16\.\d+\.\d+$", f"ARG FRAPPE_REF={candidate['frappe']['ref']}")
        replace_once(ROOT / "compose.yaml", r"^        FRAPPE_REF: v16\.\d+\.\d+$", f"        FRAPPE_REF: {candidate['frappe']['ref']}")
        apps_path = ROOT / "docker/apps.json"
        apps = json.loads(apps_path.read_text(encoding="utf-8"))
        for item in apps:
            if item["name"] in candidate:
                item["ref"] = candidate[item["name"]]["ref"]
        apps_path.write_text(json.dumps(apps, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        LOCK.write_text(json.dumps(candidate, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        version_path = ROOT / "docs/版本清单.md"
        replace_once(
            version_path,
            r"^当前 ERPNext 稳定版本：`v\d+\.\d+\.\d+`$",
            f"当前 ERPNext 稳定版本：`{candidate['erpnext']['ref']}`",
        )

    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("### ERPNext 主版本发布门禁\n")
            stream.write(f"- ERPNext：{current['erpnext']['ref']} → {candidate['erpnext']['ref']}\n")
            stream.write(f"- 允许构建：{changed}\n")
            for app in SOURCES:
                if app != "erpnext" and candidate[app]["ref"] != current[app]["ref"]:
                    stream.write(f"- {app}：{current[app]['ref']} → {candidate[app]['ref']}（随 ERPNext 更新处理）\n")

    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"changed={str(changed).lower()}\n")
            stream.write(f"erpnext_changed={str(erpnext_changed).lower()}\n")
            stream.write(f"component_updates_pending={str(component_changes and not changed).lower()}\n")
            stream.write(f"version={candidate['erpnext']['ref'].removeprefix('v')}\n")


if __name__ == "__main__":
    main(force="--force" in sys.argv[1:])

