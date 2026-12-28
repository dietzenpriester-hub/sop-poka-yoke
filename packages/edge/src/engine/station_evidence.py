"""把物料在位和完工外观整理成可进入现有门禁的证据，不另设合格状态。"""

from __future__ import annotations


def evaluate_bom(detected_names: list[str], required: list[str]) -> dict:
    names = {str(name).strip().lower() for name in detected_names if str(name).strip()}
    items: list[dict] = []
    missing = False
    for raw in required:
        name = str(raw).strip()
        found = name.lower() in names
        if not found:
            missing = True
        items.append(
            {
                "name": name,
                "result": "OK" if found else ("NG" if names else "REVIEW"),
                "detected": name if found else "",
                "confidence": 1.0 if found else 0.0,
            }
        )
    if not required:
        overall = "SKIP"
    elif not names:
        overall = "REVIEW"
    elif missing:
        overall = "NG"
    else:
        overall = "OK"
    return {"result": overall, "items": items}


def material_payload(policy: dict | None, detected_names: list[str]) -> dict | None:
    if not isinstance(policy, dict) or policy.get("material_check_required") is not True:
        return None
    required = policy.get("required_bom_items")
    if not isinstance(required, list):
        return None
    judged = evaluate_bom(detected_names, [str(item) for item in required])
    if judged["result"] == "SKIP":
        return None
    return judged


class MaterialWindow:
    """沿用原有的 15 次检测窗口，按物料汇总，单帧出现或消失只产生待复核。"""

    def __init__(self) -> None:
        self._samples: list[dict] = []

    def reset(self) -> None:
        self._samples.clear()

    def observe(self, policy: dict | None, detected_names: list[str]) -> dict | None:
        sample = material_payload(policy, detected_names)
        if not sample:
            self.reset()
            return None
        self._samples.append(sample)
        if len(self._samples) < 15:
            return None
        items = []
        for group in zip(*(row["items"] for row in self._samples), strict=True):
            item = dict(group[-1])
            if len({(entry["name"], entry["result"]) for entry in group}) != 1:
                item.update(result="REVIEW", detected="", confidence=0.0)
            items.append(item)
        outcomes = {item["result"] for item in items}
        overall = "NG" if "NG" in outcomes else ("OK" if outcomes == {"OK"} else "REVIEW")
        result = {"result": overall, "items": items, "sample_count": len(self._samples)}
        self.reset()
        return result


def completion_payload(policy: dict | None, inspector: dict | None) -> dict | None:
    """没有逐项通过清单时不得上报 PASS。"""
    if not isinstance(policy, dict) or policy.get("completion_check_required") is not True:
        return None
    result = str((inspector or {}).get("result") or "REVIEW").upper()
    items = (inspector or {}).get("check_items")
    if not isinstance(items, list):
        items = []
    defects = str((inspector or {}).get("defects") or "").strip()
    if result == "PASS":
        valid = bool(items) and all(
            isinstance(item, dict) and item.get("passed") is True and str(item.get("name") or "").strip()
            for item in items
        )
        if not valid or defects:
            result = "REVIEW"
            defects = defects or "自动完工缺少逐项通过清单，不能作为放行证据"
    elif result not in {"FAIL", "REVIEW"}:
        result = "REVIEW"
    if result != "PASS" and not defects:
        defects = str((inspector or {}).get("message") or "")
    return {
        "result": result,
        "check_items": items,
        "defects": defects,
        "similarity_score": (inspector or {}).get("similarity_score", (inspector or {}).get("score")),
    }
