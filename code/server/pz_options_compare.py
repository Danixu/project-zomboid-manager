"""Compare the saved PZ server INI with the options loaded by the running server.

``showoptions`` is requested only on demand (never in the periodic status
polling). This module normalises keys/values and masks secrets before the
result is sent to the browser.
"""

from __future__ import annotations

import re

from . import pz_config, pz_ini_editor, pz_stats

_SENSITIVE = re.compile(r'(password|token|secret|webhook)', re.IGNORECASE)


class CompareError(Exception):
    """The comparison could not be produced."""


def _key(name: str) -> str:
    return (name or '').strip().lower()


def _normalise(value) -> str:
    text = str(value if value is not None else '').strip()
    lowered = text.lower()
    if lowered in ('true', 'false'):
        return lowered
    try:
        return f'num:{float(text):.10g}'
    except ValueError:
        return text.replace('\\n', '\n')


def _display(key: str, value: str) -> str:
    if _SENSITIVE.search(key or ''):
        return '••••••'
    return value


def compare_configuration(servername: str | None = None) -> dict:
    """Return differences between the saved INI and PZ ``showoptions``.

    Statuses:
    - ``different``: present in both with different values;
    - ``missing``: saved in the INI but not reported by the running server;
    - ``runtime_only``: reported by the server but not present in the INI.

    Matching keys are counted, not returned.
    """
    ini_options = pz_ini_editor.options(servername)
    if not ini_options:
        raise CompareError('The saved server INI is empty or does not exist.')

    runtime_options = pz_stats.effective_options(servername=servername)
    runtime = {_key(item['key']): item for item in runtime_options}
    ini = {}
    for item in ini_options:
        ini[_key(item['key'])] = item

    rows: list[dict] = []
    matching = 0
    for key, item in ini.items():
        other = runtime.get(key)
        if other is None:
            rows.append({
                'key': item['key'],
                'ini': _display(item['key'], item['value']),
                'runtime': '',
                'status': 'missing',
            })
        elif _normalise(item['value']) != _normalise(other['value']):
            rows.append({
                'key': item['key'],
                'ini': _display(item['key'], item['value']),
                'runtime': _display(other['key'], other['value']),
                'status': 'different',
            })
        else:
            matching += 1

    for key, item in runtime.items():
        if key in ini:
            continue
        rows.append({
            'key': item['key'],
            'ini': '',
            'runtime': _display(item['key'], item['value']),
            'status': 'runtime_only',
        })

    order = {'different': 0, 'missing': 1, 'runtime_only': 2}
    rows.sort(key=lambda row: (order.get(row['status'], 9), row['key'].lower()))
    counts = {
        'total': len(rows),
        'different': sum(1 for row in rows if row['status'] == 'different'),
        'missing': sum(1 for row in rows if row['status'] == 'missing'),
        'runtime_only': sum(1 for row in rows if row['status'] == 'runtime_only'),
        'matching': matching,
    }
    return {
        'rows': rows,
        'counts': counts,
        'ini_path': str(pz_config.server_ini_path(servername)),
        'servername': servername or '',
    }
