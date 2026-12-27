#!/usr/bin/env python3
"""Сверяет цены моделей в server.py с официальными страницами Anthropic и OpenAI.

  python3 scripts/check_prices.py

Код выхода: 0 — всё сходится, 1 — есть расхождения (список в stdout, в Markdown),
2 — сверить не вышло: нет сети или поменялась разметка страницы.
Раз в неделю его запускает .github/workflows/prices.yml и заводит issue.
"""
import os
import re
import sys
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import server  # noqa: E402

CLAUDE_URL = 'https://platform.claude.com/docs/en/about-claude/pricing'
OPENAI_URL = 'https://developers.openai.com/api/docs/pricing'
# есть на страницах, но в журналах Claude Code и Codex их не ждём
SKIP = {'claude-mythos-5-2', 'claude-mythos-5-1', 'claude-mythos-5', 'claude-opus-4-1', 'claude-opus-4', 'claude-sonnet-4',
        'gpt-5.5-pro', 'gpt-5.4-pro', 'gpt-5.2-pro', 'gpt-4.1', 'gpt-4.1-mini', 'gpt-4o', 'gpt-4o-mini'}
GONE = {'gpt-5.3-codex', 'gpt-5'}  # со страниц уже сняты, но история трат по ним нужна
PROMO = {('gpt-6.2-astra', 'ultrafast'), ('gpt-6.2-sol', 'ultrafast')}  # акция до 28 февраля 2027, сервер считает полную цену
MODES = {'Standard': '', 'Fast': 'fast', 'Ultrafast': 'ultrafast'}  # раздел страницы OpenAI → режим в server.cost_parts
KINDS = ('вход', 'выход', 'чтение кэша', 'запись в кэш', 'долгая запись в кэш')
CLAUDE_COLUMNS = ('Base input tokens', 'Output tokens', 'Cache hits and refreshes', '5m cache writes', '1h cache writes')
OPENAI_COLUMNS = ('input', 'output', 'cached input', '30m write')  # 12h write не сверяем: срока записи в журналах Codex нет


def page(url):
    """Страница в Markdown: таблицы в ней разбираются без HTML."""
    request = urllib.request.Request(url + '.md', headers={'User-Agent': 'price-check'})
    with urllib.request.urlopen(request, timeout=40) as r:
        return r.read().decode()


def rows(text):
    """Строки таблиц: (заголовок раздела, {колонка: ячейка})."""
    section, head = '', None
    for line in text.splitlines():
        if line.startswith('#'):
            section = line.strip('# ')
        if not line.startswith('|'):
            head = None
            continue
        cells = [c.strip() for c in line.strip().strip('|').split('|')]
        if head is None:
            head = cells
        elif not re.match(r':?-+:?$', cells[0]):
            yield section, dict(zip(head, cells))


def usd(cell):
    m = re.match(r'\$(\d+(?:\.\d+)?)', cell or '')
    return float(m.group(1)) if m else None


def claude_prices(text):
    """{(модель, режим): {'short': цены по KINDS, 'long': они же для длинного запроса, 'limit': порог}}"""
    found = {}
    for section, row in rows(text):
        m = re.match(r'Claude ([A-Z][a-z]+) (\d+(?:\.\d+)?)(?: \(for prompts (up to|over) ([\d,]+) tokens\))?', row.get('Model', ''))
        if not m:
            continue
        model = 'claude-%s-%s' % (m.group(1).lower(), m.group(2).replace('.', '-'))
        if CLAUDE_COLUMNS[0] in row:
            price = found.setdefault((model, ''), {})
            price['long' if m.group(3) == 'over' else 'short'] = [usd(row.get(c)) for c in CLAUDE_COLUMNS]
            if m.group(4):
                price['limit'] = int(m.group(4).replace(',', ''))
        elif section.startswith('Fast mode'):
            found[model, 'fast'] = {'short': [usd(row.get('Input')), usd(row.get('Output')), None, None, None]}
    return found


def openai_prices(text):
    limit = re.search(r'up to ([\d,]+) input tokens', text)
    if not limit:
        raise ValueError('не найден порог длинного запроса')
    found = {}
    for section, row in rows(text):
        m = re.match(r'gpt-[a-z0-9.-]+', row.get('Model', ''))
        mode = re.match(r'(\w+) pricing data', section)
        if not m or not mode or mode.group(1) not in MODES:
            continue
        price = found.setdefault((m.group(0), MODES[mode.group(1)]), {})
        columns = {k.lower(): v for k, v in row.items()}
        short, long = ([usd(columns.get(kind + c)) for c in OPENAI_COLUMNS] for kind in ('short context ', 'long context '))
        price['short'] = short if any(short) else [usd(columns.get(c)) for c in OPENAI_COLUMNS]
        if any(long):
            price.update(long=long, limit=int(limit.group(1).replace(',', '')))
    return found


def ours(model, mode, n):
    """Сколько сервер возьмёт за 1M токенов по каждой статье, если их в запросе по n. Считает сам сервер,
    поэтому сверяются и PRICES, и LONG, и быстрые режимы, и формула."""
    usage = {'input_tokens': n, 'output_tokens': n, 'cache_read_input_tokens': n, 'speed': mode}
    brief, hour = (server.cost_parts(model, dict(usage, cache_creation={kind: n})) for kind in ('ephemeral_5m_input_tokens', 'ephemeral_1h_input_tokens'))
    return [x * 1e6 / n for x in brief + hour[3:]]


def new_model(model, site):
    base = site[model, '']
    short, long = base['short'], base.get('long')
    lines = ['`PRICES`: `%r: (%r, %r, %r),`' % (model, *short[:3])]
    if long:
        lines.append('`LONG`: `%r: (%s, %g, %g),`' % (model, format(base['limit'], '_'), long[0] / short[0], long[1] / short[1]))
    fast = site.get((model, 'fast'))
    if fast and fast['short'][0] != 2 * short[0]:
        lines.append('`FAST`: `%r: %g,`' % (model, fast['short'][0] / short[0]))
    return '**%s**: новая модель. Дописать в `server.py`: %s' % (model, '; '.join(lines))


def differences(model, mode, price):
    name = '**%s**%s' % (model, ', режим ' + mode if mode else '')
    # у модели без надбавки длинный запрос стоит столько же; в быстрых режимах цены длинного может просто не быть
    pairs = [('', price['short'], 1), (', длинный запрос', price.get('long') or (None if mode else price['short']), 10 ** 6)]
    for what, theirs, n in pairs:
        for kind, want, got in zip(KINDS, theirs or [], ours(model, mode, n)):
            if want is not None and abs(want - got) > 1e-6:
                yield '%s%s, %s: на странице $%g, у нас $%g' % (name, what, kind, want, got)
    limit = server.LONG.get(model, (None,))[0]
    if not mode and price.get('limit') and limit and limit != price['limit']:
        yield '%s: длинный запрос на странице начинается с %d токенов, у нас с %d' % (name, price['limit'], limit)


def compare(claude, openai):
    """Расхождения строками Markdown. ValueError — страница изменилась так, что сверять нечего."""
    site = {**claude_prices(claude), **openai_prices(openai)}
    for start, mode in (('claude-', ''), ('claude-', 'fast'), ('gpt-', ''), ('gpt-', 'fast')):
        if not any(model.startswith(start) and m == mode for model, m in site):
            raise ValueError('не нашлась таблица цен: %s %s' % (start, mode or 'обычный режим'))
    for (model, mode), price in site.items():
        if None in price.get('short', [None])[:2]:
            raise ValueError('не разобрались цены: %s %s' % (model, mode))
    found = []
    for (model, mode), price in site.items():
        if model in SKIP or (model, mode) in PROMO:
            continue
        if model in server.PRICES:
            found += differences(model, mode, price)
        elif not mode:
            found.append(new_model(model, site))
    found += ['**%s**: на странице больше нет. Если модель сняли, дописать в `GONE` в `scripts/check_prices.py`' % model
              for model in server.PRICES if (model, '') not in site and model not in GONE]
    found += ['На странице OpenAI новый режим %s: дописать в `TIERS` и `cost_parts` в `server.py`' % mode
              for mode in re.findall(r'^### (\w+) pricing data', openai, re.M) if mode not in MODES and mode != 'Batch']
    return found


def main():
    try:
        found = compare(page(CLAUDE_URL), page(OPENAI_URL))
    except (OSError, ValueError) as e:
        print('Сверить цены не вышло: %s' % e, file=sys.stderr)
        return 2
    if not found:
        print('Цены сходятся: моделей в server.py %d.' % len(server.PRICES))
        return 0
    print('Цены в `server.py` разошлись с официальными страницами [Anthropic](%s) и [OpenAI](%s):\n' % (CLAUDE_URL, OPENAI_URL))
    print('\n'.join('- ' + line for line in found))
    print('\nПосле правки перезапустите сервер: прошлые траты новой модели он пересчитает сам. '
          'Модель, которая не нужна, дописывается в `SKIP` в `scripts/check_prices.py`.')
    return 1


if __name__ == '__main__':
    sys.exit(main())
