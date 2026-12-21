"""Remove research-only records from a staged bundle before writing its manifest."""
import ast
import json
import re
from pathlib import Path


def _pick(row, names):
    return {k: row[k] for k in names.split() if k in row}


def _route(row):
    if row.get("partial") or row.get("kind") == "personal":
        raise ValueError("Unexpected non-public route in staged bundle")
    result = _pick(row, "id heroId hero kind title partial runes backup items itemAlternatives summary preview how avoid steps")
    src = row.get("source") or {}
    source = _pick(src, "patch seq publicEquipment")
    if src.get("credit"):
        source["credit"] = _pick(src["credit"], "nickname bvid kind")
    if src.get("buildEvidence"):
        evidence = _pick(src["buildEvidence"], "snapshot manifestSha256 kind bvid time")
        if not evidence:
            raise ValueError("Missing public build reference")
        source["buildEvidence"] = evidence
    result["source"] = source
    return result


def public_library(doc):
    if doc["schema"] != "hextech-playbooks/v1":
        raise ValueError("Unknown playbook schema")
    output = _pick(doc, "schema delivery statisticsScope")
    if 'supersededGuideSourceSha256' in doc:
        old = doc['supersededGuideSourceSha256']
        if not isinstance(old, str) or len(old) != 64 or any(c not in '0123456789abcdef' for c in old):
            raise ValueError('Invalid superseded guide attachment fingerprint')
        output['supersededGuideSourceSha256'] = old
    output["counts"] = _pick(doc.get("counts", {}), "heroesIndexed heroesWithRoutes available stressFixtures statisticsRoutes")
    heroes = output["heroes"] = {}
    for key, hero in doc["heroes"].items():
        entry = heroes[key] = _pick(hero, "key name")
        entry["routes"] = [_route(row) for row in hero["routes"]]
    return output


def _public_strategy(value):
    if isinstance(value, list):
        return [_public_strategy(v) for v in value]
    if isinstance(value, dict):
        return {k: _public_strategy(v) for k, v in value.items()
                if k not in {"evidenceSeen", "evidence", "auditAt", "fetchedAt", "unresolved"}}
    return value


def redact_payload(payload):
    """Operate on disposable build files only. Preserve all public route ids and credit."""
    payload = Path(payload).resolve()
    data = payload / "mvp" / "data"
    book = data / "hero-playbooks.json"
    panel = payload / "mvp" / "vision" / "panel_compact.py"
    if not book.is_file() or not (data / "winrate.json").is_file():
        raise ValueError("A complete staged payload is required")
    targets = [book, panel, *(data / "strategy-updates").glob("*.json")]
    for path in targets:
        if path.exists() and (path.resolve() != path or path.stat().st_nlink != 1):
            raise ValueError("Staging files must not link to development inputs")
    writes = {}
    for p in targets:
        if p == panel:
            if p.exists():
                script = p.read_text(encoding="utf-8-sig")
                script = re.sub(r"""(?m)^    out_dir\s*=\s*r?['"][a-zA-Z]:[\\/].*?$""",
                                "    out_dir = os.path.join(os.getcwd(), 'out')", script)
                ast.parse(script)
                writes[p] = script.encode("utf-8")
            continue
        obj = json.loads(p.read_bytes())
        obj = public_library(obj) if p == book else _public_strategy(obj)
        writes[p] = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    for p, content in writes.items():
        if content != p.read_bytes():
            p.write_bytes(content)
