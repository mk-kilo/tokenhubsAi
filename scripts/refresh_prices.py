#!/usr/bin/env python3
"""Regenerate src/tokenhubs/data/prices.json from the tokenhubs.dev calculator data.

Source of truth: the MODELS array in tokenhubs-site/index.html (the page that
tokenhubs-tools/build_site.py embeds into worker.js), plus scripts/official_overrides.json.

Rules (keep them; they are what makes the dataset honest):
  * Only official-provider prices are bundled, in the currency the provider publishes
    (entries may carry currency: "CNY"). Any entry with Ofox-sourced prices makes the
    script stop, because Ofox's terms do not allow redistributing its catalog data.
  * Every price carries source_url, source_type and checked_at. checked_at is
    the date recorded in the site data (officialChecked on the entry, or the
    "Official USD list prices for ... were checked ... on <date>" sentence).
    If no date can be found the script stops instead of guessing.
  * The script never commits, pushes or publishes. It writes the file and
    prints a diff summary; a human reviews and releases.

Outputs (kept identical):
  data/prices.json, data/prices.csv          standalone dataset at the repo root (see data/SCHEMA.md)
  src/tokenhubs/data/prices.json             copy bundled in the Python package

Usage: python3 scripts/refresh_prices.py [--site PATH_OR_URL] [--check]
  --site   https://tokenhubs.dev/ (default) or a local index.html path
           (the live page serves the same MODELS data; the weekly GitHub workflow uses the URL)
  --check  exit 1 if the regenerated data differs from the committed files (writes nothing)
"""
import json, os, re, sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, 'src', 'tokenhubs', 'data', 'prices.json')
ROOT_JSON = os.path.join(ROOT, 'data', 'prices.json')
ROOT_CSV = os.path.join(ROOT, 'data', 'prices.csv')
CSV_FIELDS = ['model', 'name', 'provider', 'currency', 'period', 'input_per_mtok', 'output_per_mtok',
              'cache_read_per_mtok', 'source_type', 'source_url', 'checked_at', 'note']
DEFAULT_SITE = 'https://tokenhubs.dev/'


def arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default


def parse_models(html):
    i = html.index('const MODELS = [')
    j = html.index('];', i)
    body = html[i:j]
    entries = []
    for block in re.findall(r'\{([^{}]*)\}', body):
        e = {}
        for k, v in re.findall(r'(\w+):\s*("(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?)', block):
            e[k] = json.loads(v) if v.startswith('"') else float(v)
        if 'id' in e:
            entries.append(e)
    if not entries:
        raise SystemExit('no MODELS entries found')
    return entries


def provider_dates(html):
    """Map provider name -> checked date from the site's own sources sentence."""
    m = re.search(r'Official USD list prices for (.+?) were checked on the provider pages on <strong>(\d{4}-\d{2}-\d{2})</strong>', html)
    if not m:
        raise SystemExit('could not find the official-prices checked sentence in index.html')
    names = [n.strip() for n in re.split(r',\s*(?:and\s+)?|\s+and\s+', m.group(1)) if n.strip()]
    return {n: m.group(2) for n in names}


def num(x):
    return int(x) if float(x).is_integer() else x


def build(html, overrides):
    dates = provider_dates(html)
    models = {}
    order = []
    for e in parse_models(html):
        sid = e['id']
        period = None
        mid = sid
        mm = re.match(r'^(.*)-(peak|offpeak)$', sid)
        if mm:
            mid, period = mm.group(1), mm.group(2)
        checked = e.get('officialChecked') or dates.get(e['provider'])
        if not checked:
            raise SystemExit('no recorded checked date for %s (%s)' % (sid, e['provider']))
        name = re.sub(r'\s*\((Peak|Off-Peak)\)$', '', e.get('name', sid))
        if mid not in models:
            models[mid] = {'id': mid, 'name': name, 'provider': e['provider'], 'aliases': [], 'site_ids': {}, 'prices': []}
            order.append(mid)
        m = models[mid]
        m['site_ids'][period or 'default'] = sid
        if period:
            m['aliases'].append(sid)
        if e.get('priceBasis') == 'ofox-catalog' or 'ofox' in json.dumps(e).lower():
            # Ofox's terms do not allow redistributing its catalog data; never bundle it.
            raise SystemExit('refusing to bundle %s: its price data is Ofox-sourced' % sid)
        cur = e.get('currency', 'USD')
        if cur not in ('USD', 'CNY'):
            raise SystemExit('unsupported currency %r for %s' % (cur, sid))
        m['prices'].append({'currency': cur, 'period': period, 'input': num(e['input']), 'output': num(e['output']),
                            'cache_read': num(e['cached']) if 'cached' in e else None,
                            'source_url': e['sourceUrl'], 'source_type': 'official', 'checked_at': checked,
                            'note': e.get('note', '')})
    for mid, extra in overrides.get('extra_prices', {}).items():
        if mid not in models:
            raise SystemExit('override for unknown model %s' % mid)
        models[mid]['prices'].extend(extra)
    for mid, a in overrides.get('aliases', {}).items():
        models[mid]['aliases'].extend(a['names'])
    out = []
    for mid in order:
        m = models[mid]
        if not m['prices']:
            continue
        m['periods'] = sorted({p['period'] for p in m['prices'] if p['period']}, key=['peak', 'offpeak'].index)
        m['currencies'] = sorted({p['currency'] for p in m['prices']}, key=lambda c: (c != 'USD', c))
        out.append(m)
    all_dates = sorted({p['checked_at'] for m in out for p in m['prices']})
    return {
        'schema_version': 1,
        'unit': 'per 1M tokens',
        'description': 'Official list prices transcribed from provider pricing pages. Estimates, not invoices.',
        'generated_from': 'tokenhubs.dev calculator data (official-source entries only) + scripts/official_overrides.json',
        'oldest_checked_at': all_dates[0],
        'newest_checked_at': all_dates[-1],
        'period_rules': {'deepseek': 'peak = Mon-Fri 01:00-04:00 and 06:00-10:00 UTC (Beijing 9:00-12:00, 14:00-18:00), excluding Chinese public holidays; all other time is off-peak'},
        'models': out,
    }


def summarize(old, new):
    def flat(d):
        r = {}
        for m in (d or {}).get('models', []):
            for p in m['prices']:
                r[(m['id'], p['currency'], p['period'])] = (p['input'], p['output'], p['cache_read'], p['checked_at'])
        return r
    a, b = flat(old), flat(new)
    lines = []
    for k in sorted(set(a) | set(b), key=str):
        if k not in a:
            lines.append('+ %s %s %s %s' % (k[0], k[1], k[2] or '', b[k]))
        elif k not in b:
            lines.append('- %s %s %s %s' % (k[0], k[1], k[2] or '', a[k]))
        elif a[k] != b[k]:
            lines.append('~ %s %s %s %s -> %s' % (k[0], k[1], k[2] or '', a[k], b[k]))
    return lines


def read_site(site):
    if site.startswith('http://') or site.startswith('https://'):
        import urllib.request
        req = urllib.request.Request(site, headers={'User-Agent': 'tokenhubs-refresh'})
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read().decode('utf-8')
    return open(site, encoding='utf-8').read()


def to_csv(data):
    import csv, io
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\n')
    w.writerow(CSV_FIELDS)
    for m in data['models']:
        for p in m['prices']:
            w.writerow([m['id'], m['name'], m['provider'], p['currency'], p['period'] or '', p['input'], p['output'],
                        '' if p['cache_read'] is None else p['cache_read'], p['source_type'], p['source_url'],
                        p['checked_at'], p.get('note', '')])
    return buf.getvalue()


def main():
    site = arg('--site', DEFAULT_SITE)
    html = read_site(site)
    overrides = json.load(open(os.path.join(HERE, 'official_overrides.json'), encoding='utf-8'))
    new = build(html, overrides)
    old = json.load(open(OUT, encoding='utf-8')) if os.path.exists(OUT) else None
    changes = summarize(old, new)
    text = json.dumps(new, indent=1, ensure_ascii=False) + '\n'
    csv_text = to_csv(new)
    if '--check' in sys.argv:
        def read(p):
            return open(p, encoding='utf-8').read() if os.path.exists(p) else None
        same = read(OUT) == text and read(ROOT_JSON) == text and read(ROOT_CSV) == csv_text
        print('up to date' if same else 'differs:\n' + '\n'.join(changes or ['(metadata only)']))
        sys.exit(0 if same else 1)
    os.makedirs(os.path.dirname(ROOT_JSON), exist_ok=True)
    for path, body in ((OUT, text), (ROOT_JSON, text), (ROOT_CSV, csv_text)):
        open(path, 'w', encoding='utf-8', newline='').write(body)
    n = sum(len(m['prices']) for m in new['models'])
    print('wrote %s: %d models, %d price rows, checked %s..%s' % (OUT, len(new['models']), n, new['oldest_checked_at'], new['newest_checked_at']))
    print('\n'.join(changes) if changes else 'no price changes')
    print('Review the diff (git diff data/), run the tests, then release by hand. Nothing was committed or published.')


if __name__ == '__main__':
    main()
