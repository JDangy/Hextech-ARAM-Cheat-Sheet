"""Private desktop actions. This module never launches the assistant itself.

Only the visible controller owns helper lifetime. An OCR install finishing after
the user closes the window must not unexpectedly start background workers.
"""
import argparse
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path

_PATCH_NUM_RE = re.compile(r'^(\d+)\.(\d+)')
SNAPSHOT_MAX_AGE_DAYS = 21


def _parse_patch_tuple(raw):
    if not isinstance(raw, str):
        return None
    m = _PATCH_NUM_RE.match(raw.strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def _parse_iso_utc(raw):
    if not isinstance(raw, str) or not raw.strip():
        return None
    text = raw.strip()
    if text.endswith('Z'):
        text = text[:-1] + '+00:00'
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    return dt.astimezone(timezone.utc) if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def check_environment(check=None):
    current = 'E10'
    def stage(value):
        nonlocal current
        current = value
    try:
        if check is None:
            from portable_boot import self_check
            result = self_check(stage)
        else:
            result = check()
        if type(result.get('ready')) is not bool:
            return {'ready': False, 'state': 'error', 'error': 'E09'}
        if result['ready']:
            return {'ready': True, 'state': 'ready'}
        if result.get('ocr') == 'missing':
            return {'ready': False, 'state': 'missing'}
        return {'ready': False, 'state': 'error', 'error': 'E13'}
    except Exception as error:
        native = getattr(error, 'winerror', None)
        code = {225:'E05', 226:'E05', 5:'E02', 39:'E06', 112:'E06'}.get(native, current)
        return {'ready': False, 'state': 'error', 'error': code}


def install_environment(owner=None, probe=None, install=None, check=None):
    import ocr_setup
    probe = probe or ocr_setup.probe_ocr
    install = install or ocr_setup.install_windows_ocr
    before = probe()
    if before.ready:
        return check_environment(check)
    # Failed detection is not evidence that a component is absent.
    if before.state != 'missing':
        return {'ready': False, 'state': 'error', 'error': 'E13'}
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


def _active_probe_dir(probe_dir=None):
    if probe_dir is not None:
        return Path(probe_dir)
    env_probe = os.environ.get('LOL_PROBE')
    if env_probe and env_probe.strip():
        return Path(env_probe.strip())
    from runtime_paths import PROBE
    return Path(PROBE)


def _ranked_data_dir(probe_dir=None):
    return _active_probe_dir(probe_dir) / 'ranked-data'


def _ranked_assets_dir(probe_dir=None):
    return _active_probe_dir(probe_dir) / 'ranked-assets'


def _read_json_safe(path):
    try:
        if not path.is_file():
            return None
        doc = json.loads(path.read_text(encoding='utf-8'))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def _read_sync_status_light(probe_dir=None):
    """Pure-stdlib equivalent of `ranked_data_updater.read_sync_status` without importing PIL/urllib."""
    data_dir = _ranked_data_dir(probe_dir)
    doc = _read_json_safe(data_dir / 'sync-status.json')
    if doc is not None:
        return doc
    mf = _read_json_safe(data_dir / 'manifest.json')
    if mf is not None:
        return {
            'state': 'up_to_date',
            'patch': str(mf.get('patch') or ''),
            'updatedAt': str(mf.get('updatedAt') or ''),
            'sources': list(mf.get('sources') or []),
            'degradedSource': mf.get('degradedSource'),
            'message': '已是最新排位数据',
        }
    return {
        'state': 'idle',
        'patch': '',
        'message': '',
    }


def _installed_game_build_light():
    """Pure-stdlib/ctypes version lookup avoiding `data_update` (urllib/ssl/data_snapshot) import."""
    if os.name != 'nt':
        return None
    import ctypes
    from ctypes import wintypes
    from game_cfg import find_cfg

    try:
        config = find_cfg()
        if not config:
            return None
        executable = str(Path(config).parent.parent / 'League of Legends.exe')
        version = ctypes.WinDLL('version', use_last_error=True)
        version.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
        version.GetFileVersionInfoSizeW.restype = wintypes.DWORD
        version.GetFileVersionInfoW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
        version.VerQueryValueW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.UINT)]
        size = version.GetFileVersionInfoSizeW(executable, None)
        if not size:
            return None
        buffer = ctypes.create_string_buffer(size)
        fixed, length = ctypes.c_void_p(), wintypes.UINT()
        if not version.GetFileVersionInfoW(executable, 0, size, buffer):
            return None
        if not version.VerQueryValueW(buffer, '\\', ctypes.byref(fixed), ctypes.byref(length)) or length.value < 16:
            return None
        signature, _, high, low = ctypes.cast(fixed, ctypes.POINTER(wintypes.DWORD * 4)).contents
        if signature == 0xFEEF04BD:
            return '.'.join(map(str, (high >> 16, high & 65535, low >> 16, low & 65535)))
    except (OSError, ValueError):
        return None
    return None


def _active_ranked_version_dir(probe_dir=None):
    data_dir = _ranked_data_dir(probe_dir)
    ptr = _read_json_safe(data_dir / 'active.json')
    if not isinstance(ptr, dict):
        return None
    ver = ptr.get('version')
    if not isinstance(ver, str) or not ver.strip() or '/' in ver or '\\' in ver or '..' in ver:
        return None
    target = data_dir / 'versions' / ver.strip()
    return target if target.is_dir() else None


def _find_ranked_snapshot_file(filename, probe_dir=None):
    active_ver = _active_ranked_version_dir(probe_dir)
    if active_ver is not None:
        cand = active_ver / filename
        if cand.is_file():
            return cand, True
    hot = _ranked_data_dir(probe_dir) / filename
    if hot.is_file():
        return hot, True
    bundled = _find_bundled_file(Path('data') / filename)
    return bundled, False


def _count_perk_icons(probe_dir=None):
    names = set()
    hot_dir = _ranked_assets_dir(probe_dir) / 'perks'
    if hot_dir.is_dir():
        for p in hot_dir.iterdir():
            if p.is_file() and p.suffix.lower() == '.png':
                names.add(p.name.lower())
    bundled_dir = _find_bundled_dir(Path('assets') / 'perks')
    if bundled_dir is not None:
        for p in bundled_dir.iterdir():
            if p.is_file() and p.suffix.lower() == '.png':
                names.add(p.name.lower())
    return len(names)


def ranked_data_status(db_path=None, *, installed_build_fn=None, now_utc=None, probe_dir=None):
    """Collect offline Ranked snapshot metrics, staleness status, sync status, and local 14m SQLite ledger status."""
    from ranked_ledger import RankedLedgerStore, default_ledger_db_path

    counter = {'exists': False, 'patch': '', 'generatedAt': '', 'champions': 0, 'consensus': 0}
    counter_path, hot_c = _find_ranked_snapshot_file('ranked-counters-dual.json', probe_dir=probe_dir)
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
                'generatedAt': str(raw.get('generatedAt') or ''),
                'champions': len(champs),
                'consensus': consensus,
            }
        except (OSError, ValueError):
            pass

    runes = {'exists': False, 'patch': '', 'generatedAt': '', 'champions': 0, 'pages': 0, 'icons': 0}
    runes_path, hot_r = _find_ranked_snapshot_file('ranked-runes-dual.json', probe_dir=probe_dir)
    icon_count = _count_perk_icons(probe_dir=probe_dir)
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
                'generatedAt': str(raw.get('generatedAt') or ''),
                'champions': len(champs),
                'pages': pages,
                'icons': icon_count,
            }
        except (OSError, ValueError):
            runes['icons'] = icon_count
    else:
        runes['icons'] = icon_count

    insights = {'exists': False, 'patch': '', 'generatedAt': '', 'champions': 0, 'soloKills': 0, 'itemPrices': 0}
    insights_path, hot_i = _find_ranked_snapshot_file('ranked-insights-dual.json', probe_dir=probe_dir)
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
                'generatedAt': str(raw.get('generatedAt') or ''),
                'champions': len(champs),
                'soloKills': solo_kills,
                'itemPrices': len(prices),
            }
        except (OSError, ValueError):
            pass

    using_hot = bool(hot_c and hot_r and hot_i)
    sync_info = _read_sync_status_light(probe_dir)

    # Evaluate offline snapshot staleness against installed game build and 21-day freshness threshold.
    installed_build = None
    try:
        if installed_build_fn is not None:
            installed_build = installed_build_fn()
        else:
            installed_build = _installed_game_build_light()
    except Exception:
        installed_build = None

    installed_tuple = _parse_patch_tuple(installed_build)
    installed_patch = f'{installed_tuple[0]}.{installed_tuple[1]}' if installed_tuple else ''

    snap_items = (counter, runes, insights)
    parsed_snaps = [(_parse_patch_tuple(item.get('patch')), item.get('patch') or '') for item in snap_items if item.get('exists')]
    valid_snap_tuples = [pair for pair in parsed_snaps if pair[0] is not None]
    oldest_snap_tuple = min(valid_snap_tuples, key=lambda p: p[0])[0] if valid_snap_tuples else None
    snapshot_patch = f'{oldest_snap_tuple[0]}.{oldest_snap_tuple[1]}' if oldest_snap_tuple else (
        next((item.get('patch') or '' for item in snap_items if item.get('exists') and item.get('patch')), '')
    )

    now_dt = now_utc if isinstance(now_utc, datetime) else datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)
    gen_dates = [_parse_iso_utc(item.get('generatedAt')) for item in snap_items if item.get('exists')]
    valid_dates = [dt for dt in gen_dates if dt is not None]
    snapshot_age_days = None
    if valid_dates:
        oldest_dt = min(valid_dates)
        snapshot_age_days = max(0, int((now_dt - oldest_dt).total_seconds() // 86400))

    stale = False
    stale_reason = ''
    stale_message = ''
    if not any(item.get('exists') for item in snap_items):
        stale = True
        stale_reason = 'missing'
        stale_message = '排位数据尚未就绪，请点击「检查更新」获取最新数据。'
    elif installed_tuple and oldest_snap_tuple and oldest_snap_tuple < installed_tuple:
        stale = True
        stale_reason = 'behind_client'
        stale_message = f'游戏已更新至 {installed_patch}，当前排位数据仍为 {snapshot_patch}，建议检查更新。'
    elif snapshot_age_days is not None and snapshot_age_days > SNAPSHOT_MAX_AGE_DAYS:
        stale = True
        stale_reason = 'expired_age'
        stale_message = f'排位数据已超过 {SNAPSHOT_MAX_AGE_DAYS} 天未更新，建议检查更新。'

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
        'installedPatch': installed_patch,
        'snapshotPatch': snapshot_patch,
        'snapshotAgeDays': snapshot_age_days,
        'stale': stale,
        'staleReason': stale_reason,
        'staleMessage': stale_message,
        'usingHotData': using_hot,
        'sync': sync_info,
    }


def trigger_ranked_data_sync(*, force=True, probe_dir=None):
    """Run one direct local ranked data sync (used by desktop backend when overlay scheduler is paused)."""
    import data_update
    import ranked_data_updater as rdu

    res = rdu.sync_ranked_data(
        probe_dir=probe_dir,
        force=force,
        pause_check=lambda: 'in_match' if data_update.game_busy() else None,
    )
    return dict(res, ready=res.get('state') in ('updated', 'up_to_date', 'paused', 'skipped_degraded'))


def pause_ranked_data_sync(*, probe_dir=None):
    """Signal any running ranked data sync to pause cleanly and preserve resumable checkpoints."""
    import ranked_data_updater as rdu

    rdu.write_sync_command('pause', probe_dir=probe_dir)
    return {'ready': True, 'state': 'paused', 'message': '已暂停更新'}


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


def _read_ranked_sgp_enabled(probe_dir=None):
    """Read user's `ranked_sgp_enabled` preference from local settings.json (default True if absent)."""
    try:
        settings_path = _active_probe_dir(probe_dir) / 'settings.json'
        if not settings_path.is_file():
            return True
        doc = json.loads(settings_path.read_text(encoding='utf-8'))
        if isinstance(doc, dict) and 'ranked_sgp_enabled' in doc:
            return bool(doc['ranked_sgp_enabled'])
    except (OSError, ValueError, TypeError):
        pass
    return True


def ranked_ledger_dashboard(db_path=None, limit_recent=20, *, sync=False, max_sync_games=35, probe_dir=None, sgp_enabled=None, budget_s=45.0):
    """Aggregate the local 14m ranked laning ledger for the desktop review page.

    Default (`sync=False`) is strictly read-only with zero network calls and zero heavy imports.
    When `sync=True` (explicit user click on Refresh button), performs one phase-gated recent
    ranked sync (strictly skipped during active matches, honoring user's `ranked_sgp_enabled`
    preference and a bounded internal budget below the desktop timeout) before aggregating.
    """
    from ranked_ledger import summarize_ledger_dashboard

    sync_result = None
    if sync:
        from ranked_ledger import RankedLedgerService, RankedLedgerStore
        from ranked_stats import LocalRankedClient

        eff_sgp = (
            (lambda: _read_ranked_sgp_enabled(probe_dir))
            if sgp_enabled is None else sgp_enabled
        )
        store = RankedLedgerStore(db_path)
        client = LocalRankedClient(max_workers=1, sgp_enabled=eff_sgp)
        svc = RankedLedgerService(
            store=store,
            client=client,
            polite_delay_range=(0.10, 0.18),
        )
        try:
            sync_result = svc.sync_recent_now(max_games=max_sync_games, budget_s=budget_s)
        except Exception as exc:
            err_code = re.sub(r'[^A-Za-z0-9_]', '', type(exc).__name__)[:40] or 'Exception'
            sync_result = {
                'synced': False,
                'reason': 'error',
                'errorCode': err_code,
                'updated': 0,
                'deleted': 0,
            }
        finally:
            svc.close()
            client.close()

    dash = summarize_ledger_dashboard(db_path=db_path, limit_recent=limit_recent)
    if sync_result is not None and isinstance(dash, dict):
        dash['syncResult'] = sync_result
    return dash


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--install', action='store_true')
    parser.add_argument('--owner', type=int)
    parser.add_argument('--ranked-status', action='store_true')
    parser.add_argument('--ranked-ledger-dashboard', action='store_true')
    parser.add_argument('--sync', action='store_true')
    parser.add_argument('--clear-ranked-ledger', action='store_true')
    parser.add_argument('--sync-ranked-data', action='store_true')
    parser.add_argument('--pause-ranked-sync', action='store_true')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    is_env_action = not (
        args.ranked_status
        or args.ranked_ledger_dashboard
        or args.clear_ranked_ledger
        or args.sync_ranked_data
        or args.pause_ranked_sync
    )
    try:
        if args.ranked_status:
            result = ranked_data_status()
        elif args.ranked_ledger_dashboard:
            result = ranked_ledger_dashboard(sync=bool(args.sync))
        elif args.clear_ranked_ledger:
            result = clear_ranked_ledger()
        elif args.sync_ranked_data:
            result = trigger_ranked_data_sync(force=True)
        elif args.pause_ranked_sync:
            result = pause_ranked_data_sync()
        elif args.install:
            result = install_environment(args.owner)
        else:
            result = check_environment()
    except Exception as error:
        result = {'ready': False, 'state': 'error', 'error': 'E09' if is_env_action else str(error)}
    # Bound only the environment check / install reply; never strip ranked fields.
    if is_env_action:
        report = {'ready': result.get('ready') is True, 'state': result['state']}
        if report['state'] == 'error':
            known = ('E02', 'E05', 'E06', 'E10', 'E11', 'E12', 'E13')
            report['error'] = result.get('error') if result.get('error') in known else 'E09'
        result = report
    args.report.parent.mkdir(parents=True, exist_ok=True)
    temp = args.report.with_suffix('.tmp')
    try:
        temp.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
        temp.replace(args.report)
    finally:
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
    return 0 if result.get('ready') else 2


if __name__ == '__main__':
    raise SystemExit(main())
