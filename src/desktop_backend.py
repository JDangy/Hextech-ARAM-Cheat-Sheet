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


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--install', action='store_true')
    parser.add_argument('--owner', type=int)
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    try:
        result = install_environment(args.owner) if args.install else check_environment()
    except Exception as error:
        result = {'ready': False, 'state': 'error', 'error': str(error)}
    args.report.parent.mkdir(parents=True, exist_ok=True)
    temp = args.report.with_suffix('.tmp')
    temp.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
    temp.replace(args.report)
    return 0 if result.get('ready') else 2


if __name__ == '__main__':
    raise SystemExit(main())
