"""Private desktop actions. This module never launches the assistant itself.

Only the visible controller owns helper lifetime. An OCR install finishing after
the user closes the window must not unexpectedly start background workers.
"""
import argparse
import json
from pathlib import Path


def check_environment(check=None):
    if check is None:
        from portable_boot import self_check
        check = self_check
    try:
        result = check()
        state = 'ready' if result.get('ready') else (
            'missing' if result.get('ocr') == 'missing' else 'error')
        return dict(result, state=state)
    except Exception as error:
        return {'ready': False, 'state': 'error', 'error': str(error)}


def install_environment(owner=None, probe=None, install=None, check=None):
    import ocr_setup
    probe = probe or ocr_setup.probe_ocr
    install = install or ocr_setup.install_windows_ocr
    before = probe()
    if before.ready:
        return check_environment(check)
    # Failed detection is not evidence that a component is absent.
    if before.state != 'missing':
        return {'ready': False, 'state': 'error'}
    code = install(owner)
    after = probe()
    state = ocr_setup.installation_result(code, after)
    if state == 'ready':
        return check_environment(check)
    return {'ready': False, 'state': state, 'code': code}


def _find_bundled_file(relative_mvp_path):
    from runtime_paths import HERE, ROOT
    candidates = (
        ROOT / 'mvp' / relative_mvp_path,
        HERE.parent / relative_mvp_path,
        HERE.parent / 'mvp-src' / relative_mvp_path,
        ROOT / 'mvp-src' / relative_mvp_path,
    )
    for path in candidates:
        if path.is_file():
            return path
    return None


def _find_bundled_dir(relative_mvp_path):
    from runtime_paths import HERE, ROOT
    candidates = (
        ROOT / 'mvp' / relative_mvp_path,
        HERE.parent / relative_mvp_path,
        HERE.parent / 'mvp-src' / relative_mvp_path,
        ROOT / 'mvp-src' / relative_mvp_path,
    )
    for path in candidates:
        if path.is_dir():
            return path
    return None


def ranked_data_status(db_path=None):
    """Collect offline Ranked snapshot metrics and local 14m SQLite ledger status."""
    from ranked_ledger import RankedLedgerStore, default_ledger_db_path

    counter = {'exists': False, 'patch': '', 'champions': 0, 'consensus': 0}
    counter_path = _find_bundled_file(Path('data') / 'ranked-counters-dual.json')
    if counter_path is not None:
        try:
            raw = json.loads(counter_path.read_text(encoding='utf-8'))
            champs = raw.get('champions') if isinstance(raw.get('champions'), dict) else {}
            consensus = 0
            for cdata in champs.values():
                if not isinstance(cdata, dict):
                    continue
                for ldata in (cdata.get('lanes') or {}).values():
                    if not isinstance(ldata, dict):
                        continue
                    for entry in (ldata.get('counters') or ()):
                        if isinstance(entry, dict) and entry.get('consensus') is True:
                            consensus += 1
            counter = {
                'exists': True,
                'patch': str(raw.get('patch') or ''),
                'champions': len(champs),
                'consensus': consensus,
            }
        except (OSError, ValueError):
            pass

    runes = {'exists': False, 'patch': '', 'champions': 0, 'pages': 0, 'icons': 0}
    runes_path = _find_bundled_file(Path('data') / 'ranked-runes-dual.json')
    perks_dir = _find_bundled_dir(Path('assets') / 'perks')
    icon_count = sum(1 for p in perks_dir.iterdir() if p.is_file() and p.suffix.lower() == '.png') if perks_dir else 0
    if runes_path is not None:
        try:
            raw = json.loads(runes_path.read_text(encoding='utf-8'))
            champs = raw.get('champions') if isinstance(raw.get('champions'), dict) else {}
            pages = 0
            for cdata in champs.values():
                if not isinstance(cdata, dict):
                    continue
                for ldata in (cdata.get('lanes') or {}).values():
                    if isinstance(ldata, dict) and isinstance(ldata.get('pages'), list):
                        pages += len(ldata['pages'])
            runes = {
                'exists': True,
                'patch': str(raw.get('patch') or ''),
                'champions': len(champs),
                'pages': pages,
                'icons': icon_count,
            }
        except (OSError, ValueError):
            runes['icons'] = icon_count
    else:
        runes['icons'] = icon_count

    insights = {'exists': False, 'patch': '', 'champions': 0, 'soloKills': 0, 'itemPrices': 0}
    insights_path = _find_bundled_file(Path('data') / 'ranked-insights-dual.json')
    if insights_path is not None:
        try:
            raw = json.loads(insights_path.read_text(encoding='utf-8'))
            champs = raw.get('champions') if isinstance(raw.get('champions'), dict) else {}
            prices = raw.get('itemPrices') if isinstance(raw.get('itemPrices'), dict) else {}
            solo_kills = 0
            for cdata in champs.values():
                if not isinstance(cdata, dict):
                    continue
                for ldata in (cdata.get('lanes') or {}).values():
                    if isinstance(ldata, dict) and isinstance(ldata.get('soloKills'), dict):
                        solo_kills += len(ldata['soloKills'])
            insights = {
                'exists': True,
                'patch': str(raw.get('patch') or ''),
                'champions': len(champs),
                'soloKills': solo_kills,
                'itemPrices': len(prices),
            }
        except (OSError, ValueError):
            pass

    target_db = Path(db_path) if db_path is not None else default_ledger_db_path()
    store = RankedLedgerStore(target_db)
    ledger = {
        'exists': target_db.is_file(),
        'games': store.total_games(),
        'dbPath': str(target_db),
    }
    return {
        'ready': True,
        'counter': counter,
        'runes': runes,
        'insights': insights,
        'ledger': ledger,
    }


def clear_ranked_ledger(db_path=None):
    """Safely clear all rows in the local 14m ranked SQLite ledger without deleting the DB file."""
    from ranked_ledger import RankedLedgerStore, default_ledger_db_path

    target_db = Path(db_path) if db_path is not None else default_ledger_db_path()
    existed = target_db.is_file()
    store = RankedLedgerStore(target_db)
    cleared = store.clear_all() if existed else 0
    return {
        'ready': True,
        'existed': existed,
        'cleared': cleared,
        'games': store.total_games(),
        'dbPath': str(target_db),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--install', action='store_true')
    parser.add_argument('--owner', type=int)
    parser.add_argument('--ranked-status', action='store_true')
    parser.add_argument('--clear-ranked-ledger', action='store_true')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    try:
        if args.ranked_status:
            result = ranked_data_status()
        elif args.clear_ranked_ledger:
            result = clear_ranked_ledger()
        elif args.install:
            result = install_environment(args.owner)
        else:
            result = check_environment()
    except Exception as error:
        result = {'ready': False, 'state': 'error', 'error': str(error)}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    temp = args.report.with_suffix('.tmp')
    temp.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    temp.replace(args.report)
    return 0 if result.get('ready') else 2


if __name__ == '__main__':
    raise SystemExit(main())
