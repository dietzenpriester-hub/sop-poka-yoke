import importlib.util
from pathlib import Path


def _gate():
    path = Path(__file__).resolve().parents[3] / "scripts" / "audit_gate.py"
    spec = importlib.util.spec_from_file_location("audit_gate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_only_high_severity_blocks():
    gate = _gate()
    document = {"dependencies": [{"name": "demo", "vulns": [
        {"id": "LOW-1", "severity": "LOW"},
        {"id": "HIGH-1", "severity": "HIGH"},
    ]}]}
    assert gate.high_severity(document) == ["HIGH-1 HIGH"]
    assert gate.high_severity({"dependencies": [{"name": "demo", "vulns": [{"id": "UNKNOWN"}]}]}) == []
