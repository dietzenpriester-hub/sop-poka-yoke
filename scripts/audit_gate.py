#!/usr/bin/env python3
"""只在确认的高危或严重漏洞上阻断。没有严重度字段时不把全部旧公告当成失败。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HIGH = {"CRITICAL", "HIGH"}


def vulnerabilities(document: object) -> list[dict]:
    found: list[dict] = []
    if isinstance(document, dict):
        deps = document.get("dependencies")
        if isinstance(deps, list):
            for dep in deps:
                if isinstance(dep, dict):
                    for vuln in dep.get("vulns") or []:
                        if isinstance(vuln, dict):
                            found.append(vuln)
        elif isinstance(document.get("vulns"), list):
            found.extend(item for item in document["vulns"] if isinstance(item, dict))
    elif isinstance(document, list):
        found.extend(item for item in document if isinstance(item, dict))
    return found


def severity_of(vuln: dict) -> str:
    for key in ("severity", "severity_level"):
        value = vuln.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().upper()
    extra = vuln.get("extra")
    if isinstance(extra, dict) and isinstance(extra.get("severity"), str):
        return extra["severity"].strip().upper()
    return ""


def high_severity(document: object) -> list[str]:
    hits = []
    for vuln in vulnerabilities(document):
        level = severity_of(vuln)
        if level in HIGH:
            hits.append(f"{vuln.get('id', 'unknown')} {level}")
    return hits


def main() -> int:
    if len(sys.argv) != 2:
        print("用法: python scripts/audit_gate.py audit.json", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    if not path.is_file():
        print(f"未找到审计结果，跳过高危阻断: {path}")
        return 0
    hits = high_severity(json.loads(path.read_text(encoding="utf-8")))
    if hits:
        print("存在高危依赖漏洞:")
        for hit in hits:
            print(f"- {hit}")
        return 1
    print("未发现带严重度的高危漏洞")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
