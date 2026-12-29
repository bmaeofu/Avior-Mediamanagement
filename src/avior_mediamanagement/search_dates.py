"""Inclusive local calendar intervals for the dated AI search views."""

import re
from datetime import date, timedelta

_DAY = timedelta(days=1)
_NUMBERS = {word: n for n, word in enumerate(
    ('ein', 'zwei', 'drei', 'vier', 'fünf', 'sechs', 'sieben', 'acht', 'neun', 'zehn', 'elf', 'zwölf'), 1
)}
_PERIOD = re.compile(
    r'\b(?:(?P<direction>letzt|vergangen|kommend|nächst|dies|aktuell)(?:e|en|er|es|em)?\s+'
    r'(?:(?P<count>[1-9]\d{0,3}|' + '|'.join(_NUMBERS) + r')\s+)?'
    r'(?P<unit>tag(?:e|en)?|wochen?|monat(?:e|en)?|jahr(?:e|en)?)|'
    r'(?P<day>vorgestern|gestern|heute|morgen|übermorgen))\b', re.IGNORECASE,
)


def _month_start(day: date, offset: int) -> date:
    year, month = divmod(day.year * 12 + day.month - 1 + offset, 12)
    return date(year, month + 1, 1)


def has_time_expression(text: str) -> bool:
    return bool(_PERIOD.search(text))


def search_dates(text: str, today: date) -> dict[str, str]:
    """Leave compound or quoted expressions to the model rather than guessing."""
    plain = re.sub(r'"[^"]*"|„[^“]*“|»[^«]*«', '', text)
    matches = list(_PERIOD.finditer(plain))
    if len(matches) != 1:
        return {}
    match = matches[0]
    if match['day']:
        offset = {'vorgestern': -2, 'gestern': -1, 'heute': 0, 'morgen': 1, 'übermorgen': 2}[match['day'].lower()]
        start = end = today + offset * _DAY
        if re.search(r'\bseit\s*$', plain[:match.start()], re.IGNORECASE):
            end = today
        elif re.search(r'\bab\s*$', plain[:match.start()], re.IGNORECASE):
            return {'from': start.isoformat()}
        elif re.search(r'\bbis\s*$', plain[:match.start()], re.IGNORECASE):
            return {'to': end.isoformat()}
    else:
        direction = match['direction'].lower()
        shift = -1 if direction in ('letzt', 'vergangen') else 1 if direction in ('kommend', 'nächst') else 0
        unit = match['unit'].lower()
        raw = match['count']
        if unit.startswith('jahr') and re.search(r'\b(?:produziert|gedreht|erschienen|aus dem|aus den|produktionsjahr)\b', plain, re.IGNORECASE):
            return {}
        n = int(raw) if raw and raw.isdigit() else _NUMBERS.get((raw or '').lower(), 1)
        if raw and shift and n <= 1000:
            if unit.startswith(('tag', 'woche')):
                delta = (n * (7 if unit.startswith('woche') else 1) - 1) * _DAY
                start, end = (today - delta, today) if shift < 0 else (today, today + delta)
            else:
                months = shift * n * (12 if unit.startswith('jahr') else 1)
                first = _month_start(today, months)
                last = _month_start(first, 1) - _DAY
                boundary = first.replace(day=min(today.day, last.day))
                start, end = (boundary + _DAY, today) if shift < 0 else (today, boundary - _DAY)
        elif raw:
            return {}
        elif unit.startswith('woche'):
            start = today + (7 * shift - today.weekday()) * _DAY
            end = start + 6 * _DAY
        elif unit.startswith('monat'):
            start, end = _month_start(today, shift), _month_start(today, shift + 1) - _DAY
        elif unit.startswith('jahr'):
            start, end = date(today.year + shift, 1, 1), date(today.year + shift, 12, 31)
        else:
            start = end = today + shift * _DAY
    return {'from': start.isoformat(), 'to': end.isoformat()}
