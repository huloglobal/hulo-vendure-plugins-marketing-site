#!/usr/bin/env python3
"""
Build static marketing pages for huloglobal.com/vendure-plugins/

Layout:
  /vendure-plugins/                  — catalog + comparison table + FAQ
  /vendure-plugins/<slug>/           — product page (hero + sticky pricing + features + install + FAQ)
  /vendure-plugins/<slug>/install.sh — runnable install script
  /vendure-plugins/<slug>/docs/      — user manual (generated separately)

Drop dist/vendure-plugins into /var/www/huloglobal/current/dist/client/.
"""
from pathlib import Path
import html
import json
import subprocess
import textwrap


def fetch_npm_version(pkg: str) -> str | None:
    """Best-effort fetch of the latest version on the public npm registry.

    Falls back to the hardcoded value in the PLUGINS table when the
    network is unavailable, so the build still works offline."""
    try:
        out = subprocess.check_output(
            ['npm', 'view', pkg, 'version'],
            stderr=subprocess.DEVNULL, timeout=8,
        )
        v = out.decode().strip()
        return v or None
    except Exception:
        return None

HERE = Path(__file__).parent
OUT = HERE / 'dist' / 'vendure-plugins'
PACKAGES_DIR = HERE.parent / 'packages'


def pkg_dir(pkg: str) -> Path:
    """@huloglobal/vendure-plugin-foo -> ../packages/plugin-foo"""
    return PACKAGES_DIR / pkg.split('/')[-1].replace('vendure-', '')


def local_pkg_version(pkg: str) -> str | None:
    """Version from the monorepo package.json — the source of truth when the
    npm registry is unreachable. Beats a frozen literal that goes stale."""
    try:
        return json.loads((pkg_dir(pkg) / 'package.json').read_text())['version']
    except Exception:
        return None


import re as _re


def _md_inline(text: str) -> str:
    """Escape, then apply the tiny markdown subset the changelogs use:
    `code`, **bold** and *emphasis*. Code spans are set aside first (so a
    '*' inside one is left alone) and put back last (so bold or emphasis
    may contain them)."""
    codes = []

    def keep(m):
        codes.append('<code class="font-mono text-[0.85em] bg-ink-100 px-1 py-0.5 rounded">'
                     + html.escape(m.group(1)) + '</code>')
        return f'\x00{len(codes) - 1}\x00'
    out = html.escape(_re.sub(r'`([^`]+)`', keep, text))
    out = _re.sub(r'\*\*([^*]+)\*\*', r'<strong>\1</strong>', out)
    out = _re.sub(r'(?<![\w*])\*(?!\s)([^*\n]+?)(?<!\s)\*(?![\w*])', r'<em>\1</em>', out)
    return _re.sub(r'\x00(\d+)\x00', lambda m: codes[int(m.group(1))], out)


def _is_subheading(text: str) -> bool:
    """A paragraph that is bold from end to end (**Cart abandonment.**) heads
    the entries under it; it is not an entry itself."""
    t = text.strip()
    return bool(_re.fullmatch(r'\*\*[^*]+\*\*[.:]?', t))


def parse_changelog(pkg: str):
    """Parse a Keep-a-Changelog CHANGELOG.md into
    [{'version', 'date', 'intro': [paragraph, ...],
      'sections': [(heading, [entry, ...]), ...]}, ...]
    where an entry is {'text', 'sub': [text, ...], 'tail': text} (a list
    item, its nested '  - ' items and any indented paragraph after them) or
    {'subhead': text} (a paragraph in bold from end to end, which heads the
    entries after it). A paragraph before a release's first ### heading is
    its summary (intro); any other free-standing paragraph inside a section
    is an entry of its own."""
    path = pkg_dir(pkg) / 'CHANGELOG.md'
    if not path.is_file():
        return []
    releases = []
    release = section = None
    in_para = False

    def last_entry():
        if section and section[1] and 'text' in section[1][-1]:
            return section[1][-1]
        return None

    for line in path.read_text(encoding='utf-8').splitlines():
        m = _re.match(r'##\s+\[([^\]]+)\]\s*[—–-]+\s*(\S+)', line)
        if m:
            release = {'version': m.group(1), 'date': m.group(2), 'intro': [], 'sections': []}
            releases.append(release)
            section = None
            in_para = False
            continue
        if release is None:
            continue
        m = _re.match(r'###\s+(.+)', line)
        if m:
            section = (m.group(1).strip(), [])
            release['sections'].append(section)
            in_para = False
            continue
        if _re.match(r'^\[[^\]]+\]:\s', line):  # reference-style link defs
            continue
        indent = len(line) - len(line.lstrip(' '))
        if line.startswith('- ') or line.startswith('* '):
            if section is None:
                section = ('Changes', [])
                release['sections'].append(section)
            section[1].append({'text': line[2:].strip(), 'sub': [], 'tail': ''})
            in_para = False
        elif indent >= 2 and _re.match(r'^\s+[-*]\s', line) and last_entry():
            last_entry()['sub'].append(line.strip()[2:].strip())
        elif indent >= 2 and line.strip() and last_entry():
            e = last_entry()
            if e['sub'] and indent >= 4:
                e['sub'][-1] += ' ' + line.strip()
            elif e['sub']:
                e['tail'] = (e['tail'] + ' ' + line.strip()).strip()
            else:
                e['text'] += ' ' + line.strip()
        elif line.strip():
            if section is None:
                if in_para and release['intro']:
                    release['intro'][-1] += ' ' + line.strip()
                else:
                    release['intro'].append(line.strip())
            else:
                prev = section[1][-1] if section[1] else None
                if in_para and prev is not None:
                    key = 'subhead' if 'subhead' in prev else 'text'
                    prev[key] += ' ' + line.strip()
                else:
                    t = line.strip()
                    section[1].append({'subhead': t[2:].rstrip('.:').rstrip('*').rstrip('.:')}
                                      if _is_subheading(t) else {'text': t, 'sub': [], 'tail': ''})
            in_para = True
        else:
            in_para = False
    return releases


# ── Build inputs ──────────────────────────────────────────────────────
import datetime as _dt
import hashlib as _hashlib
import os as _os
import sys as _sys


def _build_date() -> '_dt.date':
    """The day the changelog "New" pills are measured from. Passed in at build
    time with --build-date=YYYY-MM-DD or HULO_BUILD_DATE=YYYY-MM-DD; without
    either it is the day the build runs. Never a literal in the source."""
    raw = _os.environ.get('HULO_BUILD_DATE', '').strip()
    for arg in _sys.argv[1:]:
        if arg.startswith('--build-date='):
            raw = arg.split('=', 1)[1].strip()
    if not raw:
        return _dt.date.today()
    try:
        return _dt.date.fromisoformat(raw)
    except ValueError:
        raise SystemExit(f'build date {raw!r} is not YYYY-MM-DD')


BUILD_DATE = _build_date()
NEW_DAYS = 30  # a release this many days old or newer gets the "New" pill


def is_new(iso_date: str) -> bool:
    try:
        d = _dt.date.fromisoformat((iso_date or '')[:10])
    except ValueError:
        return False
    return (BUILD_DATE - d).days <= NEW_DAYS


# Shared client code (hulo-ui.js / hulo-ui.css): static files in
# static/vendure-plugins/assets/, copied to dist by emit_assets() and linked
# with a content fingerprint so a changed file is never served from a cache.
ASSETS_SRC = HERE / 'static' / 'vendure-plugins' / 'assets'


def content_hash(path: Path) -> str:
    return _hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def asset_url(name: str) -> str:
    return f'/vendure-plugins/assets/{name}?v={content_hash(ASSETS_SRC / name)}'


UI_JS = asset_url('hulo-ui.js')


# Sources that are not served on their own: build_css.mjs appends
# hulo-ui.css (minified) to pages.css, the one stylesheet every page links.
NOT_SERVED = {'hulo-ui.css'}


def emit_assets() -> None:
    """Copy the shared client assets into dist/vendure-plugins/assets/ (every
    builder calls this, so any one of them leaves a working page)."""
    import shutil
    dest = OUT / 'assets'
    dest.mkdir(parents=True, exist_ok=True)
    for f in ASSETS_SRC.iterdir():
        if f.is_file() and f.name not in NOT_SERVED:
            shutil.copy2(f, dest / f.name)
    for name in NOT_SERVED:
        (dest / name).unlink(missing_ok=True)

# Stylesheet for every generated page: compiled by build_css.mjs from the main
# site's Tailwind theme (global.css) against the generated HTML, so every
# utility class used here exists. ?v= busts caches on each build.
import time as _time
CSS_VERSION = _time.strftime('%Y%m%d%H%M')
ASTRO_CSS = '/vendure-plugins/assets/pages.css?v=' + CSS_VERSION
# The licence pages (buy, forgot, privacy, portal) are served on
# huloglobal.com/licence/; elite.charity forwards the old addresses there.
SITE = 'https://huloglobal.com'
LICENCE_PAGES = SITE + '/licence'
BUY_BASE = LICENCE_PAGES + '/buy'

CURRENCIES = {
    'GBP': {'monthly': '£9.95',  'lifetime': '£199', 'symbol': '£',  'label': 'GBP — British pound'},
    'USD': {'monthly': '$12.99', 'lifetime': '$249', 'symbol': '$',  'label': 'USD — US dollar'},
    'EUR': {'monthly': '€11.95', 'lifetime': '€229', 'symbol': '€',  'label': 'EUR — Euro'},
    'AUD': {'monthly': 'A$19.95','lifetime': 'A$379','symbol': 'A$', 'label': 'AUD — Australian dollar'},
    'CAD': {'monthly': 'C$17.95','lifetime': 'C$339','symbol': 'C$', 'label': 'CAD — Canadian dollar'},
}

# Currencies the licence server charges natively: every plan Price carries
# Stripe currency_options for these (set 2026-08-28), so the picker shows
# real, chargeable prices — no estimates.
PURCHASABLE_CURRENCIES = ['GBP', 'USD', 'EUR', 'AUD', 'CAD']

# Indicative FX for display-only estimates (billing stays in GBP until real
# per-currency Stripe prices exist). Matches APPROX_FX on the licence server.
APPROX_FX = {
    'USD': {'rate': 1.29, 'symbol': '$',  'label': '≈ $ USD'},
    'EUR': {'rate': 1.17, 'symbol': '€',  'label': '≈ € EUR'},
    'AUD': {'rate': 1.93, 'symbol': 'A$', 'label': '≈ A$ AUD'},
    'CAD': {'rate': 1.75, 'symbol': 'C$', 'label': '≈ C$ CAD'},
}


def approx_from_gbp(gbp_price: str, fx: dict) -> str:
    import re as _re2
    m = _re2.search(r'[0-9][0-9.]*', str(gbp_price or ''))
    if not m:
        return ''
    v = float(m.group(0)) * fx['rate']
    return '≈ ' + fx['symbol'] + (f'{v:.2f}' if v < 100 else str(round(v)))


# Annual prices are not in this file: the only source is the licence server's
# buy-page display tables (PLUGIN_CATALOGUE[...].display, and CURRENCY_PRICES
# for an entry without one), read at build time. If that file is missing the
# pages simply offer monthly and lifetime, never an invented annual figure.
LICENCE_SERVER_TS = Path(_os.environ.get(
    'HULO_LICENCE_SERVER_TS', '/root/ee.software/src/plugins/ees/api/licence-server.controller.ts'))


def _display_rows(block: str) -> dict:
    rows = {}
    for m in _re.finditer(r"\b([A-Z]{3}):\s*\{\s*monthly:\s*'([^']*)',\s*annual:\s*'([^']*)',"
                          r"\s*lifetime:\s*'([^']*)',\s*symbol:\s*'([^']*)'", block):
        rows[m.group(1)] = {'monthly': m.group(2), 'annual': m.group(3),
                            'lifetime': m.group(4), 'symbol': m.group(5)}
    return rows


def _licence_display_tables() -> dict:
    try:
        src = LICENCE_SERVER_TS.read_text(encoding='utf-8')
    except OSError:
        print(f'  note: {LICENCE_SERVER_TS} not found, so no annual prices are shown')
        return {}
    tables = {}
    cat = _re.search(r'const PLUGIN_CATALOGUE\b.*?=\s*\{(.*?)\n\};', src, _re.S)
    default = _re.search(r'const CURRENCY_PRICES\b[^=]*=\s*\{(.*?)\n\};', src, _re.S)
    if default:
        tables['_default'] = _display_rows(default.group(1))
    if cat:
        for m in _re.finditer(r"\n {4}'(vendure-plugin-[a-z0-9-]+)':\s*\{(.*?)(?=\n {4}'[a-z0-9-]+':\s*\{|\Z)",
                              cat.group(1), _re.S):
            disp = _re.search(r'\bdisplay:\s*\{(.*?)\n\s*\},', m.group(2), _re.S)
            tables[m.group(1)] = _display_rows(disp.group(1)) if disp else None
    return tables


_LICENCE_TABLES = None


def licence_table(slug: str) -> dict:
    """The buy page's per-currency price table for one plugin ({} if unknown)."""
    global _LICENCE_TABLES
    if _LICENCE_TABLES is None:
        _LICENCE_TABLES = _licence_display_tables()
    key = 'vendure-plugin-' + slug
    if key not in _LICENCE_TABLES:
        return {}
    return _LICENCE_TABLES[key] or _LICENCE_TABLES.get('_default') or {}


def annual_prices(slug: str, pricing: dict) -> dict:
    """{currency: annual price} from the licence server, for the currencies
    whose monthly and lifetime amounts agree with this site's pricing (a
    mismatch means one side is stale: it is reported and annual is left out)."""
    out = {}
    for cc, row in licence_table(slug).items():
        mine = pricing.get(cc)
        if not mine or not row.get('annual'):
            continue
        if (mine['monthly'], mine['lifetime']) != (row['monthly'], row['lifetime']):
            print(f"  WARNING {slug} {cc}: licence server shows {row['monthly']}/{row['lifetime']}, "
                  f"build.py {mine['monthly']}/{mine['lifetime']}; annual price not shown")
            continue
        out[cc] = row['annual']
    return out


def display_price_table(gbp_monthly: str, gbp_lifetime: str, real: dict | None = None,
                        annual: dict | None = None) -> dict:
    """Real prices for purchasable currencies (from `real`, else CURRENCIES
    when amounts match the default anchors); FX estimates only for anything
    left over. `annual` ({currency: price}, from the licence server) adds the
    annual plan where it is known."""
    annual = annual or {}
    table = {'GBP': {'monthly': gbp_monthly, 'annual': annual.get('GBP', ''), 'lifetime': gbp_lifetime,
                     'symbol': '£', 'approx': False}}
    source = real or (CURRENCIES if gbp_monthly == CURRENCIES['GBP']['monthly'] else None)
    for cc in [c for c in APPROX_FX if c != 'GBP']:
        if cc in PURCHASABLE_CURRENCIES and source and cc in source:
            table[cc] = {'monthly': source[cc]['monthly'], 'annual': annual.get(cc, ''),
                         'lifetime': source[cc]['lifetime'], 'symbol': source[cc]['symbol'], 'approx': False}
        else:
            fx = APPROX_FX[cc]
            table[cc] = {'monthly': approx_from_gbp(gbp_monthly, fx),
                         'annual': approx_from_gbp(annual['GBP'], fx) if annual.get('GBP') else '',
                         'lifetime': approx_from_gbp(gbp_lifetime, fx),
                         'symbol': fx['symbol'], 'approx': True}
    return table

def ccy_picker_html(select_id: str, mobile: bool = False) -> str:
    shown = PURCHASABLE_CURRENCIES + [c for c in APPROX_FX if c not in PURCHASABLE_CURRENCIES]
    if len(shown) < 2:
        return ''
    def opt_label(c):
        if c in PURCHASABLE_CURRENCIES:
            return f'{CURRENCIES[c]["symbol"]} {c}'
        return APPROX_FX[c]['label']
    opts = '\n'.join(f'<option value="{c}">{opt_label(c)}</option>' for c in shown)
    label = ('<label for="%s" class="sr-only">Currency</label>' % select_id) if mobile \
        else ('<label for="%s" class="ccy-label">Currency:</label>' % select_id)
    cls = 'ccy-select ccy-select-mobile' if mobile else 'ccy-select'
    return f'<div class="ccy-picker-wrap">{label}<select id="{select_id}" name="currency" class="{cls}">{opts}</select></div>'


# Capabilities every plugin in the suite shares — appended to each product
# page's feature list and endpoint table at render time so they stay in
# one place.
COMMON_FEATURES = [
    ('MySQL 8, MariaDB & PostgreSQL', 'The plugin follows whatever database your Vendure `dbConnectionOptions` use — no configuration. The current release passes its full end-to-end suite on MySQL 8.4, MariaDB 12 and PostgreSQL 17, both as a fresh install and as an upgrade from earlier releases.'),
    ('Buy & activate from the admin', 'The 14-day evaluation starts by itself, with no card. Subscribe or buy lifetime from the plugin\'s admin page — checkout opens in a new tab and the key installs itself within a minute, renewals included. The same card shows your plan, first-charge date and a Manage billing link to the Stripe portal (update card, cancel, switch plan). Already have a key? Paste it into the same banner. No `.env` edit, no redeploy; environment keys still take precedence for infrastructure-as-code setups.'),
    ('Weekly report, set-up checklist & dashboard widget', 'With a licence (or during the first 14 days), every Monday the plugin emails whoever runs the store a short report of what it did that week — real numbers from your own database, week-over-week, with the next set-up step to take — and the plugin page opens with a set-up checklist that hides itself once everything is done. Change the recipient, send a test or switch the report off from the plugin\'s Settings tab (needs the host\'s `SMTP_*` settings). If the licence lapses, the report stops and the checklist is hidden; their settings are kept. The dashboard widget (Dashboard → Add widget) is free and shows the plugin\'s recent numbers.'),
    ('One-click in-app updates and security notices', 'With a licence key or during the 14-day evaluation: when a new version ships, an update banner shows current → latest with a What\'s-new link to the changelog. "Update now" installs the registry-verified release via your project\'s own package manager (yarn/npm/pnpm auto-detected) and gracefully restarts under pm2/systemd, and a security banner names any HULO security advisory that affects your version. Disable the updater with `HULO_SELF_UPDATE=off`. The packages stay on the public npm registry, so you can always install any version yourself.'),
]

# Pricing-card wording for the subscriptions (Terms 6.1-6.3, and the same
# facts as build_wordpress.py's sub_text): the evaluation needs no card; the
# website checkout the buttons open starts a card trial.
TRIAL_TEXT = ('Install the plugin and its first 14 days are free with no card. Subscribe from the plugin\'s admin page '
              'when you\'re ready: the first charge is taken when the 14 days end (or 49 hours after checkout, if that is later). '
              'Subscribing on this website starts a 14-day trial instead, with a card at checkout and nothing charged until day 15. '
              'Cancel any time.')

# API prefix per plugin, for the shared licence/update endpoint rows.
ROUTE_PREFIX = {
    'email-tracking': '/email-track',
    'geo-block': '/geo-block',
    'visitor-analytics': '/ees',
    'fraud-prevention': '/fraud-prevention',
    'review-requests': '/review-requests',
    'payments': '/hulo-payments',
}

# What the free tier includes vs what needs a key: the parity wave of
# 2026-11-13 (each package README's tier section and PREMIUM_FEATURES).
TIERS = {
    'payments': ([
        'Stripe: sessions, wallets, 3-D Secure, automatic or manual capture, refunds, disputes, signed webhooks',
        'Bank transfer and pay-later / invoice methods',
        'The hosted checkout page, provider order per channel and the hulo-payment-rules eligibility checker',
        'Pay links: the hosted page or Stripe, deposits and balances included',
        'Refunds made in a provider dashboard reconciled into Vendure (opt-in)',
        'Per-IP rate limits on the hosted page and webhooks',
        'The payments ledger, disputes, dashboard and webhook log',
    ], [
        'Adyen, PayPal, Mollie, Square, Braintree, GoCardless, Checkout.com and Coinbase Commerce, and their pay links',
        'Subscriptions and the renewal scheduler',
        'Saved cards',
        'Surcharges',
        'Fallback to the next provider after a decline',
        'The weekly report and set-up checklist',
    ]),
    'business-credit': ([
        'Accounts and credit limits with the audit trail',
        'Pay on Account (purchase-order numbers included) and the eligibility checker',
        'Invoices, including invoices you raise by hand with lines; credit notes, settlements and statements',
        'Credit applications from the storefront',
        'Paying one invoice online by card',
        'One-click reminder on an invoice',
        'Company members added by an admin',
        'Rate limits on applications, invitations and invitation links',
    ], [
        'Automatic reminders, late fees and auto-suspend',
        'Statement e-mails and the review-due e-mail',
        'Payment plans',
        'Card pay links for several invoices at once, and card top-ups',
        'CSV exports',
        'Invitations, auto-approval and account holders inviting colleagues',
        'Reward points, including points earned on invoices and spent against them',
        'The weekly report and set-up checklist',
    ]),
    'checkout-guard': ([
        'The Stripe hold list with capture and release',
        'The decline log',
        'Rate limits on the checkout mutations',
        'Card-testing gate per IP and per order, plus the automatic order gate (opt-in)',
        'Session-bound order access and the trusted client IP',
        'Bank transfers, including Stripe UK and EU virtual accounts that settle themselves (opt-in)',
        'Checkout funnel',
        'Opt-in guards: login guard, a shared limiter store (the database, or Vendure\'s cache such as Redis), the orderByCode lookup limit and the client IP on the order',
        'The blocked list with unblock, and settings you edit in the admin',
    ], [
        'Auto-capture and the safety capture of holds',
        'Holds from HULO Payments',
        'Bank-transfer expiry, reminders and customer e-mails',
        'Reconciliation: orphaned charges and amount drift',
        'The amount-drift guard at settlement',
        'Ops alerts',
        'The weekly report and set-up checklist',
    ]),
    'email-tracking': ([
        'A log of every e-mail with its SMTP reply and retries',
        'Open and click recording; bots and Apple Mail Privacy Protection are kept out of the counts',
        'The suppression list, enforced at send for every e-mail (password resets are still sent), with an admin page',
        'Hard bounces and complaints from the bounce webhook (a hard or soft bounceType is required) and from verified provider webhooks',
        'Each order\'s e-mails on its order page, and an Emails tab on every customer',
        'Tracking on/off switches and trusted proxies',
        'Privacy export and erase by address',
        'The dashboard widget, with failed or bounced e-mails',
    ], [
        'Open and click rates per e-mail template',
        'CSV export of the e-mail log',
        'The order activity timeline and the PDF evidence report',
        'Delivery, deferral, unsubscribe and engagement events from your e-mail provider',
        'The weekly report and set-up checklist',
    ]),
    'fraud-prevention': ([
        'A risk score and its signals on every order, unpaid ones included, a failed CVC check and card country different from billing among them',
        'Allow and block lists, custom signal weights, the simulator and customer lookup',
        'Hold mode: block-level orders refused before the charge',
        'Order limits in each order\'s own currency',
        'The activity log with the retention you set, and a risk column on the orders list',
        'A notice when a misconfigured proxy hides your customers\' IP addresses',
        'Extension events for your own code',
        'IP intelligence, opt-in, with your own ip-api.com Pro key',
    ], [
        'Enforce mode with the review queue; approving captures the payment',
        'The HTTP fulfilment gate',
        'Threat feeds (FireHOL, Spamhaus, Tor, disposable e-mail) and your own feed URLs',
        'E-mail and chat alerts, monitor-mode alerts included',
        'The weekly report and set-up checklist',
    ]),
    'review-requests': ([
        'Configure per channel, preview the e-mail and test-send it to yourself',
        'Send the invitation for one order from its order page',
        'Exclusions and the unsubscribed (opt-out) list',
        'Click tracking and a note on the order',
        'The dashboard widget',
        'No invitations until the review page is set, and review-page identifiers checked on save',
    ], [
        'Automatic sending after every order, and Send due now',
        'Invitations from a pasted or CSV list, now or scheduled',
        '"Not invited yet" with Invite selected, and the Orders-list bulk action',
        'Resend',
        'The star-rating box in the e-mail',
        'The weekly report and set-up checklist',
    ]),
    'quotations': ([
        'Quote builder with live catalogue prices and any currency',
        'Send, test send, mark as sent, the chaser and the expiry reminder',
        'Staff preview of the customer page, validity counted from sending, and a PDF of every quote',
        'Acceptance tied to the version the customer saw, and auto-expiry',
        'Optional customer PO and VAT numbers: in the editor, on the accept form and in storefront requests, shown on the quote page, PDF and e-mails',
        'A HULO Payments pay link on acceptance',
        'Quote requests from your storefront, and "My quotes" for signed-in customers',
        'A 12-month report, KPIs per currency and EventBus events',
    ], [
        'Converting an accepted quote to a draft order from the admin',
        'Templates and follow-up sequences',
        'A last-chance price shortly before a quote expires',
        'Discount approval',
        'Webhooks, Slack and Microsoft Teams included',
        'Sales reports with CSV',
        'Deposits and the balance',
        'The weekly report and set-up checklist',
    ]),
    'geo-block': ([
        'Rules enforced, with 5 presets (Worldwide, UK only, EU, North America, Oceania)',
        'IPv4 and IPv6 allowlist, with Add my IP',
        'Business hours and per-channel maintenance windows, set in the admin',
        'Purchase enforcement: blocked visitors cannot buy (a hard block, opt-in)',
        'Verified crawler allowlist (reverse DNS)',
        'Country from a trusted CDN header or a local MaxMind file, with a country-source diagnostic',
        '403 and 503 status codes on the block page',
        'The Settings tab',
    ], [
        'All 37 region presets',
        'Subdivisions (US states, German Länder, UK countries and more)',
        'Soft block: a banner only, the shop stays open',
        'The audit log and stats',
        'The "what-if" simulator',
        'The weekly report and set-up checklist',
    ]),
    'visitor-analytics': ([
        'Every event recorded, with no daily cap',
        'Dashboards, sources, pages, funnel, journeys, site search, rage and dead clicks, retention',
        'Landing pages, bounce rate and conversions per source, operating systems',
        'Visitor profiles and the Settings tab',
        'Page goals you already have keep counting',
        'Cookieless mode, staff and IP exclusion, URL parameter stripping',
        'Privacy export and erase',
        'The Abandoned Carts page in the plugin',
    ], [
        'Conversion goals: create them, form and payment goals, and suggestions (completions per goal stay visible on every tier)',
        'The live visitors view and the events CSV export',
        'The abandoned-cart scanner, verified e-mail capture, server-side cart capture and recovery reminder e-mails',
        'Product recommendations',
        'The weekly report and set-up checklist',
    ]),
}
# Plugins currently shown in Vendure's own plugin directory
# (docs.vendure.io/plugins, checked 2026-11-04: seven HULO entries; Checkout
# Guard is not among them). Re-check the directory before each deploy.
VENDURE_DIRECTORY_LISTED = ['email-tracking', 'fraud-prevention', 'geo-block', 'quotations', 'review-requests', 'visitor-analytics', 'payments']
# Submitted to the directory (2026-09-23) but not yet listed; move to LISTED when Vendure publishes them.
VENDURE_DIRECTORY_SUBMITTED = ['business-credit', 'checkout-guard']
# Plugins that need a migration: email-tracking, geo-block and
# visitor-analytics register TypeORM entities (geo-block also adds two Channel
# custom fields since 0.15); payments and checkout-guard create their tables
# on boot and need one only for the custom fields they add (payments: three on
# ProductVariant; checkout-guard: cgSessionHash on Order, plus cgClientIp with
# orderClientIp), per their READMEs. The others create their tables on boot.
NEEDS_MIGRATION = ['email-tracking', 'geo-block', 'visitor-analytics', 'payments', 'checkout-guard']
# Why the migration is needed and its name, where that differs from the
# entity plugins' (their text: install step and install.sh).
MIGRATION_WHY = {
    'payments': ('Tables are created on boot; the only migration is Vendure\'s own, for the three subscription '
                 'custom fields the plugin adds to <code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">ProductVariant</code>. '
                 'Generate and run it like any other:',
                 'this plugin adds three custom fields to ProductVariant', 'AddHuloPaymentsCustomFields'),
    'checkout-guard': ('Tables are created on boot; the only migration is Vendure\'s own, for the '
                       '<code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">cgSessionHash</code> '
                       'custom field the plugin adds to <code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">Order</code> '
                       '(and <code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">cgClientIp</code> if you switch on '
                       '<code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">orderClientIp</code>). '
                       'Generate and run it like any other, or use <code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">synchronize</code>:',
                       'this plugin adds a custom field to Order', 'AddCheckoutGuardCustomFields'),
    'geo-block': ('The plugin registers its own entity and, since 0.15, two Channel custom fields '
                  '(<code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">geoBlockMaintenance</code>, '
                  '<code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">geoBlockEnforcePurchases</code>); '
                  'upgrading to 0.15 without <code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">synchronize</code> needs this migration too '
                  '(or add the <code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">GeoBlockChannelFields1763020800000</code> migration the package ships). '
                  'Generate and run it like any other:',
                  'this plugin registers an entity and Channel custom fields', 'AddGeoBlockPluginTables'),
}


def migration_text(p: dict) -> tuple[str, str, str]:
    """(install-step HTML, install.sh reason, migration name) for a plugin in NEEDS_MIGRATION."""
    return MIGRATION_WHY.get(p['slug'], (
        'The plugin registers its own entities. Generate and run the migration like any other:',
        'this plugin registers entities', f"Add{p['class']}Tables"))


# Plugins with the † in the comparison table: those whose third-party calls
# go beyond the alerts and mail you configure yourself.
NOTED_THIRD_PARTY = ['payments', 'checkout-guard', 'business-credit', 'fraud-prevention', 'review-requests', 'email-tracking']

# Third-party services each plugin calls from the store's own server (from
# its source: the hosts it calls), for the product FAQ and the comparison
# table's note. Plugins not listed call none. Owner sign-off: privacy copy.
THIRD_PARTY = {
    'payments': 'Payments are sent from your server to the providers you connect (Stripe, Adyen, PayPal and the others), as with any payment plugin.',
    'checkout-guard': 'Holds, Stripe bank transfers and the nightly reconciliation call Stripe with your own key, and alerts go only to the channels you set up.',
    'business-credit': 'Card pay links and top-ups are created in your own Stripe account.',
    'fraud-prevention': ('To score orders it reads the card checks from your Stripe account; if you switch on IP intelligence it looks up '
                         'IP addresses at pro.ip-api.com with your own key, and with a licence it downloads public blocklist feeds (FireHOL, '
                         'Spamhaus, Tor, disposable-email domains). The lookups and feeds are cached, and can be switched off.'),
    'review-requests': 'If you show your live rating, it is read from Trustpilot or Google; invitations go out through your own SMTP server.',
    'visitor-analytics': 'Abandoned-cart alerts go to Slack only if you set a Slack webhook.',
    'email-tracking': ('None unless you switch them on. Optional IP enrichment looks up the IP address of each open and click '
                       'at ipinfo.io, ip-api.com or a lookup you supply; Amazon SES webhooks fetch Amazon\'s signing certificate to '
                       'verify each message.'),
}

def package_json(pkg: str) -> dict:
    try:
        return json.loads((pkg_dir(pkg) / 'package.json').read_text())
    except Exception:
        return {}


def vendure_peer_range(pkg: str) -> str:
    """The @vendure/core range a plugin declares (peerDependencies), e.g.
    '>=3.5.0 <4.0.0'; '' when the package is not on disk."""
    return (package_json(pkg).get('peerDependencies') or {}).get('@vendure/core', '')


def range_text(peer: str) -> str:
    """'>=3.5.0 <4.0.0' → '>=3.5 <4' (the form the package READMEs use)."""
    def short(v):
        parts = v.split('.')
        while len(parts) > 1 and parts[-1] == '0':
            parts.pop()
        return '.'.join(parts)
    m = _re.fullmatch(r'\s*>=\s*([\d.]+)\s+<\s*([\d.]+)\s*', peer or '')
    return f'>={short(m.group(1))} <{short(m.group(2))}' if m else (peer or '')


def range_min(peer: str) -> str:
    m = _re.match(r'\s*>=\s*(\d+\.\d+)', peer or '')
    return m.group(1) if m else ''


def suite_min() -> str:
    """The lowest Vendure every plugin supports (the highest of their
    peerDependencies minimums), e.g. '3.5'."""
    mins = [range_min(vendure_peer_range(p['pkg'])) for p in PLUGINS]
    mins = [m for m in mins if m]
    return max(mins, key=lambda v: tuple(int(x) for x in v.split('.'))) if mins else '3.5'


def verified_vendure() -> str | None:
    """The Vendure the monorepo builds and runs every plugin's tests against
    before a release (release-plugin.sh): the installed @vendure/core."""
    try:
        return json.loads((HERE.parent / 'node_modules' / '@vendure' / 'core' / 'package.json').read_text())['version']
    except Exception:
        print('  note: monorepo @vendure/core not installed, so no "verified on" version is shown')
        return None


VERIFIED_VENDURE = verified_vendure()

_REPO_CACHE: dict = {}


def public_repo(pkg: str) -> str | None:
    """The plugin's GitHub repository (package.json "repository") when it is
    public, checked at build time; None when it is private, missing or the
    check fails, so the pages never point at a 404."""
    if pkg in _REPO_CACHE:
        return _REPO_CACHE[pkg]
    repo = package_json(pkg).get('repository')
    url = repo.get('url') if isinstance(repo, dict) else repo
    m = _re.search(r'github\.com[/:]([\w.-]+/[\w.-]+?)(?:\.git)?$', url or '')
    out = None
    if m:
        web = 'https://github.com/' + m.group(1)
        try:
            import urllib.request
            req = urllib.request.Request(web, method='HEAD', headers={'User-Agent': 'huloglobal-site-build'})
            with urllib.request.urlopen(req, timeout=8) as r:
                out = web if r.status == 200 else None
        except Exception:
            out = None
    _REPO_CACHE[pkg] = out
    return out


_DOWNLOADS_CACHE: dict = {}
def npm_downloads_last_month(pkg: str):
    """Monthly download count from the npm registry, or None."""
    if pkg in _DOWNLOADS_CACHE:
        return _DOWNLOADS_CACHE[pkg]
    try:
        import urllib.request, json as _json
        with urllib.request.urlopen(f'https://api.npmjs.org/downloads/point/last-month/{pkg}', timeout=8) as r:
            n = _json.load(r).get('downloads')
    except Exception:
        n = None
    _DOWNLOADS_CACHE[pkg] = n
    return n

_YTD_CACHE: dict = {}

def npm_downloads_this_year(pkg: str):
    """Downloads from 1 January to yesterday (npm's own count), or None."""
    if pkg in _YTD_CACHE:
        return _YTD_CACHE[pkg]
    import datetime
    today = datetime.date.today()
    rng = f"{today.year}-01-01:{(today - datetime.timedelta(days=1)).isoformat()}"
    try:
        import urllib.request, json as _json
        with urllib.request.urlopen(f'https://api.npmjs.org/downloads/point/{rng}/{pkg}', timeout=8) as r:
            n = _json.load(r).get('downloads')
    except Exception:
        n = None
    _YTD_CACHE[pkg] = n
    return n

# The shared admin rows every plugin page lists. Each row names the route
# suffixes it may live under, in order of preference: some plugins answer the
# licence status at `meta` rather than `licence/status`.
COMMON_ENDPOINT_ROWS = [
    ('GET',  ('licence/status', 'meta'), 'Admin: licence + evaluation + update status'),
    ('POST', ('licence/activate',),      'Admin: activate a licence key from the admin UI'),
    ('POST', ('update/run',),            'Admin: one-click in-app update + graceful restart'),
    ('GET',  ('digest/settings',),       'Admin: weekly report recipient, last/next send'),
    ('POST', ('digest/send-test',),      'Admin: email this week\'s report to you now'),
    ('GET',  ('setup',),                 'Admin: set-up checklist (what is still to do)'),
    ('GET',  ('widget',),                'Admin: headline figures for the dashboard widget'),
]

_ROUTE_DECOR = _re.compile(r"@(Controller|Get|Post|Put|Patch|Delete)\(\s*(?:'([^']*)'|\"([^\"]*)\")?\s*\)")


def controller_routes(slug: str) -> set[tuple[str, str]] | None:
    """(METHOD, path) for every REST route the package's controllers declare,
    read from its TypeScript source; None when the source isn't here (a CI
    checkout of this repository alone)."""
    src = PACKAGES_DIR / f'plugin-{slug}' / 'src'
    if not src.is_dir():
        return None
    out: set[tuple[str, str]] = set()
    for f in sorted(src.rglob('*.ts')):
        if f.name.endswith(('.test.ts', '.spec.ts', '.d.ts')):
            continue
        prefix = None
        for m in _ROUTE_DECOR.finditer(f.read_text(encoding='utf-8')):
            kind = m.group(1)
            path = (m.group(2) if m.group(2) is not None else m.group(3)) or ''
            if kind == 'Controller':
                prefix = '/' + path.strip('/')
            elif prefix is not None:
                out.add((kind.upper(), (prefix + '/' + path.strip('/')).rstrip('/')))
    return out


def common_endpoints(slug: str):
    """The shared rows, each checked against the routes the package really
    serves: a row whose route doesn't exist is left out with a WARNING."""
    pre = ROUTE_PREFIX.get(slug, '/' + slug)
    routes = controller_routes(slug)
    rows = []
    for method, suffixes, desc in COMMON_ENDPOINT_ROWS:
        if routes is None:
            rows.append((method, f'{pre}/{suffixes[0]}', desc))
            continue
        for s in suffixes:
            if (method, f'{pre}/{s}') in routes:
                rows.append((method, f'{pre}/{s}', desc))
                break
        else:
            print(f'WARNING: {slug}: the package has no {method} {pre}/{suffixes[0]} route; row left out', file=_sys.stderr)
    return rows


PLUGINS = [
    {
        'slug': 'quotations',
        'pkg': '@huloglobal/vendure-plugin-quotations',
        # Real per-currency prices — must match the currency_options on the
        # Stripe price objects (repriced 2026-09-02 by functionality tier).
        'pricing': {
            'GBP': {'monthly': '£14.95', 'lifetime': '£299', 'symbol': '£', 'label': 'GBP — British pound'},
            'USD': {'monthly': '$19.95', 'lifetime': '$399', 'symbol': '$', 'label': 'USD — US dollar'},
            'EUR': {'monthly': '€17.95', 'lifetime': '€359', 'symbol': '€', 'label': 'EUR — Euro'},
            'AUD': {'monthly': 'A$29.95', 'lifetime': 'A$599', 'symbol': 'A$', 'label': 'AUD — Australian dollar'},
            'CAD': {'monthly': 'C$26.95', 'lifetime': 'C$539', 'symbol': 'C$', 'label': 'CAD — Canadian dollar'},
        },
        'class': 'QuotationsPlugin',
        'version': '0.9.0',
        'title': 'Quotations',
        'tagline': 'End-to-end quotation engine — build quotes from your catalogue, email a signed accept/decline link, chase automatically, convert wins to draft orders at the exact quoted total.',
        # Meta description (155 characters or fewer), from the tagline.
        'seo_description': 'Quotation engine for Vendure: build quotes from your catalogue, email a signed accept/decline link, chase automatically and convert wins to draft orders.',
        'description': (
            'Everything a B2B-ish shop needs to quote like a pro. Build quotes in the '
            'admin from your live catalogue (or free-text lines) with per-line and '
            'quote-level discounts, VAT and a validity date. One click emails the '
            'customer a branded quote page where they accept with a typed-name '
            'signature — or decline with a reason — and every step lands in a '
            'per-quote audit trail. Unopened quotes get one polite chaser, '
            'expiring quotes a heads-up, and overdue ones expire themselves. '
            'Accepted quotes convert to a Vendure draft order whose total equals '
            'the quote to the penny — a pricing surcharge reconciles quoted vs '
            'catalogue pricing, so custom deals never fight your price lists.'
        ),
        'features': [
            ('Quote requests from your storefront', 'A public endpoint lets customers ask for a quote from a basket, a product page, a calculator or a plain form. It lands in your inbox as a requested quote with catalogue lines pre-priced at list, the customer gets an acknowledgement with the reference, and you price the rest and send. Throttled, honeypot-protected, switchable per channel.'),
            ('Quote builder with live catalogue search', 'Type a product name or SKU and the line lands with the current channel price pre-filled. Free-text lines for services, delivery or anything off-catalogue. Per-line quantity, unit price override, and percentage discount with live totals.'),
            ('Discounts, VAT and validity done properly', 'Quote-level discount (percent or fixed) applied before VAT; configurable VAT rate per quote (zero-rate for exports); a validity date after which the quote expires itself. All money handled in integer pence.'),
            ('Branded customer quote page', 'A signed, unguessable link opens a clean quote page in your colours with your logo: line items, totals, notes, terms — plus print/save-as-PDF. No customer account needed.'),
            ('Accept with a signature', 'The customer types their full name to accept — recorded with a timestamp as their signature, alongside an optional comment and, if they have them, their purchase-order and VAT numbers. Declines capture a reason. You get an email either way.'),
            ('Customer PO and VAT numbers', 'Both optional on every quote. Staff add them in the editor or later from the quote (an accepted quote included), the customer can type them on the accept form, and storefront requests can send them. They show on the quote page, the PDF and the e-mails, are searchable in the quote list, and go into the sales CSV and webhooks. On conversion they fill the order\'s PO number and the billing address\'s VAT number when your Vendure config has those custom fields, and are always noted on the order. Cleaned and escaped everywhere.'),
            ('Manufacturer part numbers instead of SKUs', 'Keep your own stock codes private: point the plugin at a product-variant custom field and customers see the manufacturer\'s part number ("Part no.") on the quote page, PDF, e-mails and "My quotes". Lines without one can show no code at all, so an internal SKU never reaches a customer. Staff see both and can type a part number on any line. Free.'),
            ('Viewed / accepted / declined tracking', 'The first open flips the quote to viewed with a timestamp. Every event — created, sent, viewed, chased, accepted, declined, expired, converted — is in the per-quote activity log.'),
            ('Automatic follow-ups', 'One chaser for unopened quotes after N days, an expires-soon reminder before the validity date, and automatic expiry after it — all on the free tier. All per-channel configurable, all logged, none sent twice. With a licence, follow-up sequences add more steps.'),
            ('Last-chance price before expiry', 'With a licence, switch it on per channel: a set number of days before a sent quote expires (default 3), a percentage comes off its price (default 5%) and the customer gets one e-mail saying what it costs if they accept by the expiry date. The quote page and PDF show the new price beside the old one, and accepting converts at the reduced total exactly. Once per quote, never stacked on a revision, held back when discount approval would need it, and the price goes back if the e-mail cannot be sent.'),
            ('Convert to order at the quoted price', 'With a licence, accepted quotes become Vendure draft orders from the admin: catalogue lines are added as real order lines and a single "Quotation pricing" surcharge reconciles any difference — the draft total equals the quote total exactly.'),
            ('Get paid on acceptance', 'With HULO Payments for Vendure (or your own provider), an accepted quote can be paid online: switch on Pay link on acceptance, or create a pay link on the quote, and the quote is marked paid when the order\'s settled payments cover the quoted total. Acceptance is bound to the version the customer saw: if the quote was edited after they opened it, the acceptance is refused and the page shows the current version.'),
            ('PDF, staff preview and "My quotes"', 'A PDF of every quote, a staff preview of the customer page, and a "My quotes" list for signed-in customers.'),
            ('Revisions & duplicates', 'Sent quotes are immutable once decided; duplicate any quote as a fresh draft (linked as a revision) when the deal changes shape.'),
            ('Send as a member of staff', 'Pick which administrator each quote goes out as: their name fronts the From header, replies land in their inbox, the quote page shows "Prepared by", and acceptance/decline/opened notifications reach them directly.'),
            ('Customer picker + preview + test-send', 'Search existing Vendure customers to autofill the quote; preview the rendered email or test-send the real thing to yourself before the customer ever sees it.'),
            ('Opened notifications + extend validity', 'Optional "email me the moment the quote is first opened" — the perfect follow-up cue — plus one-click validity extension that can revive an expired quote.'),
            ('Pipeline KPIs', 'Win rate and sends over 30 days, open pipeline value per currency, and average send-to-decision time — on the dashboard where you quote — plus a 12-month report.'),
            ('Per-channel everything', 'Numbering prefix + sequence, default terms/VAT/validity, notification address and email template per sales channel — with full brand chrome on every email and quote page: logo, accent colour, website, phone, address and a company/VAT footer note.'),
        ],
        'endpoints': [
            ('POST', '/quotations/request',           'Public: a customer asks for a quote (lands as requested)'),
            ('GET',  '/quotations/quote/:token',      'Public: the customer quote page (signed link)'),
            ('POST', '/quotations/quote/:token',      'Public: accept (typed signature) or decline'),
            ('GET',  '/quotations/quotes',            'Admin: list + filter + search'),
            ('POST', '/quotations/quotes',            'Admin: create a quote'),
            ('PUT',  '/quotations/quotes/:id',        'Admin: update a draft/open quote'),
            ('POST', '/quotations/quotes/:id/send',   'Admin: email the customer'),
            ('POST', '/quotations/quotes/:id/convert','Admin: accepted quote → draft order (licensed)'),
            ('POST', '/quotations/quotes/:id/duplicate', 'Admin: duplicate / revise'),
            ('POST', '/quotations/quotes/:id/references', 'Admin: set the customer PO and VAT numbers (any state)'),
            ('GET',  '/quotations/stats',             'Admin: win rate + pipeline KPIs'),
            ('GET',  '/quotations/variants/search',   'Admin: catalogue search for the editor'),
        ],
    },
    {
        'slug': 'email-tracking',
        'pkg': '@huloglobal/vendure-plugin-email-tracking',
        # Real per-currency prices — must match the currency_options on the
        # Stripe price objects (repriced 2026-09-02 by functionality tier).
        'pricing': {
            'GBP': {'monthly': '£6.95', 'lifetime': '£139', 'symbol': '£', 'label': 'GBP — British pound'},
            'USD': {'monthly': '$8.99', 'lifetime': '$179', 'symbol': '$', 'label': 'USD — US dollar'},
            'EUR': {'monthly': '€8.49', 'lifetime': '€169', 'symbol': '€', 'label': 'EUR — Euro'},
            'AUD': {'monthly': 'A$13.95', 'lifetime': 'A$279', 'symbol': 'A$', 'label': 'AUD — Australian dollar'},
            'CAD': {'monthly': 'C$12.95', 'lifetime': 'C$259', 'symbol': 'C$', 'label': 'CAD — Canadian dollar'},
        },
        'class': 'EmailTrackingPlugin',
        'version': '0.17.0',
        'title': 'Email Tracking',
        'tagline': 'Every transactional email your Vendure server sends, recorded as raw events: verified provider webhooks, human-vs-machine classification and a per-order activity timeline with a PDF evidence report.',
        'seo_description': 'Track every email Vendure sends: deliveries, opens, clicks and bounces, verified provider webhooks, and a per-order timeline with a PDF evidence report.',
        'description': (
            'Drop-in tracker for every email your Vendure server sends. It wraps the '
            '`@vendure/email-plugin` pipeline, and your own plugin code can send through '
            '`EmailTrackingService` for the same tracking. Every send, delivery, bounce, open '
            'and click is stored as its own event in the `email_event` table, never '
            'deduplicated, so the audit trail stays intact. Delivery events can come straight '
            'from Postmark, SendGrid, Mailgun or Amazon SES, each verified against the '
            "provider's own signature scheme. Every open and click is classified "
            '`human_likely`, `machine_likely` or `unknown` with reason codes (Gmail image proxy, '
            'Apple Mail Privacy Protection, Microsoft Safe Links, Proofpoint, bot user agents, …), '
            'so you can tell a real customer from a security scanner. On every order page, an '
            'activity timeline merges the emails with Vendure\'s own order history, and exports '
            'to CSV, JSON or a PDF evidence report.'
        ),
        'features': [
            ('Universal capture', 'Every email produced by `@vendure/email-plugin` (order confirmation, password reset, OTP, invoice and the rest) is logged automatically through `TrackingEmailSender`, with no per-handler wiring. Inject `EmailTrackingService` for sends from your own plugin code and get the same tracking.'),
            ('Signed open + click tracking', 'A 1×1 pixel and a click redirector, both signed with a per-install secret, so forged opens and clicks are not counted and the redirector cannot be pointed at another site. Per-link tokens (`EmailLinkService.issueLinkToken()`) record exactly which link was clicked, and sensitive links (password reset, invoice access) are stored only in redacted form. Token-like query parameters are redacted in every recorded URL.'),
            ('Raw event timeline', 'One `email_event` row per send, delivery, deferral, bounce, complaint, unsubscribe, open and click, with its order, customer, channel, source, time, Message-ID, hashed IP, location, client and classification. Raw events are never merged; a daily cap per email keeps one leaked link from filling the table.'),
            ('Human / machine / unknown classification', 'Every open and click is scored with the licence SDK\'s classifier. Reason chips show why an event looks machine-driven: `gmail-proxy`, `ampp` (Apple Mail Privacy Protection), `safelinks`, `proofpoint`, `bot-ua`, `headless`, `prefetch` and, with IP enrichment on, `datacentre`, `vpn`, `proxy` and `tor`. The classification is advisory: nothing is blocked.'),
            ('Provider delivery webhooks', 'Delivered, deferred, bounced, dropped, complaint and unsubscribe events from Postmark (Basic auth), SendGrid (ECDSA over the exact request body), Mailgun (HMAC with a timestamp window and replay check) and Amazon SES through SNS (full message-signature check against Amazon\'s certificate). Unknown providers get 404, unconfigured ones 401, and each provider event is stored once however often it is retried. Bounces, drops and complaints are recorded on the free tier, and hard bounces and complaints add the address to the suppression list; deliveries, deferrals, unsubscribes and engagement events need a licence.'),
            ('IP enrichment (opt-in)', 'Off by default, so the plugin makes no third-party calls. Switch it on to look up the network of each open and click (ASN, organisation, proxy, VPN, datacentre and mobile flags) at ipinfo.io, ip-api.com or a lookup you supply. Private addresses are skipped, results are cached, a per-minute budget is kept, and lookups never hold up an event.'),
            ('Order activity on every order page', 'Every order page lists the order\'s e-mails on the free tier. With a licence, a panel on the order page and a full activity page merge the order\'s email events with Vendure\'s own order history: state changes, payments, fulfilments, refunds, cancellations and notes. Filter by emails, opens, clicks, delivery, order and payment, or notes, 100 events at a time with Load more. IP-derived locations carry a cautionary note.'),
            ('CSV, JSON and PDF evidence exports', 'With a licence: a redacted CSV and JSON of the timeline, a full JSON export behind the new `ExportEmailEvidence` permission, and an "Order activity and delivery evidence report" PDF opened through a five-minute signed link. The PDF prints a SHA-256 of the timeline, so it can be matched to a later JSON export.'),
            ('Per-customer Emails tab', 'Every customer page gets an Emails tab listing what was sent to them, with links to each order and its activity.'),
            ('Suppression list, free', 'Hard bounces and complaints auto-add to the suppression table, and you can search, add and remove addresses in the admin. Every later email to those addresses is refused at send and logged as `status=suppressed` (a password reset is still sent); soft bounces never suppress.'),
            ('Per-template analytics', 'With a licence: open rate, click rate and click-to-open ratio per email type: order confirmation, OTP, invoice, password reset and your own types.'),
            ('Signed bounce webhook', 'POST bounce and complaint events to `/email-track/bounce` from your own postmaster integration, signed with an `X-Signature` HMAC-SHA256 header. A bounce must say `bounceType` `hard` or `soft` (anything else is refused with 400); only hard bounces and complaints suppress, recipient by recipient.'),
            ('Admin UI: Email Log', 'Filter by recipient, customer, order, status, type and date range, and expand any row for its open and click history. With a licence, export CSV; exports are never cached by a CDN.'),
            ('Works with any SMTP transport', 'Gmail, SES, SendGrid, Postmark, Mailgun or plain SMTP: plug `TrackingEmailSender()` into your email-plugin config.'),
        ],
        'endpoints': [
            ('GET',  '/email-track/open/:token.gif',  'Pixel: records a signed open, then serves a 1×1 GIF'),
            ('GET',  '/email-track/click/:token?u=<url>&s=<sig>', 'Click redirector: checks the signed destination, records the click, then 302s'),
            ('POST', '/email-track/webhook/:provider', 'Provider delivery events: postmark, sendgrid, mailgun or ses, verified by the provider\'s signature'),
            ('POST', '/email-track/bounce',           'Bounce / complaint webhook, signed with X-Signature (HMAC-SHA256)'),
            ('GET',  '/email-track/orders/:orderId/activity', 'Admin: the order\'s activity timeline (ReadOrder + ReadCustomer; licensed, as are the exports below)'),
            ('GET',  '/email-track/orders/:orderId/activity.csv', 'Admin: redacted CSV of the timeline'),
            ('GET',  '/email-track/orders/:orderId/activity.json', 'Admin: redacted JSON; ?full=1 needs ExportEmailEvidence'),
            ('POST', '/email-track/orders/:orderId/evidence-link', 'Admin: a five-minute signed link to the PDF evidence report'),
            ('GET',  '/email-track/orders/:orderId/evidence.pdf', 'The PDF evidence report, opened through its signed link'),
            ('GET',  '/email-track/log',              'Admin: paginated log with filters'),
            ('GET',  '/email-track/log/summary',      'Admin: status totals'),
            ('GET',  '/email-track/log/:id',          'Admin: full detail, incl. opens and clicks'),
            ('GET',  '/email-track/log/stats/by-template', 'Admin: per-template open and click rates (licensed)'),
            ('GET',  '/email-track/log/export.csv',   'Admin: CSV export (licensed)'),
            ('GET',  '/email-track/suppression',      'Admin: list suppression entries'),
            ('POST', '/email-track/suppression',      'Admin: manually add a recipient'),
            ('DELETE', '/email-track/suppression/:recipient', 'Admin: lift a suppression'),
        ],
    },
    {
        'slug': 'geo-block',
        'pkg': '@huloglobal/vendure-plugin-geo-block',
        # Real per-currency prices — must match the currency_options on the
        # Stripe price objects (repriced 2026-09-02 by functionality tier).
        'pricing': {
            'GBP': {'monthly': '£4.95', 'lifetime': '£99', 'symbol': '£', 'label': 'GBP — British pound'},
            'USD': {'monthly': '$6.49', 'lifetime': '$129', 'symbol': '$', 'label': 'USD — US dollar'},
            'EUR': {'monthly': '€5.95', 'lifetime': '€119', 'symbol': '€', 'label': 'EUR — Euro'},
            'AUD': {'monthly': 'A$9.95', 'lifetime': 'A$199', 'symbol': 'A$', 'label': 'AUD — Australian dollar'},
            'CAD': {'monthly': 'C$8.95', 'lifetime': 'C$179', 'symbol': 'C$', 'label': 'CAD — Canadian dollar'},
        },
        'class': 'GeoBlockPlugin',
        'version': '0.15.0',
        'title': 'Geo-block',
        'tagline': 'Per-channel geo-restriction that the free tier really enforces: country rules, IPv4/IPv6 allowlist, business hours, maintenance windows and opt-in purchase enforcement. A licence adds 37 region presets, subdivisions, soft-block mode, the audit log and a "what-if" simulator.',
        'description': (
            'Per-channel geo-restrictions you can actually understand. Pick from '
            '37 hand-curated region presets (EU, EEA, Schengen, GCC, ANZ, NATO, '
            'OECD, Commonwealth, English-speaking, MENA, ASEAN, Nordic, …) or '
            'add countries manually. Soft-block mode for "browse-only" markets. '
            'IPv4 and IPv6 allowlist for offices and payment processors, business '
            'hours, maintenance windows and, if you switch it on, server-side '
            'refusal of purchases from blocked visitors. With a licence every block '
            'decision is logged for the admin Stats panel.'
        ),
        'features': [
            ('37 region presets', 'With a licence (the free tier has five: Worldwide, UK only, EU, North America and Oceania). One-click setups: EU, EEA, EFTA, Schengen, Nordic, DACH, Benelux, Balkans, GCC, MENA, ASEAN, APAC, East Asia, South Asia, LATAM, North America, Caribbean, Oceania, ANZ, G7, G20, BRICS, OECD, NATO, Five Eyes, Commonwealth, English-speaking, and more.'),
            ('Per-channel rules', 'Each Vendure channel gets its own rules — perfect for multi-storefront installs (e.g. one UK-only channel, one EU channel).'),
            ('Soft-block (browse-only)', 'With a licence. Mode toggle: full block hides the storefront entirely; soft mode renders it with a banner explaining you don\'t ship to their country. A soft block is a banner only: it does not hide or refuse the checkout (use a full block with purchase enforcement for that). On the free tier a soft block acts as a full block.'),
            ('Purchase enforcement (opt-in)', 'Switch on Refuse purchases from blocked visitors and Vendure itself refuses adding to the basket and checkout for a visitor your rules fully block, even one who skips the storefront and calls the Shop API. Off by default; it fails open, so an unknown country or a lookup error never stops a sale.'),
            ('IP allowlist with CIDR', 'IPs or IPv4 and IPv6 ranges (`203.0.113.0/24`, `2001:db8::/48`) that bypass every rule. For your office, oncall, monitoring probes, payment processors. Add my IP adds the address the server sees for you.'),
            ('Audit log + stats', 'With a licence, every block decision logged with country, region, IP, UA, channel and reason. Admin Stats tab shows top blocked countries, daily series, and reason breakdown.'),
            ('"What-if" simulator', 'With a licence, test exactly what your rules will do for a hypothetical visitor — country, UK region, IP — before saving anything to production.'),
            ('Custom block page', 'Per-channel message, optional redirect URL and optional logo URL. Or fall back to sensible defaults per block reason.'),
            ('Subdivisions', 'With a licence, restrict a country to some of its subdivisions: US states, Canadian provinces, Australian states, German Länder, UK countries (ENG / WLS / SCT / NIR) and more, from the standard ISO 3166-2 codes.'),
            ('Country from your CDN or a local MaxMind file', 'Reads `cf-ipcountry` / Akamai / Fastly country headers from a trusted proxy. Without one, it can read a MaxMind-format database file already on your server; the plugin never downloads it. A visitor whose country cannot be resolved is allowed. The Settings tab shows where your own country came from.'),
            ('Business hours and maintenance windows', 'Opening hours per channel (overnight ranges and time zones handled) and per-channel maintenance windows, both set in the admin. The IP allowlist gets in; allowlisted crawlers bypass them for page views (so search engines keep the site indexed), never for purchases.'),
            ('Crawlers, verified', 'Search and social crawlers bypass the rules for page views by default. Switch on Verify Googlebot and Bingbot and a visitor claiming to be one must pass a reverse and forward DNS check.'),
            ('Status codes that search engines understand', 'The block page answers 403 for a country refusal and 503 with Retry-After for business hours and maintenance, with noindex, so crawlers and caches never store it as the page.'),
        ],
        'endpoints': [
            ('GET',  '/geo-block/site-config',     'Public: channel rules the storefront polls'),
            ('GET',  '/geo-block/check',           'Public: per-request decision + reason (logged to the audit log with a licence)'),
            ('GET',  '/geo-block/presets',         'Public: the preset catalogue (37 entries)'),
            ('GET',  '/geo-block/admin/channels',  'Admin: list channels with current rules'),
            ('POST', '/geo-block/admin/save',      'Admin: save a channel\'s rules'),
            ('GET',  '/geo-block/admin/stats',     'Admin: block totals + top countries + daily series (licensed)'),
            ('POST', '/geo-block/admin/simulate',  'Admin: dry-run a visitor against current rules (licensed)'),
            ('POST', '/geo-block/admin/gc',        'Admin: prune old audit rows'),
        ],
    },
    {
        'slug': 'visitor-analytics',
        'pkg': '@huloglobal/vendure-plugin-visitor-analytics',
        'class': 'VisitorAnalyticsPlugin',
        'version': '0.20.0',
        'title': 'Visitor Analytics',
        'tagline': 'Self-hosted visitor journey, cart abandonment, product recommendations, search analytics — one plugin, one database, no third party.',
        'description': (
            'Self-hosted analytics that reaches all the way from a visitor\'s '
            'first pageview to a recovered abandoned cart. Journey drawer with '
            'parsed UA + MaxMind geo + heuristic intent labels; cart abandonment '
            'detection with signed recovery links and Slack notifications; '
            'co-view product recommendations (also-viewed, personal, trending); '
            'site-search analytics (top queries, zero-result gaps, search-to-cart '
            'conversion); rage-click and dead-click hot-spot lists. Privacy-first '
            'defaults: DNT respected, IPs anonymised, optional consent gate. '
            'Ships a drop-in storefront JS helper at `/ees/hulo.js` — one script '
            'tag and every event type is wired.'
        ),
        'features': [
            ('Cart abandonment', 'With a licence, the scanner detects sessions with `cart_snapshot` events but no `checkout_completed` in the abandonment window (default 30 min). Auto-promotes to `converted` when a matching checkout later lands. Signed recovery-link tokens (time-bounded, non-reusable) — `/ees/abandoned-carts/:id/recovery-link` returns a URL you drop into a recovery email. Slack notification for high-value drops. The Abandoned Carts page is in the plugin on every tier.'),
            ('Product recommendations', 'With a licence, a denormalised `ProductCoView` table rebuilt every 6 hours from `product_view` events, bounded per session to 20 events so bot sessions can\'t skew the table. Three endpoints: `also-viewed` for a product-page rail, `personal` for a homepage/cart rail based on a returning visitor\'s last 10 product views, `trending` for a most-viewed-in-window rail.'),
            ('Site search analytics', 'Zero-schema-cost queries over `search` events. Top queries by volume with average results count, zero-result queries (direct catalogue-gap intel), search-to-cart conversion rate.'),
            ('Journey drawer buffs', 'Rage-click + dead-click hot-spot lists per URL. Per-session heuristic `intent` label (`purchase` / `abandon` / `frustrate` / `consider` / `browse` / `bounce`) — one glance per session in the visitor drawer.'),
            ('Drop-in storefront helper', 'Ships `/ees/hulo.js` — one script tag and every event helper (`cartSnapshot`, `productView`, `search`, `checkoutCompleted`) is on `window.hulo`. Handles batching, `sendBeacon`, auto rage-click + dead-click detection.'),
            ('Configurable conversion goals', 'With a licence, create page, form and payment goals (a page goal is a URL glob such as `/checkout/thank-you/*` and a value), and take a suggestion. A live matcher tags every pageview that hits the pattern; existing page goals keep counting, and completions per goal stay visible, on the free tier.'),
            ('Full visitor journey', 'Page views, time-on-page, exit pages, configurable funnel, UTM attribution, bot detection. Per-visitor profile drawer with parsed UA + MaxMind GeoLite2 geo. Survives login — guest and signed-in events share the same visitor id.'),
            ('Privacy-first defaults', 'DNT respected, IPs anonymised to /24 (IPv4) / /48 (IPv6), optional `requireConsent` gate. All three opt-outable per install.'),
            ('Live-now view', 'With a licence, a real-time view of the visitors active right now and the pages they are on.'),
            ('CSV export', 'With a licence, `/ees/visitors/export.csv?days=N` and `/ees/abandoned-carts/export.csv` for raw event / abandoned-cart data.'),
            ('No daily cap, privacy built in', 'The free tier records every event, with no daily cap: dashboards, sources with bounce rate and conversions, landing and exit pages, the funnel, journeys, site search, rage and dead clicks, retention and visitor profiles. Cookieless mode, staff and IP exclusion, URL parameter stripping and personal-data export and erase are free too.'),
            ('Admin dashboards', 'Angular admin pages for Abandoned Carts (KPIs, filters, recovery-link mint, CSV export) and Analytics Insights (trending, also-viewed lookup, search analytics, rage/dead-click hot spots).'),
        ],
        'endpoints': [
            ('POST', '/ees/track',                 'Public: ingest a batch of events'),
            ('GET',  '/ees/hulo.js',               'Public: drop-in storefront helper JS'),
            ('GET',  '/ees/recover-cart?t=…',      'Public: resolve a recovery-link token → cart items'),
            ('GET',  '/ees/recommendations/also-viewed?productId=…', 'Public: co-view recommendations for one product'),
            ('GET',  '/ees/recommendations/personal?visitorId=…',    'Public: personalised recs from visitor history'),
            ('GET',  '/ees/recommendations/trending?hours=…',        'Public: most-viewed products in the window'),
            ('GET',  '/ees/abandoned-carts',       'Admin: paginated list with filters'),
            ('GET',  '/ees/abandoned-carts/summary','Admin: totals + recovery rate + lost value'),
            ('GET',  '/ees/abandoned-carts/:id',   'Admin: detail incl. parsed items'),
            ('POST', '/ees/abandoned-carts/:id/recovery-link', 'Admin: mint signed recovery URL'),
            ('POST', '/ees/abandoned-carts/:id/status', 'Admin: mark recovered / dismissed'),
            ('GET',  '/ees/abandoned-carts/export.csv', 'Admin: CSV export'),
            ('GET',  '/ees/search-analytics/top',   'Admin: top search queries'),
            ('GET',  '/ees/search-analytics/no-results', 'Admin: zero-result queries'),
            ('GET',  '/ees/search-analytics/conversion', 'Admin: search→cart conversion'),
            ('GET',  '/ees/journey/rage-clicks',    'Admin: rage-click hot spots'),
            ('GET',  '/ees/journey/dead-clicks',    'Admin: dead-click hot spots'),
            ('GET',  '/ees/journey/session-summary?visitorId=…', 'Admin: per-session intent labels'),
            ('GET',  '/ees/visitors/summary',      'Admin: top-line counters + daily series'),
            ('GET',  '/ees/visitors/sources',      'Admin: top sources by visits / sessions'),
            ('GET',  '/ees/visitors/top-pages',    'Admin: most-visited URLs'),
            ('GET',  '/ees/visitors/funnel',       'Admin: configurable funnel with drop-offs'),
            ('GET',  '/ees/visitors/exit-pages',   'Admin: top exit pages'),
            ('GET',  '/ees/visitors/live',         'Admin: SSE live-now stream (licensed)'),
            ('GET',  '/ees/visitors/journey/:visitorId', 'Admin: per-visitor timeline'),
            ('GET',  '/ees/visitors/export.csv',   'Admin: CSV export (licensed)'),
            ('POST', '/ees/goals',                 'Admin: create a conversion goal (licensed)'),
            ('GET',  '/ees/goals/stats',           'Admin: per-goal completion stats'),
        ],
    },
    {
        'slug': 'fraud-prevention',
        'pkg': '@huloglobal/vendure-plugin-fraud-prevention',
        # Real per-currency prices — must match the currency_options on the
        # Stripe price objects (repriced 2026-09-02 by functionality tier).
        'pricing': {
            'GBP': {'monthly': '£12.95', 'lifetime': '£259', 'symbol': '£', 'label': 'GBP — British pound'},
            'USD': {'monthly': '$16.95', 'lifetime': '$339', 'symbol': '$', 'label': 'USD — US dollar'},
            'EUR': {'monthly': '€15.95', 'lifetime': '€319', 'symbol': '€', 'label': 'EUR — Euro'},
            'AUD': {'monthly': 'A$25.95', 'lifetime': 'A$519', 'symbol': 'A$', 'label': 'AUD — Australian dollar'},
            'CAD': {'monthly': 'C$23.95', 'lifetime': 'C$479', 'symbol': 'C$', 'label': 'CAD — Canadian dollar'},
        },
        'class': 'FraudPreventionPlugin',
        'version': '0.21.0',
        'title': 'Fraud Prevention',
        'tagline': 'Signal-based risk scoring on every order, monitor/hold/enforce modes, review queue with customisable customer comms, alerts to Slack/Discord/Teams/Telegram, daily threat feeds — chargebacks stopped before fulfilment.',
        # Meta description (155 characters or fewer), from the tagline.
        'seo_description': 'Risk scoring on every Vendure order: monitor and enforce modes, a review queue, alerts to Slack, Discord, Teams or Telegram, and daily threat feeds.',
        'description': (
            'Every placed order is risk-scored server-side the moment it lands — '
            'no storefront integration required. Weighted signals (order velocity '
            'per IP and per canonical email identity, disposable email domains, '
            'block/allow lists with CIDR range matching, high-risk countries, '
            'failed-payment patterns, card AVS postcode/address mismatch, failed '
            'CVC checks, card country different from billing, '
            'plus-addressing abuse, first-order value) '
            'roll up to a 0-100 score. Your per-channel thresholds decide what '
            'happens: log it, refuse a block-level order before the charge (free '
            'hold mode), or, with a licence, hold it for review and tell the '
            'customer it is being verified. Digital-goods aware: fulfilment '
            '(licence keys, downloads) waits for approval, so one reviewer '
            'click is the difference between a sale and a chargeback.'
        ),
        'features': [
            ('Server-side enforcement', 'Assessment runs on OrderPlacedEvent inside Vendure — fraudsters can\'t bypass it by skipping your storefront JS. No checkout integration needed.'),
            ('Weighted signal scoring', 'Velocity (IP/hour, IP/day, email/day, daily value), order value ceilings, disposable emails, list hits, high-risk countries, failed payments, identity fan-out (many emails from one IP = card testing), VPN/proxy/datacentre IPs, IP vs billing-country mismatch, MX-less email domains, billing vs shipping postcode, a failed CVC check, card country vs billing country. Limits follow each order\'s own currency. Every weight overridable per channel, on the free tier.'),
            ('Card AVS mismatch', 'The card issuer\'s own verdict on the billing postcode and street address — the strongest address signal there is. Read automatically from Stripe for orders paid through Vendure\'s StripePlugin (no extra config), from payment metadata for custom handlers, or from a one-line avsResolver hook for any other gateway. Only an explicit fail scores; fails open. AVS fails stand out as red card chips in the review queue and on the order page, and an AVS-fails filter on both the review queue and the activity log shows only those orders — so a reviewer sees the bank\'s verdict before anything else.'),
            ('Monitor → hold → enforce rollout', 'Start in monitor mode: everything is scored and logged, nothing is held. Watch the Activity tab and tune thresholds. Hold mode (free) then refuses block-level orders before any payment is taken; enforce mode (licensed) adds the review queue. If a licence lapses, enforce works as hold.'),
            ('"Off" never means blind', 'Even with protection disabled the engine still scores every order and records a shadow assessment. Risky shadow-scored orders warn in the server log and, with a licence, fan out to your ops channels and can email the admin — so you keep the full risk picture while protection is paused, and turning it back on starts from evidence, not guesswork.'),
            ('Risk score on the order page', 'Every paid order\'s detail page shows the risk score out of 100, level, contributing signals and review-case status — colour-coded, light + dark theme. Your team sees the risk where they already work.'),
            ('Manual review queue', 'With a licence, held orders wait for a human. Approve releases fulfilment and captures an authorised payment; reject cancels — and each can be done silently (no customer email) or, on reject, with a one-click silent blocklist of the email + IP so the fraudster is turned away next time and never tipped off. Alerts fan out to Slack, Discord, Microsoft Teams, Telegram and an HMAC-signed webhook; a per-channel auto-approve timer means nothing strands over a weekend. Full audit trail on every decision.'),
            ('Fulfilment hold hook', 'One-line host integration: ask heldOrderIds() before releasing licence keys or shipping, or, with a licence, call the HTTP fulfilment gate from a system outside Vendure. Approval is the gate, not an afterthought.'),
            ('Daily threat feeds + one-click presets', 'With a licence: FireHOL Level 1, Spamhaus DROP (CIDR ranges matched properly), Tor exit nodes and ~3,500 disposable-email domains synced nightly — plus seven curated add-with-one-click presets (IPsum L3+, blocklist.de, FireHOL L2/L3, Emerging Threats compromised, CINS Army, StopForumSpam toxic domains). No URL hunting.'),
            ('Email canonicalisation', 'fraud+1@gmail.com, fraud+2@gmail.com and f.r.a.u.d@gmail.com all count as ONE identity for velocity — the plus-addressing trick stops working.'),
            ('Trust works both ways', 'Returning customers earn NEGATIVE points — a real repeat buyer rarely trips a hold. Allowlisted identities (test accounts, key B2B customers, office IPs) skip every check entirely.'),
            ('Customer messages in your voice', 'Every gating outcome — held, approved, rejected — is a per-channel editable template with variables, live preview and thoughtful defaults: a held order reads as \'a quick security check\' with a stated turnaround, never an accusation, and rejections carry a refund timeline plus a human-appeal path. Each shows a default / customised badge; reset any selection or all of them in one click. You choose when — and whether — customers are told: never, block-level only, or always.'),
            ('"What-if" simulator', 'Free. Run a hypothetical order (email, IP, value, country, billing / shipping postcodes, card AVS results) against live data and see the exact signal-by-signal score breakdown — without logging or holding anything.'),
            ('Multi-tab admin dashboard', 'Overview KPIs + daily chart, Rules, Review queue with count badge, Lists, Simulate, customer Lookup dossier (orders, spend, failed payments, case history, one-click allow/block), filterable Activity log with CSV export, Settings, and a risk column on the orders list. WCAG AA in light and dark themes.'),
            ('IP intelligence, opt-in', 'VPN, proxy and hosting detection and IP country vs billing country, from ip-api.com Pro with your own key, over HTTPS. Off by default; private and reserved addresses are never sent, and answers are cached.'),
        ],
        'endpoints': [
            ('POST', '/fraud-prevention/check',            'Public: storefront pre-check (rate limited, minimal shape)'),
            ('GET',  '/fraud-prevention/config',           'Admin: per-channel config'),
            ('POST', '/fraud-prevention/config',           'Admin: save config'),
            ('GET',  '/fraud-prevention/stats',            'Admin: KPIs + daily series + top IPs'),
            ('GET',  '/fraud-prevention/cases',            'Admin: review queue'),
            ('POST', '/fraud-prevention/cases/:id/approve','Admin: release + notify customer'),
            ('POST', '/fraud-prevention/cases/:id/reject', 'Admin: cancel + notify customer'),
            ('POST', '/fraud-prevention/simulate',         'Admin: dry-run with full signal breakdown'),
            ('GET',  '/fraud-prevention/log',              'Admin: filterable audit log'),
            ('POST', '/fraud-prevention/lists/sync',       'Admin: threat-feed sync (licensed)'),
            ('GET',  '/fraud-prevention/gate/:orderId',    'Admin: HTTP fulfilment gate, releasable or not (licensed)'),
            ('GET',  '/fraud-prevention/order-assessment/:orderId', 'Admin: score + signals for the order-page panel'),
            ('GET',  '/fraud-prevention/feeds/presets',    'Admin: curated threat-feed presets'),
        ],
    },
    {
        'slug': 'business-credit',
        'pkg': '@huloglobal/vendure-plugin-business-credit',
        # Same tier as Quotations — must match the currency_options on the
        # Stripe price objects (created 2026-09-16).
        'pricing': {
            'GBP': {'monthly': '£14.95', 'lifetime': '£299', 'symbol': '£', 'label': 'GBP — British pound'},
            'USD': {'monthly': '$19.95', 'lifetime': '$399', 'symbol': '$', 'label': 'USD — US dollar'},
            'EUR': {'monthly': '€17.95', 'lifetime': '€359', 'symbol': '€', 'label': 'EUR — Euro'},
            'AUD': {'monthly': 'A$29.95', 'lifetime': 'A$599', 'symbol': 'A$', 'label': 'AUD — Australian dollar'},
            'CAD': {'monthly': 'C$26.95', 'lifetime': 'C$539', 'symbol': 'C$', 'label': 'CAD — Canadian dollar'},
        },
        'class': 'BusinessCreditPlugin',
        'version': '0.5.0',
        'title': 'Business Credit',
        'tagline': 'The credit-customer platform for Vendure B2B: applications, invitations and auto-approval, per-customer limits with an audit trail, multi-user company accounts, Pay on Account with net-terms invoices, prepaid funds, settlements by any method with Stripe pay links, payment plans, statements, dunning and a reward-points programme — in one admin dashboard and one storefront API.',
        # Meta description (155 characters or fewer), from the tagline.
        'seo_description': 'The credit-customer platform for Vendure B2B: applications, credit limits, company accounts, Pay on Account invoices, statements, dunning, reward points.',
        'description': (
            'Vendure has no concept of a credit account. Business buyers expect one: '
            'apply for terms, get a limit, order without a card, receive an invoice '
            'due in 30 days, pay by bank transfer or card when the statement arrives. '
            'Business Credit adds all of it server-side. Customers apply from the '
            'storefront; you approve with a limit and net terms. A `business-credit` '
            'payment handler and eligibility checker show Pay on Account only to '
            'customers with an active account and enough available credit, and '
            'issue a numbered invoice with a due date the moment the order is placed. '
            'Every settlement — bank transfer, card through a Stripe pay link, direct '
            'debit, cheque, cash, credit note or write-off — is allocated oldest-first '
            'across open invoices, with overpayments held as account credit. Limits '
            'can be raised permanently or temporarily with an expiry, every change '
            'logged with who and why. A daily run marks invoices overdue, sends '
            'reminders on a schedule you set, applies late fees if you want them, '
            'suspends accounts that go too far past due, and emails monthly '
            'statements with an aging summary (with a licence; the one-click '
            'reminder on an invoice is free). Customers see their limit, available '
            'credit, invoices and statements through a small REST API you can drop '
            'into any storefront. Customers can also pay money in ahead of time: '
            'prepaid funds are held on the account and settle new orders the '
            'moment they are placed. You can add colleagues to a company account '
            'with buyer or viewer roles and raise invoices by hand for work that '
            'never went through the checkout. With a licence, account holders '
            'invite colleagues themselves, you can invite a business straight to '
            'an approved account by email, applications that meet your rules are '
            'approved automatically, an overdue invoice can be put on an '
            'instalment plan, and an optional reward-points programme earns '
            'points on paid orders and invoices and lets customers spend them at '
            'checkout or against an invoice. Every account gets a review date.'
        ),
        'features': [
            ('Credit applications and approvals', 'Free: a storefront application form (company, registration and VAT numbers, requested limit and terms, trade references) lands in an admin queue. Approve with a limit and net terms, or reject with a note; the customer is emailed either way and the account is created on approval. Businesses do not have to register first: approving opens their customer account and the approval email has a link to choose a password.'),
            ('Limits with an audit trail', 'Permanent or temporary limit changes (a temporary increase expires on a date you set), each recorded with the old value, new value, reason and administrator. Available credit is derived live: effective limit minus open invoices plus any credit balance. You choose what a £0.00 limit means: prepaid funds only, or no fixed limit, where the business orders on its agreed terms (net 30 or whatever you set) with no cap and an overdue invoice still pauses it.'),
            ('Pay on Account at checkout', 'The `business-credit` payment handler settles the order and issues a numbered invoice with a due date; the eligibility checker hides the method from customers without an active account, enough available credit, or with an overdue hold. Purchase-order numbers can be required.'),
            ('Settlements by any method', 'Record bank transfers, direct debits, cheques, cash, credit notes and write-offs, or send a Stripe pay link for card payment (one invoice on the free tier; several at once with a licence); the signed webhook records the settlement. Allocation is oldest-first or explicit per invoice; overpayment becomes account credit and is applied to the next invoices automatically.'),
            ('Statements with aging', 'Per-account statements for any period: opening balance, every charge and payment, closing balance, and aging buckets (current, 1–30, 31–60, 61–90, 90+). HTML for the admin and the customer, and, with a licence, emailed monthly on the statement day.'),
            ('Reminders, late fees, auto-suspend', 'With a licence, a daily run sends reminders before, on and after the due date on a schedule you set per channel, applies a monthly late fee pro rata if configured, and suspends accounts that go more than N days overdue — reactivate with one click once they pay. On every tier, Remind on an open invoice e-mails the customer a reminder now.'),
            ('Invoices raised by hand', 'Bill an account for work or goods that never went through the checkout: typed lines, PO, terms and a note. The invoice counts against the credit limit like an order on account and is e-mailed with its lines. Free.'),
            ('Prepaid funds', 'You record a deposit or, with a licence, customers top up by card from the storefront; the money is held on the account and settles invoices and new on-account orders automatically. Prepaid-only accounts work with a zero credit limit.'),
            ('Company accounts, invitations and auto-approval', 'One account, several logins: an admin adds colleagues as buyers or viewers (free), and with a licence the account holder can invite them from the storefront. Also licensed: invite a business by email straight to an approved limit, and approve applications that meet your rules — company number, order history, spend — on the spot. Every account carries a review date.'),
            ('Payment plans', 'With a licence, split an outstanding invoice into instalments with their own due dates; reminders and overdue logic follow the plan, late fees pause, and customers can request a plan from their account.'),
            ('Reward points', 'With a licence, an optional loyalty programme per channel: points per pound with tiers and multipliers, earned on paid orders and on invoices raised by hand, redeemed at checkout as a discount or against an open invoice, with expiry and adjustments. Your storefront shows the balance and history from the customer REST API.'),
            ('Customer-facing REST API', '`/business-credit/my/*` gives your storefront the account summary, funds, invoices, statements, pay links, team members, invitations, payment-plan requests and reward points for the signed-in customer, plus the application form; the statement also comes as a ready-made HTML page (`my/statement?format=html`). Rate-limited where it matters (applications, invitations, invitation links). Works with Qwik, Next.js, Remix or plain fetch.'),
            ('Admin dashboard', 'Overview (exposure, overdue, credit held, due this week, aging), Accounts with a full detail panel, Applications queue, Invoices, Settlements, Settings with email preview and a run-now button, plus the Licence & billing card. Light and dark themes.'),
        ],
        'endpoints': [
            ('GET',  '/business-credit/dashboard',                 'Admin: exposure, overdue, aging, top accounts'),
            ('GET',  '/business-credit/accounts',                  'Admin: accounts with availability'),
            ('POST', '/business-credit/accounts/:id/limit',        'Admin: permanent or temporary limit change'),
            ('POST', '/business-credit/accounts/:id/status',       'Admin: suspend / reactivate / close'),
            ('GET',  '/business-credit/applications',              'Admin: credit application queue'),
            ('POST', '/business-credit/applications/:id/approve',  'Admin: approve with limit + terms'),
            ('GET',  '/business-credit/invoices',                  'Admin: invoices with balance + days overdue'),
            ('POST', '/business-credit/settlements',               'Admin: record a settlement (any method)'),
            ('POST', '/business-credit/invoices/:id/pay-link',     'Admin: Stripe pay link for an invoice'),
            ('POST', '/business-credit/stripe-webhook',            'Stripe: signed webhook for card settlements'),
            ('GET',  '/business-credit/accounts/:id/statement',    'Admin: statement for a period'),
            ('POST', '/business-credit/dunning/run',               'Admin: run reminders / fees / suspensions now'),
            ('GET',  '/business-credit/my/account',                'Shop: limit, available credit, terms, status'),
            ('POST', '/business-credit/my/apply',                  'Shop: apply for a credit account'),
            ('GET',  '/business-credit/my/invoices',               'Shop: my invoices'),
            ('POST', '/business-credit/my/invoices/pay-link',      'Shop: pay an invoice by card (several at once: licensed)'),
            ('POST', '/business-credit/my/top-up',                 'Shop: add prepaid funds by card (licensed)'),
            ('POST', '/business-credit/my/members',                'Shop: the account holder adds a colleague (licensed)'),
            ('POST', '/business-credit/my/invitations/accept',     'Shop: accept an invitation to an approved account'),
            ('POST', '/business-credit/invitations',               'Admin: invite a business by email (licensed)'),
            ('POST', '/business-credit/invoices/:id/plan',         'Admin: put an invoice on an instalment plan (licensed)'),
            ('POST', '/business-credit/my/loyalty/redeem',         'Shop: spend reward points on the active order (licensed)'),
            ('GET',  '/business-credit/loyalty/stats',             'Admin: points outstanding, earned and redeemed (licensed)'),
        ],
    },
    {
        'slug': 'payments',
        'pkg': '@huloglobal/vendure-plugin-payments',
        # Email-tracking tier (repriced 2026-09-21) — must match the currency_options
        # on the Stripe price objects.
        'pricing': {
            'GBP': {'monthly': '£6.95', 'lifetime': '£139', 'symbol': '£', 'label': 'GBP — British pound'},
            'USD': {'monthly': '$8.99', 'lifetime': '$179', 'symbol': '$', 'label': 'USD — US dollar'},
            'EUR': {'monthly': '€8.49', 'lifetime': '€169', 'symbol': '€', 'label': 'EUR — Euro'},
            'AUD': {'monthly': 'A$13.95', 'lifetime': 'A$279', 'symbol': 'A$', 'label': 'AUD — Australian dollar'},
            'CAD': {'monthly': 'C$12.49', 'lifetime': 'C$249', 'symbol': 'C$', 'label': 'CAD — Canadian dollar'},
        },
        'class': 'HuloPaymentsPlugin',
        'version': '0.4.0',
        'title': 'Payments',
        'tagline': 'One payments plugin for Vendure: eleven payment systems — Stripe, Adyen, PayPal, Mollie, Square, Braintree, GoCardless, Checkout.com, crypto, bank transfer and pay-later — behind a single contract, with a hosted checkout page, wallets, 3-D Secure, captures, refunds, disputes, saved cards, subscriptions, pay-by-link, routing and one ledger.',
        # Meta description (155 characters or fewer), from the tagline.
        'seo_description': 'Eleven payment systems for Vendure behind one contract, from Stripe, Adyen and PayPal to bank transfer, with a hosted checkout page and one ledger.',
        'description': (
            'Vendure ships a Stripe plugin, a Mollie plugin and a Braintree plugin, each '
            'with its own shape, its own gaps and no view across them. Payments gives '
            'you eleven payment systems behind one contract: the storefront asks which to '
            'offer and gets a session; the provider\'s client renders cards, Apple Pay, '
            'Google Pay, iDEAL, Klarna and the rest; the plugin verifies the result '
            'with the provider before Vendure records the payment. Manual capture, '
            'partial captures and refunds work the same way on every provider. '
            'Webhooks are signature-checked and idempotent, disputes land in the '
            'ledger and alert ops, signed-in customers can save a card (licensed), any product '
            'variant can become a subscription (billed natively by Stripe, PayPal or '
            'Mollie, or by the plugin\'s scheduler from an Adyen token; licensed), and any '
            'unpaid order can be settled by a payment link (free for the hosted page and '
            'Stripe). Provider order, fallback on decline, eligibility rules and surcharges '
            'are per channel. Stripe, bank transfer, pay later, the hosted checkout page, '
            'pay links, the ledger and the dashboard are free; the other eight providers '
            'need a licence. Everything '
            'lands in one ledger with a dashboard under Sales → Payments.'
        ),
        'features': [
            ('Hosted checkout page, free', 'One mutation and a redirect. The plugin serves a branded payment page that lists every enabled method, drives each provider\'s own client (Stripe Payment Element, Adyen Drop-in, PayPal buttons, Square, Braintree, hosted redirects, bank-transfer instructions) and sends the customer back to your storefront paid. No provider code in your storefront at all.'),
            ('Eleven payment systems, one contract', 'Stripe, Adyen, PayPal, Mollie, Square, Braintree, GoCardless, Checkout.com, Coinbase Commerce (crypto), bank transfer and pay-later / invoice — all as Vendure payment method handlers with the same capture, refund, webhook, ledger and admin behaviour. Connect any of them from the Payments page: paste the keys, the plugin checks them, sets up the webhook and creates the method. Stripe, bank transfer and pay later are free; the other eight need a licence.'),
            ('Wallets and local methods included', 'Apple Pay, Google Pay, Link, iDEAL, Bancontact, Klarna, SEPA, PayPal, Venmo and Pay Later — whatever each provider enables shows up in its hosted element with 3-D Secure handled by the provider.'),
            ('Verified server-side', 'The storefront never decides a payment state. The plugin re-reads the intent, session or order from the provider and checks amount, currency and order code before addPaymentToOrder.'),
            ('Capture control', 'Automatic or manual capture per method, partial captures, cancels, full and partial refunds — all from the normal Vendure order and refund screens.'),
            ('Signed, idempotent webhooks', 'Stripe signatures, Adyen HMAC, PayPal verification, Square and Checkout.com HMAC, GoCardless and Coinbase signatures, Mollie fetch-back. Each payment method has its own endpoint, `<publicBaseUrl>/hulo-payments/webhook/<handler code>` (for example `/hulo-payments/webhook/hulo-stripe`); the Providers tab shows the exact URL. Duplicate deliveries are ignored; payments, refunds and subscriptions are updated; a webhook log shows every delivery.'),
            ('Disputes', 'Chargebacks reported by Stripe, Adyen, PayPal, Mollie, Square, Checkout.com and GoCardless land in the ledger with their reason and alert ops by webhook or email (Braintree, Coinbase Commerce, bank transfer and pay later report none).'),
            ('Dashboard refunds reconciled', 'Switch it on per channel and a refund made in the provider\'s own dashboard becomes a settled Vendure refund on the order\'s payment, once, with an order-history note — never more than is left to refund. Free.'),
            ('Saved cards', 'With a licence: Stripe Customers and Adyen stored payment methods for signed-in customers, listed and removed through the shop API.'),
            ('Subscriptions', 'With a licence, set a billing interval on any product variant. The order charges the first period; Stripe, PayPal and Mollie bill natively, Adyen renewals are charged by the plugin from the stored card. Dunning, MRR, customer self-service cancel, admin pause / resume / cancel.'),
            ('Pay by link, free', 'One click creates a payment link for any unpaid order — draft orders, accepted quotes, phone orders: this shop\'s own hosted payment page, or a provider-hosted page (Stripe on the free tier, the other providers with a licence), deposits and balances included. The payment or the provider\'s webhook settles it.'),
            ('Routing, rules and surcharges', 'Provider order per channel and an eligibility checker (amount band, currencies, countries, customer groups, signed-in only) for any payment method, free; with a licence, fallback to the next provider after a decline and optional per-provider surcharges.'),
            ('Rate limits', 'Per-IP limits on the public routes: the hosted page, its actions, webhooks and CSP reports.'),
            ('One ledger, one dashboard', 'Authorisations, captures, refunds, disputes, failures, renewals and pay-links by provider and day, success rate, subscriptions and settings under Sales → Payments. Light and dark themes.'),
            ('No SDKs, PostgreSQL ready', 'Each provider is a handful of REST calls on the platform fetch; tables are created on boot on MySQL 8, MariaDB and PostgreSQL.'),
        ],
        'endpoints': [
            ('GET',  '/hulo-payments/pay/:token',        'Public: the hosted checkout page for one order'),
            ('POST', '/hulo-payments/webhook/:handlerCode', 'Provider webhooks, one URL per payment method handler, e.g. /hulo-payments/webhook/hulo-stripe'),
            ('GET',  '/hulo-payments/dashboard',         'Admin: KPIs by provider and day, subscriptions'),
            ('GET',  '/hulo-payments/transactions',      'Admin: the ledger, filterable'),
            ('GET',  '/hulo-payments/providers',         'Admin: configured methods, capabilities, webhook URLs'),
            ('GET',  '/hulo-payments/subscriptions',     'Admin: subscriptions (cancel / pause / resume actions)'),
            ('POST', '/hulo-payments/pay-link',          'Admin: payment link for an unpaid order (hosted page or Stripe free; other providers licensed)'),
            ('GET',  '/hulo-payments/settings',          'Admin: routing, surcharges, ops per channel'),
            ('GQL',  'huloHostedCheckout',               'Shop: URL of the hosted checkout page for the active order'),
            ('GQL',  'huloPaymentProviders',             'Shop: providers to offer for the active order'),
            ('GQL',  'huloCreatePaymentSession',         'Shop: client secret / session / checkout URL'),
            ('GQL',  'huloMySubscriptions',              'Shop: the customer\'s subscriptions (+ cancel)'),
        ],
    },
    {
        'slug': 'checkout-guard',
        'pkg': '@huloglobal/vendure-plugin-checkout-guard',
        # Same tier as Fraud Prevention — must match the currency_options on
        # the Stripe price objects (created 2026-09-11).
        'pricing': {
            'GBP': {'monthly': '£12.95', 'lifetime': '£259', 'symbol': '£', 'label': 'GBP — British pound'},
            'USD': {'monthly': '$16.95', 'lifetime': '$339', 'symbol': '$', 'label': 'USD — US dollar'},
            'EUR': {'monthly': '€15.95', 'lifetime': '€319', 'symbol': '€', 'label': 'EUR — Euro'},
            'AUD': {'monthly': 'A$25.95', 'lifetime': 'A$519', 'symbol': 'A$', 'label': 'AUD — Australian dollar'},
            'CAD': {'monthly': 'C$23.95', 'lifetime': 'C$479', 'symbol': 'C$', 'label': 'CAD — Canadian dollar'},
        },
        'class': 'CheckoutGuardPlugin',
        'version': '0.4.0',
        'title': 'Checkout Guard',
        'tagline': 'The safety layer around Vendure checkout and payments: Stripe manual-capture holds that actually place the order, bank transfer with auto-expiry, failed-payment and orphaned-charge visibility with nightly Stripe reconciliation, session-bound order lookup, checkout rate limits and a funnel — in one admin dashboard.',
        # Meta description (155 characters or fewer), from the tagline.
        'seo_description': 'The safety layer for Vendure checkout: Stripe manual-capture holds, bank transfer with auto-expiry, nightly Stripe reconciliation and checkout rate limits.',
        'description': (
            'Vendure\'s Stripe integration settles a payment when the intent succeeds — '
            'and nothing else. Put a manual-capture hold on a large order and the '
            'customer sees a confirmation page while the order never places and the '
            'authorisation silently expires. Enable bank transfer and there is no '
            'expiry, no reminder, no reconciliation. A card declines and no one '
            'ever knows. Checkout Guard closes those gaps server-side: an Authorized '
            'payment for every hold with capture, cancel and a safety capture before '
            'Stripe\'s seven-day window closes; a bank-transfer method that carries '
            'the account details to the storefront, expires unpaid orders and tells '
            'you when money is due; a payment-event log that records webhook '
            'failures, storefront declines, orphaned charges and amount drift, with '
            'a nightly Stripe reconciliation; an order-lookup strategy bound to the '
            'session that placed the order; a trusted client-IP contract for your '
            'server-side proxy; rate limits on the checkout mutations that get '
            'brute-forced; and funnel events so you can finally see where a checkout '
            'is lost.'
        ),
        'features': [
            ('Manual-capture holds that place the order', 'A `stripe-hold` payment handler plus a signed webhook for `payment_intent.amount_capturable_updated`: the order becomes PaymentAuthorized the moment the hold is placed. The hold list, with capture and release from the dashboard or the Vendure order page, is free. With a licence, holds below a threshold capture themselves, a safety capture runs before the authorisation expires, holds from HULO Payments for Vendure join the list and alerts fan out to your ops channels.'),
            ('Bank transfer done properly', 'Account details travel in the payment\'s public metadata so the storefront and confirmation page render them without hard-coding; an eligibility checker (min/max, guests, customer groups); a "received" button settles the order and releases fulfilment. With a licence, unpaid orders expire automatically after N days, with a reminder and customer e-mails before that.'),
            ('Stripe bank transfers (opt-in)', 'Switch it on and each bank-transfer order gets the customer\'s own Stripe virtual account: a UK sort code and account number for GBP or, where your Stripe account accepts them, an IBAN for EUR. Stripe matches the money to the order and the plugin settles the payment, so fulfilment runs without anyone matching payments by hand. Free.'),
            ('Failed payments you can see', 'Webhook declines and storefront-reported declines go to the decline log on every tier, so fraud tooling can count them and you can spot a broken checkout before customers email you. With a licence, reconciliation adds orphaned charges and settled amounts that differ from the order total.'),
            ('Nightly Stripe reconciliation', 'With a licence, every succeeded or held PaymentIntent from the last days is matched to a Vendure payment; anything unmatched is flagged and alerted, per channel, with the Stripe key each channel already has.'),
            ('Session-bound order lookup', 'Vendure lets anyone with an order code read a fresh order for two hours. Checkout Guard binds anonymous access to the session that placed it — the confirmation page still works, strangers with a code do not.'),
            ('Trusted client IP', 'A shared-secret header contract for server-side proxies (Qwik server$, Next.js route handlers) so the order IP that feeds fraud scoring cannot be spoofed by a browser.'),
            ('Checkout rate limits', 'Token-bucket limits on applyCouponCode, addPaymentToOrder, createStripePaymentIntent and transitionOrderToState, keyed by client IP, returning a clean 429 — stops coupon brute force and intent spam without touching nginx. Kept per process, or shared across servers through the database or Vendure\'s cache (opt-in).'),
            ('Card-testing gate', 'On by default: after repeated declines from one connection, its payment calls are refused for 12 hours, and an order with repeated failures can be refused a new payment (automatically with the opt-in order gate). Blocked connections are listed in the admin, with Unblock.'),
            ('Opt-in guards', 'A login guard against brute force on the Admin and Shop API logins, a limit on orderByCode lookups and the client IP stored on the order. Each is off until you switch it on. Settings can be edited in the admin over the code\'s options.'),
            ('Checkout funnel', 'Step, attempt, failure and coupon-rejection events from the storefront, summarised per step with drop-off percentages, so single-URL checkouts stop being invisible to analytics.'),
            ('Ops alerts', 'With a licence: Slack, Discord, Microsoft Teams, Telegram, a signed webhook and email — every hold, expiry, orphan and drift can ping the channel your team actually reads.'),
            ('Admin dashboard', 'Overview KPIs, Holds, Bank transfers, Payment events, Funnel and Settings tabs, plus the Licence & billing card. Light and dark themes.'),
        ],
        'endpoints': [
            ('POST', '/checkout-guard/stripe-webhook',      'Stripe: signed webhook for holds + failures'),
            ('GET',  '/checkout-guard/holds',               'Admin: Authorized Stripe holds'),
            ('POST', '/checkout-guard/holds/:id/capture',   'Admin: capture a hold (settles the payment)'),
            ('POST', '/checkout-guard/holds/:id/cancel',    'Admin: release a hold'),
            ('GET',  '/checkout-guard/bank-transfers',      'Admin: bank transfers awaiting / expired / settled'),
            ('POST', '/checkout-guard/bank-transfers/:id/received', 'Admin: mark a transfer received'),
            ('POST', '/checkout-guard/client-decline',      'Public: storefront-reported card decline (rate limited)'),
            ('POST', '/checkout-guard/funnel',              'Public: checkout funnel event (rate limited)'),
            ('GET',  '/checkout-guard/events',              'Admin: payment-event log'),
            ('GET',  '/checkout-guard/summary',             'Admin: dashboard KPIs'),
            ('GET',  '/checkout-guard/funnel/summary',      'Admin: per-step funnel with drop-off'),
        ],
    },
    {
        'slug': 'review-requests',
        'pkg': '@huloglobal/vendure-plugin-review-requests',
        'class': 'ReviewRequestPlugin',
        'version': '0.17.0',
        # Review Requests is priced below the standard plugin rate and sells in
        # Real per-currency prices — must match the currency_options on the
        # Stripe price objects.
        'pricing': {
            'GBP': {'monthly': '£2.95',  'lifetime': '£59',   'symbol': '£',  'label': 'GBP — British pound'},
            'USD': {'monthly': '$3.99',  'lifetime': '$79',   'symbol': '$',  'label': 'USD — US dollar'},
            'EUR': {'monthly': '€3.49',  'lifetime': '€69',   'symbol': '€',  'label': 'EUR — Euro'},
            'AUD': {'monthly': 'A$5.95', 'lifetime': 'A$115', 'symbol': 'A$', 'label': 'AUD — Australian dollar'},
            'CAD': {'monthly': 'C$5.49', 'lifetime': 'C$105', 'symbol': 'C$', 'label': 'CAD — Canadian dollar'},
        },
        'title': 'Review Requests',
        'tagline': 'Automated post-purchase Trustpilot review invitations, timed off order dates — free Trustpilot integration, customer exclusions, cooldown, editable emails.',
        'description': (
            'Turn happy customers into reviews on autopilot. With a licence, an hourly worker finds '
            'orders that reached Delivered / Payment settled / Shipped a set number of '
            'days ago and emails the customer a branded, Trustpilot-style invitation '
            'linking to your FREE Trustpilot review page — no paid Automatic Feedback '
            'Service. Optionally pull your live TrustScore from the free Trustpilot API '
            'to show as social proof. Exclude any customer or domain, respect a '
            'per-customer cooldown, dedupe per order, and let anyone unsubscribe in one '
            'click. Fully editable email with live preview and test-send, per channel. '
            'On the free tier you send the invitation for one order from its order page.'
        ),
        'features': [
            ('Timed off order dates', 'With a licence, send N days after an order reaches Delivered, Payment settled or Shipped — whichever milestone you choose, per channel.'),
            ('Free Trustpilot, done right', 'The review button links to trustpilot.com/evaluate/your-domain — organic Service Reviews, completely free. No paid AFS, no per-invite cost.'),
            ('Live rating as social proof', 'With a licence, show your current star rating + review count right in the email ("Rated 4.8 by 1,240 customers") — pulled live from Trustpilot, or from Google Places with your own Maps API key and Place ID. Optional; the email works without it.'),
            ('Trustpilot, Google or anywhere', 'One-click platform picker builds the review link for Trustpilot, Google reviews (Place ID), Reviews.io (`reviews.io/company-reviews/store/<id>`) — or paste any custom URL. Paste your review page and the plugin takes the domain, Place ID or store ID from it; an identifier the platform cannot use is refused with the reason. Until the review page is set nothing is sent, so there are no dead review buttons.'),
            ('Product reviews too', 'Ask for a store review, product reviews, or both. In product mode the email lists the actual items the customer bought, each with its own "Review this" button linking to your storefront\'s product-review page.'),
            ('Exclude customers', 'Never invite specific emails or whole domains — wholesale accounts, staff, VIPs. One-click unsubscribe in every email adds the customer to the unsubscribed list, shown on the Exclusions tab; they are never invited again, not even by Resend.'),
            ('No over-asking, no double-sends', 'Deduped per order with a concurrency guard on the sender, a per-customer cooldown (default 120 days), and a minimum order value — a customer can\'t be invited twice for one order, and every skip is audit-logged once with its reason.'),
            ('Your voice', 'Fully editable subject + HTML body per channel with {{firstName}}, {{orderCode}}, {{businessName}}, {{reviewUrl}} and a live rating block, plus preview and test-send.'),
            ('Multi-tab admin', 'Overview (sent / clicked / eligible now / opt-outs / failed + your live rating), Settings, Email, Customers, Exclusions and an Activity log, plus a dashboard widget. WCAG AA in light + dark.'),
            ('Send from the order page', 'Free: the Review invitation panel on every order sends the invitation now (opt-outs, exclusions, the cooldown and the hourly limit apply) and adds a staff-only note to the order. With a licence, Resend overrides a previous invitation, an exclusion or the cooldown — never an opt-out.'),
            ('Lists, bulk and "Not invited yet"', 'With a licence, invite customers from a pasted or CSV list now or on a schedule, invite a selection of recent orders that have had no invitation, or use Send review invitation on the Orders list.'),
            ('Click tracking', 'The review button goes through a signed redirect, so the Overview shows how many invitations were opened and the click-through rate — not just how many were sent.'),
            ('GDPR-friendly', 'Signed one-click unsubscribe links, the unsubscribed list, and full send-log auditing.'),
        ],
        'endpoints': [
            ('GET',  '/review-requests/optout',          'Public: signed one-click unsubscribe page'),
            ('GET',  '/review-requests/config',          'Admin: per-channel config'),
            ('POST', '/review-requests/config',          'Admin: save config'),
            ('GET',  '/review-requests/stats',           'Admin: KPIs + eligibility preview'),
            ('GET',  '/review-requests/log',             'Admin: send log'),
            ('POST', '/review-requests/run',             'Admin: send all due now (licensed)'),
            ('POST', '/review-requests/trustpilot/check','Admin: check live rating + review link'),
            ('POST', '/review-requests/template/preview','Admin: render the email with sample data'),
            ('POST', '/review-requests/test-send',       'Admin: send a test to yourself'),
            ('POST', '/review-requests/exclusions',      'Admin: exclude an email / domain'),
            ('GET',  '/review-requests/order-status/:orderId', 'Admin: invitation state for the order-page panel'),
            ('POST', '/review-requests/send-order/:orderId',   'Admin: send from the order page (Resend: licensed)'),
        ],
    },
]


# ── Structured data (JSON-LD) ────────────────────────────────────────
# One @graph per page, just before </head>: Organization on every page,
# BreadcrumbList from the breadcrumb trail the page shows, and Product on the
# plugin pages with the offers exactly as the price cards show them in GBP.
# Facts only: no ratings, no reviews, nothing the page does not say.

# Keep in sync with organizationJsonLd in /root/huloglobal-site/src/layouts/Base.astro:
# the same Organization node is on every page of huloglobal.com.
ORGANIZATION_JSONLD = {
    '@type': 'Organization',
    '@id': SITE + '/#organization',
    'name': 'Hulo Global Limited',
    'alternateName': 'Hulo Global',
    'url': SITE,
    'logo': {'@type': 'ImageObject', 'url': SITE + '/icon-512.png', 'width': 512, 'height': 512},
    'description': 'UK software development company specialising in custom software, cloud platforms, and web and mobile applications.',
    'address': {
        '@type': 'PostalAddress',
        'streetAddress': 'Unit A, 82 James Carter Road',
        'addressLocality': 'Mildenhall',
        'postalCode': 'IP28 7DE',
        'addressCountry': 'GB',
    },
    'identifier': {'@type': 'PropertyValue', 'propertyID': 'UK Companies House', 'value': '17134928'},
    'contactPoint': {
        '@type': 'ContactPoint',
        'contactType': 'customer support',
        'email': 'support@huloglobal.com',
        'areaServed': 'GB',
        'availableLanguage': 'en',
    },
    'sameAs': ['https://github.com/huloglobal',
               'https://find-and-update.company-information.service.gov.uk/company/17134928'],
}
OG_IMAGE = SITE + '/og-image.png'


def breadcrumb_jsonld(items, canonical: str) -> dict:
    """BreadcrumbList for the trail crumbs() shows: [(label, href|None)], with
    absolute item URLs; the current page (href None) is the canonical URL."""
    return {'@type': 'BreadcrumbList', 'itemListElement': [
        {'@type': 'ListItem', 'position': i, 'name': label,
         'item': canonical if href is None else SITE + href}
        for i, (label, href) in enumerate(items, 1)]}


def price_amount(price: str, symbol: str) -> str:
    """'£14.95' with '£' → '14.95', 'A$29.95' with 'A$' → '29.95': a price as
    the card shows it, as an Offer's price. Anything else stops the build."""
    m = _re.fullmatch(_re.escape(symbol) + r'\s*([0-9]+(?:\.[0-9]{2})?)', (price or '').strip())
    if not m:
        raise SystemExit(f'not a {symbol} price: {price!r}')
    return m.group(1)


# Subscription plans in the Product offers: ISO 8601 period and UN/CEFACT unit code.
BILLING_PERIOD = {'monthly': ('P1M', 'MON'), 'annual': ('P1Y', 'ANN')}


def offer_jsonld(name: str, price: str, url: str, currency: str = 'GBP', symbol: str = '£') -> dict:
    return {'@type': 'Offer', 'name': name, 'price': price_amount(price, symbol), 'priceCurrency': currency,
            'url': url, 'availability': 'https://schema.org/InStock'}


def plan_offers(table: dict, plans: list[tuple[str, str]], buy_url: str) -> list[dict]:
    """A page's paid plans as Offers in every currency its picker shows a real
    price in, GBP first. `table` is the page's display_price_table(), the
    prices the currency picker writes into the cards; with scripts it picks
    the browser's currency (USD for an en-US browser, as Google renders
    pages), so each price a visitor or crawler can see has its Offer.
    Estimates (approx) are left out: nobody is charged them. plans:
    [(plan, Offer name)]; a plan the table has no price for is skipped. Each
    Offer links the checkout for that plan in that currency."""
    offers = []
    for cc, row in table.items():
        if row.get('approx'):
            continue
        for plan, name in plans:
            if row.get(plan):
                offer = offer_jsonld(name, row[plan], f'{buy_url}?plan={plan}&currency={cc}', cc, row['symbol'])
                if plan in BILLING_PERIOD:
                    # A subscription's price is per period; say which, so it is not read as a one-off price.
                    duration, unit = BILLING_PERIOD[plan]
                    offer['priceSpecification'] = {'@type': 'UnitPriceSpecification', 'price': offer['price'],
                                                   'priceCurrency': cc, 'billingDuration': duration, 'unitCode': unit}
                offers.append(offer)
    return offers


def product_jsonld(name: str, description: str, url: str, offers: list[dict]) -> dict:
    return {'@type': 'Product', 'name': name, 'description': description,
            'brand': {'@type': 'Brand', 'name': 'Hulo Global'}, 'image': OG_IMAGE,
            'url': url, 'offers': offers}


def plain_text(s: str) -> str:
    """Copy with the changelog markdown subset (`code`, **bold**) as plain text."""
    return _re.sub(r'\*\*([^*]+)\*\*', r'\1', (s or '').replace('`', ''))


def jsonld_script(nodes: list[dict]) -> str:
    """One <script type="application/ld+json"> holding the page's @graph. '<',
    '>' and '&' are written as JSON escapes, so no text in it can end the
    script element."""
    data = json.dumps({'@context': 'https://schema.org', '@graph': nodes}, ensure_ascii=False,
                      separators=(',', ':'))
    data = data.replace('<', '\\u003c').replace('>', '\\u003e').replace('&', '\\u0026')
    return f'<script type="application/ld+json">{data}</script>'


# The shared <head> and site header (a str.format template: CSS braces are
# doubled). The icon and manifest links are the same four as huloglobal.com's
# own pages (Base.astro); the files are at the site root, so the main site
# must be live with them before these pages are (deploy.sh checks). The
# robots meta is Base.astro's default too. The whole <body> is
# one Cloudflare email_off region (opened here, closed in FOOTER), so no
# address, package name or code sample on these pages is rewritten; never
# add an inner email_off marker (it would end the region early).
HEADER = '''<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="light">
<meta name="theme-color" content="#0f1419">
<title>{title}</title>
<meta name="description" content="{description}">
<link rel="canonical" href="{canonical}">
<link rel="icon" href="/favicon.ico" sizes="32x32">
<link rel="icon" type="image/svg+xml" href="/favicon.svg?v=3">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="manifest" href="/site.webmanifest">
<meta property="og:type" content="website">
<meta property="og:site_name" content="Hulo Global">
<meta property="og:title" content="{title}">
<meta property="og:description" content="{description}">
<meta property="og:url" content="{canonical}">
<meta property="og:image" content="''' + OG_IMAGE + '''">
<meta property="og:image:width" content="1200">
<meta property="og:image:height" content="630">
<meta property="og:image:alt" content="Hulo Global — dependable software, engineered with care">
<meta property="og:locale" content="en_GB">
<meta name="twitter:card" content="summary_large_image">
<meta name="twitter:title" content="{title}">
<meta name="twitter:description" content="{description}">
<meta name="twitter:image" content="''' + OG_IMAGE + '''">
<meta name="twitter:image:alt" content="Hulo Global — dependable software, engineered with care">
<meta name="robots" content="index, follow, max-snippet:-1, max-image-preview:large">
<script>(function (r) {{
  /* hu-scripts: scripts run (the currency picker works). hu-js: hulo-ui.js
     is expected; removed again if it fails to load (onerror below) or has
     not finished (html.hu-ui) a few seconds after load, so the page falls
     back to its scripts-off layout instead of keeping room for controls
     that never arrive. */
  r.classList.add('hu-js', 'hu-scripts');
  addEventListener('load', function () {{ setTimeout(function () {{ if (!r.classList.contains('hu-ui')) r.classList.remove('hu-js'); }}, 4000); }});
}})(document.documentElement);</script>
<link rel="stylesheet" href="''' + ASTRO_CSS + '''">
<style>
/* Global focus indicator — accessibility */
.vp-section a:focus-visible, .vp-card a:focus-visible, .vp-hero a:focus-visible, .vp-faq summary:focus-visible, button:focus-visible {{
  outline: 2px solid var(--color-accent-500, #f59e0b);
  outline-offset: 3px;
  border-radius: 4px;
}}
/* Respect reduced motion preference. No transitions at all (not just very
   short ones): a layout change the script makes at start-up must not finish
   a frame after a #link has already scrolled to its target. */
@media (prefers-reduced-motion: reduce) {{
  *, *::before, *::after {{ animation-duration: 0.01ms !important; transition-duration: 0.01ms !important; transition-property: none !important; }}
}}
.vp-proof-item {{ display:inline-flex; align-items:center; gap:.4rem; min-height:24px; }} .vp-proof-item::before {{ content:""; width:6px; height:6px; border-radius:999px; background:#22c55e; display:inline-block; }} a.vp-proof-item {{ text-decoration:underline; text-underline-offset:2px; }}
.vp-tier-list {{ list-style:none; padding:0; margin:0; }} .vp-tier-list li {{ position:relative; padding-left:1.4rem; margin:.45rem 0; font-size:.95rem; color:#334155; line-height:1.5; }} .vp-tier-list li::before {{ content:"✓"; position:absolute; left:0; color:#16a34a; font-weight:700; }}
.vp-hero {{ position: relative; background: linear-gradient(to bottom, var(--color-ink-50, #f8fafc) 0%, #fff 100%); border-bottom: 1px solid var(--color-ink-100, #e2e8f0); }}
/* Hero: 48/80px top (page-y), shorter bottom so the first section follows on. */
.vp-hero > .page-y {{ padding-bottom: 2.5rem; }}
@media (min-width: 768px) {{ .vp-hero > .page-y {{ padding-bottom: 3.5rem; }} }}
.vp-hero::before {{ content: ""; position: absolute; inset: 0; pointer-events: none; opacity: .35; background-image: radial-gradient(ellipse 70% 50% at 50% 0%, var(--color-accent-100, #fde68a), transparent 60%); }}
/* Corporate brand mark — sits at the top of every hero. Small,
   text-anchored to the logotype so it reads as a clickable badge. */
.vp-plugin-logo {{ display: block; width: 56px; height: 56px; border-radius: 14px; margin-bottom: 22px; box-shadow: 0 1px 3px rgba(15,23,42,.10), 0 2px 8px rgba(15,23,42,.06); }}
.vp-pill {{ display: inline-flex; align-items: center; gap: 8px; padding: 8px 16px; border-radius: 999px; border: 1px solid var(--color-ink-200, #e2e8f0); background: #fff; font-size: 12px; font-weight: 600; text-transform: uppercase; letter-spacing: .05em; color: var(--color-ink-600, #475569); }}
.vp-pill::before {{ content: ""; width: 6px; height: 6px; border-radius: 999px; background: var(--color-accent-500, #f59e0b); }}
.vp-section {{ padding: 96px 0; }}
@media (max-width: 767px) {{ .vp-section {{ padding: 64px 0; }} }}
/* Same rhythm as huloglobal.com: .page-y / .section-y come from global.css. */
.vp-section > .container-page > h2:first-child, .vp-section > .container-page > p:first-child {{ margin-top: 0; }}
.vp-grid-2 {{ display: grid; grid-template-columns: 1fr; gap: 48px; }}
.vp-grid-2 > * {{ min-width: 0; }}
.vp-feat p, .vp-feat h3 {{ overflow-wrap: anywhere; }}
@media (min-width: 1024px) {{ .vp-grid-2 {{ grid-template-columns: minmax(0, 1fr) 380px; gap: 64px; align-items: start; }} }}
/* The price card follows the reader beside the features once the script
   shows one plan at a time; without it (all three plans listed) only on a
   screen tall enough to hold the whole card. It sticks under the bars that
   are sticky right now (--hu-hdr / --hu-nav, hulo-ui.css), and the script
   lets it scroll with the page (.hu-aside-static) whenever the card and its
   footnote would not fit in the window from there. */
.vp-pricing-aside {{ position: static; top: calc(var(--hu-hdr, 77px) + var(--hu-nav, 0px) + 16px); }}
@media (min-width: 1024px) {{ .vp-pricing-aside:has(.hu-period-on) {{ position: sticky; }} }}
@media (min-width: 1024px) and (min-height: 940px) {{ .vp-pricing-aside {{ position: sticky; }} }}
@media (max-width: 1023px) {{ .vp-pricing-aside {{ position: static; top: auto; margin-top: 8px; }} }}
.vp-pricing-aside.hu-aside-static {{ position: static !important; }}
.vp-price-card {{ border: 1px solid var(--color-ink-100, #e2e8f0); border-radius: 18px; padding: 28px; background: #fff; box-shadow: 0 1px 3px rgba(15,23,42,.05), 0 8px 24px rgba(15,23,42,.04); }}
.vp-price-card + .vp-price-card {{ margin-top: 18px; }}
.vp-price-card.featured {{ border: 2px solid var(--color-accent-500, #f59e0b); padding: 27px; }}
@media (max-width: 767px) {{
    .vp-price-card {{ padding: 22px; }}
    .vp-price-card.featured {{ padding: 21px; }}
    .vp-price-num {{ font-size: 36px !important; }}
}}
.vp-price-num {{ font-size: 40px; font-weight: 800; color: var(--color-ink-900, #0f172a); line-height: 1; letter-spacing: -0.025em; }}
.vp-price-num small {{ font-size: 15px; font-weight: 500; color: var(--color-ink-500, #64748b); margin-left: 6px; }}
.vp-trial-num {{ color: var(--color-accent-600, #d97706); }}
.vp-email-input {{
    width: 100%; box-sizing: border-box;
    padding: 12px 14px; min-height: 44px;
    border: 1px solid var(--color-ink-200, #e2e8f0);
    border-radius: 8px;
    font-size: 16px;
    background: #fff;
    color: var(--color-ink-900);
}}
.vp-email-input:focus-visible {{ outline: 2px solid var(--color-accent-500, #f59e0b); outline-offset: 2px; border-color: transparent; }}
.vp-tiny-note {{ font-size: 12px; color: var(--color-ink-500); margin-top: 10px; text-align: center; }}
.vp-feat {{ display: grid; grid-template-columns: 28px 1fr; gap: 16px; padding: 18px 0; border-top: 1px solid var(--color-ink-100, #e2e8f0); }}
.vp-feat:first-of-type {{ border-top: 0; padding-top: 4px; }}
.vp-feat-tick {{ width: 28px; height: 28px; border-radius: 999px; background: var(--color-accent-50, #fffbeb); display: grid; place-items: center; color: var(--color-accent-600, #d97706); }}
.vp-feat h3 {{ font-size: 16px; font-weight: 600; color: var(--color-ink-900); margin: 2px 0 0; line-height: 1.4; }}
.vp-feat p {{ font-size: 14px; color: var(--color-ink-600, #475569); margin: 8px 0 0; line-height: 1.6; }}
.vp-step {{ counter-increment: step; margin-top: 48px; }}
.vp-step:first-of-type {{ margin-top: 56px; }}
.vp-step h3::before {{ content: counter(step); display: inline-block; min-width: 32px; height: 32px; padding: 0 8px; margin-right: 14px; background: var(--color-ink-900); color: #fff; border-radius: 999px; font-size: 15px; font-weight: 700; text-align: center; line-height: 32px; vertical-align: middle; }}
.vp-step h3 {{ font-size: 22px !important; line-height: 1.4; }}
.vp-step > p {{ margin: 12px 0 14px 46px; }}
.vp-code {{ white-space: pre; background: #0f172a; color: #f1f5f9; padding: 22px 24px; border-radius: 12px; font-size: 13.5px; line-height: 1.75; font-family: ui-monospace, SFMono-Regular, Menlo, monospace; overflow-x: auto; margin-left: 46px; }}
@media (max-width: 639px) {{ .vp-step > p, .vp-code {{ margin-left: 0 !important; }} .vp-code {{ padding: 18px 16px; }} }}
.vp-code .vp-comment {{ color: #a3b1c6; }}
.vp-code .vp-key {{ color: #fbbf24; }}
.vp-code .vp-str {{ color: #86efac; }}
.vp-faq summary {{ font-weight: 600; padding: 22px 0; cursor: pointer; list-style: none; display: flex; justify-content: space-between; align-items: center; font-size: 16px; }}
.vp-faq summary::after {{ content: "+"; font-size: 26px; color: var(--color-ink-400, #94a3b8); transition: transform .15s; }}
.vp-faq details[open] summary::after {{ content: "−"; }}
.vp-faq details {{ border-bottom: 1px solid var(--color-ink-100); }}
.vp-faq details:first-of-type {{ border-top: 1px solid var(--color-ink-100); }}
.vp-faq details p {{ padding: 4px 0 22px; color: var(--color-ink-600); line-height: 1.7; font-size: 15px; }}
.vp-endpoint {{ display: grid; grid-template-columns: 90px 1.2fr 2fr; gap: 16px; padding: 14px 16px; border-top: 1px solid var(--color-ink-100); font-size: 14px; align-items: center; }}
.vp-endpoint:first-of-type {{ border-top: 0; }}
.vp-endpoint .vp-method {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-weight: 700; padding: 4px 10px; border-radius: 5px; text-align: center; font-size: 11px; }}
.vp-method.GET {{ background: #dbeafe; color: #1e3a8a; }}
.vp-method.POST {{ background: #dcfce7; color: #14532d; }}
.vp-method.PUT {{ background: #fef3c7; color: #78350f; }}
.vp-method.DELETE {{ background: #fee2e2; color: #7f1d1d; }}
.vp-endpoint code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; color: var(--color-ink-900); font-size: 13px; }}
.vp-endpoint .vp-desc {{ color: var(--color-ink-600); font-size: 13px; }}
.vp-cards-grid {{ display: grid; grid-template-columns: minmax(0, 1fr); gap: 24px; }}
@media (min-width: 768px) {{ .vp-cards-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }} }}
@media (min-width: 1024px) {{ .vp-cards-grid {{ grid-template-columns: repeat(3, minmax(0, 1fr)); }} }}
/* Hover lift and transitions: hulo-ui.css (hover-capable devices only). */
.vp-card {{ display: flex; flex-direction: column; min-width: 0; border: 1px solid var(--color-ink-100, #e2e8f0); border-radius: 18px; padding: 32px; background: #fff; box-shadow: 0 1px 3px rgba(15,23,42,.05); }}
.vp-card-top {{ display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }}
.vp-card h3 {{ font-size: 24px; font-weight: 700; color: var(--color-ink-900); line-height: 1.2; margin: 0; }}
.vp-card .vp-card-tagline {{ font-size: 15px; color: var(--color-ink-600); line-height: 1.65; margin: 14px 0 0; overflow-wrap: anywhere; }}
.vp-card ul {{ list-style: none; padding: 0; margin: 24px 0 0; }}
.vp-card li {{ display: flex; align-items: flex-start; gap: 10px; padding: 8px 0; font-size: 14px; color: var(--color-ink-700); line-height: 1.5; }}
.vp-card .vp-card-actions {{ margin-top: auto; padding-top: 24px; border-top: 1px solid var(--color-ink-100); display: flex; flex-wrap: wrap; align-items: center; gap: 12px; }}
.vp-card ul {{ margin-bottom: 28px !important; }}
@media (max-width: 639px) {{ .vp-card {{ padding: 24px; }} .vp-price-card {{ padding: 20px; }} }}

/* Currency picker — proper tap target + visible focus */
.sr-only {{ position: absolute; width: 1px; height: 1px; padding: 0; margin: -1px; overflow: hidden; clip: rect(0,0,0,0); white-space: nowrap; border: 0; }}
.ccy-picker-wrap {{ display: inline-flex; align-items: center; gap: 8px; }}
/* The picker only works with scripts; without them prices show in GBP. */
html:not(.hu-scripts) .ccy-picker-wrap {{ display: none; }}
.ccy-label {{ font-size: 13px; font-weight: 500; color: var(--color-ink-600, #475569); }}
.ccy-select {{
    appearance: none; -webkit-appearance: none;
    padding: 10px 32px 10px 14px;
    min-height: 44px;
    border: 1px solid var(--color-ink-200, #e2e8f0);
    border-radius: 8px;
    background: #fff;
    background-image: url("data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg' width='12' height='12' viewBox='0 0 24 24' fill='none' stroke='%23475569' stroke-width='2.5'><polyline points='6 9 12 15 18 9'/></svg>");
    background-repeat: no-repeat;
    background-position: right 10px center;
    background-size: 12px;
    font-size: 14px; font-weight: 500; color: var(--color-ink-700, #334155);
    cursor: pointer;
    line-height: 1.2;
}}
.ccy-select:focus-visible {{
    outline: 2px solid var(--color-accent-500, #f59e0b);
    outline-offset: 2px;
}}
.ccy-select:hover {{ border-color: var(--color-ink-300, #cbd5e1); }}
.ccy-select-mobile {{ font-size: 13px; padding: 8px 28px 8px 12px; min-height: 44px; }}

.mobile-controls {{ display: flex; align-items: center; gap: 12px; }}
@media (min-width: 768px) {{ .mobile-controls {{ display: none; }} }}
.mobile-nav {{ display: flex; flex-wrap: wrap; gap: 0 18px; padding-bottom: 6px; font-size: 14px; font-weight: 600; color: var(--color-ink-700); }}
.mobile-nav a {{ display: inline-flex; align-items: center; min-height: 40px; text-decoration: none; }}
.mobile-nav a:hover {{ color: var(--color-ink-900); text-decoration: underline; }}
@media (min-width: 768px) {{ .mobile-nav {{ display: none; }} }}
/* Footer: comfortable 24px+ tap targets */
.site-foot li a {{ display: inline-block; padding-block: 4px; }}
/* Breadcrumbs */
.vp-crumbs {{ font-size: 14px; color: var(--color-ink-600); margin-bottom: 20px; }}
.vp-crumbs a {{ display: inline-block; padding-block: 2px; text-decoration: underline; text-underline-offset: 3px; text-decoration-color: var(--color-ink-300); }}
.vp-crumbs a:hover {{ color: var(--color-ink-900); text-decoration-color: currentColor; }}
/* WordPress pages: readme FAQ uses the same FAQ look */
.vp-faq details > div {{ padding: 0 0 18px; }}
.vp-faq details > div > p:first-child {{ margin-top: 0; }}
/* Long inline code, URLs and tokens never push the page sideways */
main {{ overflow-wrap: break-word; }}
main code {{ overflow-wrap: anywhere; }}

/* Compatibility matrix */
.vp-compat-wrap {{ overflow-x: auto; }}
.vp-compat {{ border-collapse: collapse; }}
.vp-compat th, .vp-compat td {{ padding: 14px 18px; font-size: 14px; border-top: 1px solid var(--color-ink-100, #e2e8f0); }}
.vp-compat thead th {{ border-top: 0; font-weight: 600; color: var(--color-ink-500, #64748b); font-size: 12px; text-transform: uppercase; letter-spacing: .04em; white-space: nowrap; }}
.vp-compat tbody th {{ font-weight: 600; color: var(--color-ink-900, #0f172a); }}
.vp-compat tbody th a {{ color: inherit; text-decoration: none; }}
.vp-compat tbody th a:hover {{ color: var(--color-accent-600, #d97706); text-decoration: underline; }}
.vp-compat tbody tr:hover {{ background: var(--color-ink-50, #f8fafc); }}
.vp-compat td {{ color: var(--color-ink-700, #334155); }}
.vp-compat-ver {{ font-size: 13px; color: var(--color-ink-900, #0f172a); }}
.vp-compat-ok {{ display: inline-block; padding: 3px 10px; border-radius: 999px; background: #ecfdf5; color: #047857; font-size: 12px; font-weight: 600; white-space: nowrap; }}

/* Catalog comparison: table on desktop, stacked cards on mobile. The
   feature column stays put while the plugin columns scroll past it; a shade
   marks the edge that hides columns (hulo-ui.js sets .is-scrolled /
   .is-overflowing / .is-end on the scroller). */
.vp-compare-table {{ display: block; }}
.vp-compare-table th:first-child {{ position: sticky; left: 0; z-index: 1; background: #fff; }}
/* Keyboard focus on a cell link never lands under the sticky feature
   column: the browser's own scroll keeps clear of it (the script measures
   the column, --hu-stick-w, and also scrolls a link that is only partly
   under it into the clear). */
.vp-compare-table {{ scroll-padding-inline-start: calc(var(--hu-stick-w, 11rem) + 0.5rem); }}
.vp-compare-table.is-scrolled th:first-child {{ box-shadow: 10px 0 12px -12px rgba(15,23,42,.45); }}
.vp-compare-table.is-overflowing:not(.is-end) {{ box-shadow: inset -22px 0 18px -18px rgba(15,23,42,.35); }}
.vp-compare-cards {{ display: none; }}
@media (max-width: 767px) {{
    .vp-compare-table {{ display: none; }}
    .vp-compare-cards {{ display: grid; gap: 16px; }}
    .vp-compare-card {{
        background: #fff;
        border: 1px solid var(--color-ink-100, #e2e8f0);
        border-radius: 14px;
        padding: 20px;
        min-width: 0;
    }}
    .vp-cmp-row {{
        display: grid;
        grid-template-columns: minmax(7.5rem, 1fr) minmax(0, 1.25fr);
        gap: 12px;
        align-items: start;
        padding: 10px 0;
        border-top: 1px solid var(--color-ink-100, #e2e8f0);
        min-width: 0;
    }}
    .vp-cmp-key {{
        font-size: 13px;
        color: var(--color-ink-600, #475569);
        overflow-wrap: break-word;
        min-width: 0;
    }}
    .vp-cmp-val {{
        font-size: 13px;
        font-weight: 600;
        color: var(--color-ink-900);
        text-align: right;
        overflow-wrap: break-word;
        min-width: 0;
    }}
}}

/* Responsive table wrapper — momentum scroll on iOS, visible scrollbar */
.table-wrap {{ overflow-x: auto; -webkit-overflow-scrolling: touch; border-radius: 12px; }}
.table-wrap::-webkit-scrollbar {{ height: 8px; }}
.table-wrap::-webkit-scrollbar-thumb {{ background: var(--color-ink-300, #cbd5e1); border-radius: 4px; }}
</style>
<script src="''' + UI_JS + '''" defer onerror="document.documentElement.classList.remove('hu-js')"></script>
{jsonld}
</head>
<body>
<!--email_off-->
<a href="#main" class="skip-link">Skip to content</a>
<header class="sticky top-0 z-40 border-b border-ink-100 bg-white/85 backdrop-blur supports-[backdrop-filter]:bg-white/70">
<div class="container-page flex items-center justify-between py-4">
<a href="/" class="flex items-center gap-2.5 group">
<span aria-hidden="true" class="grid size-9 place-items-center rounded-lg bg-ink-900 text-white font-bold tracking-tight text-sm group-hover:bg-ink-800 transition-colors">HG</span>
<span class="font-bold text-ink-900 tracking-tight text-lg">Hulo Global<span class="sr-only"> home</span></span>
</a>
<nav aria-label="Primary" class="hidden md:flex md:items-center md:gap-4">
<ul class="flex items-center gap-1 lg:gap-3 text-sm font-medium text-ink-700">
<li><a href="/" class="hover:text-ink-900 transition-colors py-3 px-2 inline-block">Home</a></li>
<li><a href="/wordpress-plugins/" class="hover:text-ink-900 transition-colors py-3 px-2 inline-block">WordPress plugins</a></li>
<li><a href="/vendure-plugins/" class="hover:text-ink-900 transition-colors py-3 px-2 inline-block">Vendure plugins</a></li>
<li><a href="/vendure-plugins/roadmap/" class="hover:text-ink-900 transition-colors py-3 px-2 inline-block">Roadmap</a></li>
<li><a href="/#contact" class="hover:text-ink-900 transition-colors py-3 px-2 inline-block">Contact</a></li>
</ul>
''' + ccy_picker_html('ccy-picker') + '''
</nav>
<div class="mobile-controls md:hidden">
''' + ccy_picker_html('ccy-picker-mobile', mobile=True) + '''
</div>
</div>
<nav aria-label="Mobile navigation" class="container-page mobile-nav md:hidden">
<a href="/wordpress-plugins/">WordPress plugins</a>
<a href="/vendure-plugins/">Vendure plugins</a>
<a href="/vendure-plugins/roadmap/">Roadmap</a>
<a href="/#contact">Contact</a>
</nav>
<div id="ccy-live" class="sr-only" aria-live="polite" aria-atomic="true"></div>
</header>
<main id="main">
'''

CURRENCY_JS = '''
<script>
(function() {
  var PRICES = window.HULO_PRICES_OVERRIDE || ''' + __import__('json').dumps(display_price_table(CURRENCIES['GBP']['monthly'], CURRENCIES['GBP']['lifetime'])) + ''';
  var PURCHASABLE = ''' + str(PURCHASABLE_CURRENCIES).replace("'", '"') + ''';
  function pickInitial() {
    try {
      var url = new URLSearchParams(location.search).get('currency');
      if (url && PRICES[url.toUpperCase()]) return url.toUpperCase();
      var stored = localStorage.getItem('hulo-currency');
      if (stored && PRICES[stored]) return stored;
      var loc = (navigator.language || 'en-GB').toUpperCase();
      if (loc.indexOf('US') !== -1) return 'USD';
      if (loc.indexOf('AU') !== -1) return 'AUD';
      if (loc.indexOf('CA') !== -1) return 'CAD';
      if (/-(DE|FR|ES|IT|NL|IE|AT|BE|PT|FI|GR|LU)$/.test(loc)) return 'EUR';
    } catch (e) {}
    return 'GBP';
  }
  var live = document.getElementById('ccy-live');
  var initialised = false;
  function apply(ccy) {
    var p = PRICES[ccy] || PRICES.GBP;
    document.querySelectorAll('[data-monthly-price]').forEach(function(el) { el.textContent = p.monthly; });
    document.querySelectorAll('[data-lifetime-price]').forEach(function(el) { el.textContent = p.lifetime; });
    document.querySelectorAll('[data-annual-price]').forEach(function(el) { if (p.annual) el.textContent = p.annual; });
    document.querySelectorAll('[data-ccy-prices]').forEach(function(el) {
      try { var m = JSON.parse(el.getAttribute('data-ccy-prices')); el.textContent = m[ccy] || m.GBP; } catch (e) {}
    });
    var chargeCcy = p.approx ? 'GBP' : ccy;
    document.querySelectorAll('[data-currency-input]').forEach(function(el) { el.value = chargeCcy; });
    // The checkout (the licence pages) cannot read this page's saved
    // currency: every buy link carries it (?currency=), next to its ?plan=.
    document.querySelectorAll('a[href^="''' + BUY_BASE + '''/"]').forEach(function(a) {
      try { var u = new URL(a.href); u.searchParams.set('currency', chargeCcy); a.href = u.toString(); } catch (e) {}
    });
    document.querySelectorAll('[data-approx-note]').forEach(function(el) { el.style.display = p.approx ? '' : 'none'; });
    try { localStorage.setItem('hulo-currency', ccy); } catch (e) {}
    if (live && initialised) {
      live.textContent = 'Currency changed to ' + ccy + '. Monthly ' + p.monthly + (p.annual ? ', annual ' + p.annual : '') + ', lifetime ' + p.lifetime + '.';
    }
    initialised = true;
  }
  var initial = pickInitial();
  if (PURCHASABLE.indexOf(initial) === -1) initial = PURCHASABLE[0] || 'GBP';
  ['ccy-picker', 'ccy-picker-mobile'].forEach(function(id) {
    var el = document.getElementById(id);
    if (!el) return;
    el.value = initial;
    el.addEventListener('change', function() {
      apply(el.value);
      // keep both pickers in sync
      var other = document.getElementById(id === 'ccy-picker' ? 'ccy-picker-mobile' : 'ccy-picker');
      if (other) other.value = el.value;
    });
  });
  apply(initial);
})();
</script>
'''

VERSION_REFRESH_JS = '''
<script>
/*
 * Keep every [data-hulo-pkg] version chip in sync with what npm currently
 * publishes. The HTML is built with the last-known-good version baked in
 * (so JS-off users still see the right thing and search engines index a
 * concrete number). This runs on load and rewrites the chip if npm has
 * shipped a newer version since the last build.
 *
 * Strategy:
 *   1. Fetch /vendure-plugins/versions.json (regenerated on every build,
 *      served from our own CDN — no cross-origin, no rate-limit).
 *   2. If that fails (older build without the file), fall back to the
 *      public npm registry directly. CORS on the registry is permissive.
 *   3. Never throw. A stale chip is fine; a broken page is not.
 */
(function () {
  var chips = document.querySelectorAll('[data-hulo-pkg]');
  if (!chips.length) return;
  var wanted = {};
  chips.forEach(function (el) { wanted[el.getAttribute('data-hulo-pkg')] = true; });
  function apply(versions) {
    chips.forEach(function (el) {
      var pkg = el.getAttribute('data-hulo-pkg');
      var v = versions[pkg];
      if (!v) return;
      var prefix = el.getAttribute('data-hulo-version-prefix') || '';
      var next = prefix + v;
      if (el.textContent !== next) el.textContent = next;
    });
  }
  fetch('/vendure-plugins/versions.json', { cache: 'no-cache' })
    .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
    .then(apply)
    .catch(function () {
      // Fall back to the public registry — one request per package.
      Object.keys(wanted).forEach(function (pkg) {
        var url = 'https://registry.npmjs.org/' + encodeURIComponent(pkg).replace('%40', '@') + '/latest';
        fetch(url, { cache: 'no-cache' })
          .then(function (r) { return r.ok ? r.json() : null; })
          .then(function (j) {
            if (j && j.version) { var o = {}; o[pkg] = j.version; apply(o); }
          })
          .catch(function () { /* silent */ });
      });
    });
})();
</script>
'''

FOOTER = CURRENCY_JS + VERSION_REFRESH_JS + '''
</main>
<footer class="site-foot border-t border-ink-100 bg-ink-50">
<div class="container-page py-12 grid gap-8 sm:grid-cols-2 lg:grid-cols-4">
<div>
<p class="text-sm font-semibold text-ink-800">Hulo Global Limited</p>
<p class="text-xs text-ink-600 mt-1">UK Companies House 17134928</p>
<p class="text-xs text-ink-600 mt-1">Unit A, 82 James Carter Road,<br>Mildenhall, IP28 7DE, UK</p>
</div>
<div>
<h2 class="text-xs uppercase tracking-wider text-ink-600 font-semibold mb-3">WordPress plugins</h2>
<ul class="space-y-1 text-sm text-ink-700">
<li><a href="/wordpress-plugins/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">All WordPress plugins</a></li>
<li><a href="/wordpress-plugins/payments/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Payments</a></li>
<li><a href="/wordpress-plugins/checkout-guard/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Checkout Guard</a></li>
<li><a href="/wordpress-plugins/fraud-prevention/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Fraud Prevention</a></li>
<li><a href="/wordpress-plugins/geo-block/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Geo-block</a></li>
</ul>
</div>
<div>
<h2 class="text-xs uppercase tracking-wider text-ink-600 font-semibold mb-3">Vendure plugins</h2>
<ul class="space-y-1 text-sm text-ink-700">
<li><a href="/vendure-plugins/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">All Vendure plugins</a></li>
<li><a href="/vendure-plugins/email-tracking/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Email Tracking</a></li>
<li><a href="/vendure-plugins/geo-block/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Geo-block</a></li>
<li><a href="/vendure-plugins/visitor-analytics/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Visitor Analytics</a></li>
<li><a href="/vendure-plugins/fraud-prevention/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Fraud Prevention</a></li>
<li><a href="/vendure-plugins/roadmap/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Roadmap &amp; requests</a></li>
</ul>
</div>
<div>
<h2 class="text-xs uppercase tracking-wider text-ink-600 font-semibold mb-3">Customers</h2>
<ul class="space-y-1 text-sm text-ink-700">
<li><a href="''' + LICENCE_PAGES + '''/forgot" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Lost your key?</a></li>
<li><a href="''' + LICENCE_PAGES + '''/privacy" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Your data &amp; privacy</a></li>
<li><a href="/legal/" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">Plugin terms &amp; policies</a></li>
<li><a href="mailto:hello@huloglobal.com" class="underline underline-offset-4 decoration-ink-300 hover:decoration-ink-800">hello@huloglobal.com</a></li>
</ul>
</div>
</div>
</footer>
<!--/email_off-->
</body>
</html>
'''


def header(title, canonical, description, secnav: bool = False, crumbs=None, jsonld=None):
    """The shared <head> and site header. secnav=True for a page with the
    section bar (product pages): html.hu-has-secnav, which hulo-ui.css uses
    to let the bar, not the header, stick on phones, with or without
    scripts. crumbs: the same [(label, href|None)] trail the page shows with
    crumbs(), for its BreadcrumbList. jsonld: more structured-data nodes
    (a plugin page's Product). Every page gets the Organization node."""
    nodes = [ORGANIZATION_JSONLD]
    if crumbs:
        nodes.append(breadcrumb_jsonld(crumbs, canonical))
    nodes += list(jsonld or [])
    out = HEADER.format(title=html.escape(title), canonical=canonical, description=html.escape(description),
                        jsonld=jsonld_script(nodes))
    return out.replace('<html lang="en">', '<html lang="en" class="hu-has-secnav">', 1) if secnav else out


# ── Platform identity ────────────────────────────────────────────────
# Every plugin exists as a WordPress edition (/wordpress-plugins/<slug>/)
# and a Vendure edition (/vendure-plugins/<slug>/). Pages carry a band
# naming the platform, with a switch to the other edition of the same
# plugin. Styles (.pf-*) live in the main site's global.css.
PLATFORMS = {
    'wp': {'name': 'WordPress', 'base': '/wordpress-plugins'},
    'vd': {'name': 'Vendure', 'base': '/vendure-plugins'},
}
# Titles of the WordPress editions (their readme names) where they differ.
WP_TITLES = {'geo-block': 'Geo-block'}


def edition_title(platform: str, slug: str, default: str) -> str:
    return WP_TITLES.get(slug, default) if platform == 'wp' else default


def platform_band(platform: str, slug: str | None = None, title: str | None = None,
                  other_title: str | None = None, other_exists: bool = True) -> str:
    """Band under the site header: which edition this is + the switch."""
    me, other = ('wp', 'vd') if platform == 'wp' else ('vd', 'wp')
    name, oname = PLATFORMS[me]['name'], PLATFORMS[other]['name']
    what = ('for any WordPress site' if me == 'wp'
            else f'for Vendure {suite_min()}+ shops, installed with npm')
    label = f'<strong>{name} edition</strong>' if slug else f'<strong>{name} plugins</strong>'
    if slug and other_exists:
        href = f"{PLATFORMS[other]['base']}/{slug}/"
        link = f'Also available for {oname}: {html.escape(other_title or title or "")} for {oname} <span aria-hidden="true">→</span>'
    else:
        href = f"{PLATFORMS[other]['base']}/"
        link = f'Running {oname}? See the {oname} plugins <span aria-hidden="true">→</span>'
    return f'''<div class="pf-band pf-{me}">
<div class="container-page pf-band-inner">
<span class="pf-badge">For {name}</span>
<span>{label}: {what}.</span>
<a class="pf-switch" href="{href}">{link}</a>
</div>
</div>
'''


def crumbs(items) -> str:
    """Breadcrumb trail: [(label, href|None), ...]."""
    parts = []
    for i, (label, href) in enumerate(items):
        if href:
            parts.append(f'<a href="{href}">{html.escape(label)}</a>')
        else:
            parts.append(f'<span class="text-ink-900 font-medium" aria-current="page">{html.escape(label)}</span>')
    return ('<nav aria-label="Breadcrumb" class="vp-crumbs">'
            + '<span class="mx-2 text-ink-500" aria-hidden="true">/</span>'.join(parts) + '</nav>')


TICK_SVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>'


# ── Interactive pieces shared by the Vendure and WordPress pages ──────
# All of it is plain HTML that reads without JavaScript; hulo-ui.js only
# enhances it (tabs, copy buttons, filters, the period switch, scrollspy).

# Index-page categories (a plugin may sit in several).
CATEGORIES = [
    ('payments-checkout', 'Payments & checkout', ['payments', 'checkout-guard', 'fraud-prevention', 'business-credit']),
    ('sales-customers', 'Sales & customers', ['quotations', 'review-requests']),
    ('marketing-analytics', 'Marketing & analytics', ['email-tracking', 'visitor-analytics']),
    ('security-access', 'Security & access', ['geo-block', 'checkout-guard', 'fraud-prevention']),
]


def categories_of(slug: str) -> list[str]:
    return [cid for cid, _, slugs in CATEGORIES if slug in slugs]


def card_keywords(slug: str, package: str = '') -> str:
    """Extra words the catalogue search matches on a card: the slug as it is
    written in URLs (geo-block), its package name and the names of the card's
    categories. The search treats hyphens as spaces (hulo-ui.js norm())."""
    return ' '.join([slug] + ([package] if package else [])
                    + [label for cid, label, slugs in CATEGORIES if slug in slugs])


SEARCH_SVG = ('<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" '
              'aria-hidden="true" focusable="false"><circle cx="11" cy="11" r="7"/><line x1="20" y1="20" x2="16.5" y2="16.5"/></svg>')


def catalog_controls(slugs: list[str], noun: str) -> str:
    """Category chips, then the search box with the result count beside it.
    Without scripts this is not shown (every card is listed); with them it is
    laid out from the first paint, invisible until hulo-ui.js wires it up, so
    the cards never jump down when the script arrives."""
    chips = [('all', 'All', len(slugs))] + [
        (cid, label, sum(1 for s in slugs if s in members)) for cid, label, members in CATEGORIES]
    chip_html = ''.join(
        f'<label class="hu-chip"><input type="radio" name="hu-cat" value="{cid}"{" checked" if cid == "all" else ""}>'
        f'<span data-name="{html.escape(label)}">{html.escape(label)} <span class="hu-chip-n" aria-hidden="true">{n}</span>'
        f'<span class="sr-only">, {n} plugins</span></span></label>'
        for cid, label, n in chips if n)
    return f'''<div class="hu-cat hu-needs-js" data-catalog-controls>
<fieldset class="hu-chips"><legend>Show {noun} for</legend>{chip_html}</fieldset>
<div class="hu-cat-row">
<div class="hu-search">{SEARCH_SVG}<label for="hu-cat-q" class="sr-only">Search the {noun}</label><input id="hu-cat-q" type="search" placeholder="Search plugins" autocomplete="off" spellcheck="false"></div>
<p class="hu-cat-count" role="status" data-catalog-count>Showing all {len(slugs)} plugins.</p>
</div>
</div>'''


def catalog_empty(noun: str) -> str:
    return (f'<p class="hu-cat-empty" data-catalog-empty hidden>No {noun} match that search.<br>'
            f'<button type="button" class="btn btn-secondary" data-catalog-reset>Show all {noun}</button></p>')


# "Expand all" above a FAQ list: laid out (invisible) from the first paint when
# scripts run, wired up by hulo-ui.js; not shown without scripts.
EXPAND_BAR = '<div class="hu-expand-bar hu-needs-js"><button type="button" class="hu-expand">Expand all</button></div>'


def section_nav(items: list[tuple[str, str]], platform: str) -> str:
    """Sticky "On this page" bar under the hero: [(id, label)]."""
    lis = ''.join(f'<li><a href="#{sid}">{html.escape(label)}</a></li>' for sid, label in items)
    return (f'<nav class="hu-secnav pf-{platform}" aria-label="On this page" data-spy>'
            f'<div class="container-page"><ul class="hu-secnav-list">{lis}</ul></div></nav>\n')


def wbr(code_html: str) -> str:
    """Break opportunities for a one-line command that wraps on a phone: after
    a '/' (not inside '//') and after a '-' inside a word, so a line breaks at
    a path or package boundary (@huloglobal/ | vendure-plugin-payments), never
    mid-word. Only text is touched, never tags or entities."""
    def text(seg: str) -> str:
        seg = _re.sub(r'/(?![/<])', '/<wbr>', seg)
        return _re.sub(r'(?<=\w)-(?=\w)', '-<wbr>', seg)
    return ''.join(part if part.startswith('<') else text(part)
                   for part in _re.split(r'(<[^>]+>)', code_html))


def wrap_lines(code_html: str) -> str | None:
    """Multi-line code that wraps a line that does not fit instead of
    scrolling sideways: each line becomes a full-width inline block
    (span.hu-ln) whose continuation is indented two characters past the
    line's own indentation (.hu-i0 … .hu-i12 in hulo-ui.css), with wbr()
    break opportunities. The line feeds stay between the lines, as text, so
    the Copy button, a selection and innerText all give the code exactly as
    written (block-level lines would double every line break there). None
    when a tag spans two lines (the caller keeps the code as it is)."""
    lines = code_html.split('\n')
    for line in lines:
        opened = len(_re.findall(r'<(?!/)(?!wbr\b)(?!br\b)[a-zA-Z][^>]*>', line))
        if opened != len(_re.findall(r'</[a-zA-Z]+\s*>', line)):
            return None
    out = []
    for line in lines:
        text = html.unescape(_re.sub(r'<[^>]+>', '', line))
        lead = len(text) - len(text.lstrip(' '))
        level = min(lead // 2 * 2, 12)
        out.append(f'<span class="hu-ln hu-i{level}">{wbr(line)}</span>')
    return '\n'.join(out)


def code_block(code_html: str, label: str, cls: str = 'hu-code', wrap_cls: str = '', tag: str = 'pre') -> str:
    """A code sample that the script gives a Copy button (label: what it copies,
    for the button's accessible name). A one-line command may wrap on a
    phone, at path and package boundaries (wbr()); multi-line code keeps its
    lines and wraps one that does not fit with a hanging indent
    (wrap_lines()), with the button in a strip above the code. Code that
    wraps never scrolls, so it is not a tab stop."""
    one_line = '\n' not in code_html
    wc = f'hu-codewrap {"hu-codewrap-1" if one_line else "hu-codewrap-n"} {wrap_cls}'.strip()
    focus = ''
    if one_line:
        cls += ' hu-oneline'
        body = wbr(code_html)
    else:
        body = wrap_lines(code_html)
        if body is None:
            body, focus = code_html, ' tabindex="0"'  # keeps its lines and scrolls sideways
        else:
            cls += ' hu-wrap'
    inner = f'<code>{body}</code>' if tag == 'pre' else body
    return f'<div class="{wc}"><{tag} class="{cls}"{focus} data-copy="{html.escape(label)}">{inner}</{tag}></div>'


PERIODS = [('monthly', 'Monthly'), ('annual', 'Annual'), ('lifetime', 'Lifetime')]


def period_switch(periods: list[str]) -> str:
    """Monthly | Annual | Lifetime radio group: the script shows one plan at a
    time; without it every plan is listed and the switch is not shown. Laid
    out (invisible) from the first paint when scripts run, so the card never
    jumps when the script arrives."""
    opts = ''.join(
        f'<label><input type="radio" name="hu-period" value="{v}"{" checked" if v == "monthly" else ""}><span>{label}</span></label>'
        for v, label in PERIODS if v in periods)
    return f'<fieldset class="hu-seg hu-needs-js" data-period-switch><legend>Billing period</legend>{opts}</fieldset>'


def has_full_annual(annual: dict) -> bool:
    """Offer the annual plan only when every chargeable currency has its price."""
    return all(annual.get(cc) for cc in PURCHASABLE_CURRENCIES)


# Release notes ("What's new" on product pages). Both changelog formats are
# normalised to [{'version', 'date', 'intro': [html], 'groups': [{'label',
# 'cls', 'items': [entry]}]}], where an entry is {'html', 'kinds', 'sub':
# [html], 'tail': html} or {'subhead': html} (a heading over the entries after
# it; never counted or filtered). Kinds drive the filter chips: security (a
# Security heading, or a line starting "Security:" or "**Security"), fix (a
# Fixed heading or a "Fix:" line) and feature (an Added heading, or "First
# release"). A feature line that merely starts with the word ("Security
# headers on every response") is not a security change.
KIND_CHIPS = [('security', 'Security'), ('fix', 'Fixes'), ('feature', 'Features')]
HEADING_KIND = {'security': 'security', 'fixed': 'fix', 'fixes': 'fix', 'bug fixes': 'fix',
                'added': 'feature', 'new': 'feature', 'features': 'feature', 'new features': 'feature'}


def _starts_security(text: str) -> bool:
    t = text.strip()
    return bool(_re.match(r'^Security\s*:', t) or _re.match(r'^\*\*Security\b', t))


def vendure_releases(raw: list[dict]) -> list[dict]:
    """parse_changelog() output → normalised releases."""
    out = []
    for r in raw:
        groups = []
        for heading, items in r['sections']:
            key = heading.strip().lower()
            gk = HEADING_KIND.get(key)
            cls = key if key in ('added', 'changed', 'fixed', 'security', 'removed', 'deprecated') else 'other'
            norm_items = []
            for it in items:
                if 'subhead' in it:
                    norm_items.append({'subhead': _md_inline(it['subhead'])})
                    continue
                kinds = {gk} if gk else set()
                if _starts_security(it['text']):
                    kinds.add('security')
                norm_items.append({'html': _md_inline(it['text']), 'kinds': sorted(kinds) or ['other'],
                                   'sub': [_md_inline(x) for x in it.get('sub', [])],
                                   'tail': _md_inline(it['tail']) if it.get('tail') else ''})
            groups.append({'label': heading.strip(), 'cls': cls, 'items': norm_items})
        out.append({'version': r['version'], 'date': r.get('date', ''),
                    'intro': [_md_inline(t) for t in r.get('intro', [])], 'groups': groups})
    return out


def entries(group: dict) -> list[dict]:
    """A group's change entries, without its sub-headings."""
    return [it for it in group['items'] if 'subhead' not in it]


def _semver(v: str) -> tuple:
    return tuple(int(x) for x in _re.findall(r'\d+', v.split('-')[0])[:3])


def published_only(releases: list[dict], published: str, what: str) -> list[dict]:
    """Release notes up to the version customers can actually install (a
    changelog entry for a release that is not out yet stays off the page)."""
    if not published:
        return releases
    keep = [r for r in releases if _semver(r['version']) <= _semver(published)]
    if len(keep) < len(releases):
        print(f"  note {what}: {len(releases) - len(keep)} changelog entr{'y' if len(releases) - len(keep) == 1 else 'ies'} "
              f"newer than the published {published} left off the page")
    return keep


SEC_TAG = '<span class="hu-tag hu-tag-sec">Security</span>'


def group_html(g: dict, list_cls: str, tag_each: bool = True, keep: int | None = None) -> str:
    """One group's entries as lists: nested '  - ' items become a nested
    list, a sub-heading starts a sub-group (hidden by the filter when none
    of its entries match; a sub-heading with a 'cls' is a kind label, drawn
    like a group label). tag_each=False leaves the Security tag off the
    lines of a Security group whose label already says so. keep: show only
    the first `keep` entries until "Show all N changes" (the rest, and any
    list or sub-group left with none of the first, carry .hu-cl-x)."""
    seen = [0]

    def li(it):
        extra = keep is not None and seen[0] >= keep
        seen[0] += 1
        tag = SEC_TAG + ' ' if 'security' in it['kinds'] and (tag_each or g['cls'] != 'security') else ''
        sub = (f'<ul class="hu-cl-sub">' + ''.join(f'<li>{x}</li>' for x in it['sub']) + '</ul>') if it.get('sub') else ''
        tail = f'<p class="hu-cl-tail">{it["tail"]}</p>' if it.get('tail') else ''
        x = ' class="hu-cl-x"' if extra else ''
        return (f'<li data-kind="{" ".join(it["kinds"])}"{x}>{tag}{it["html"]}{sub}{tail}</li>', extra)
    out, cur, head = [], [], None

    def flush():
        hidden_all = bool(cur) and all(extra for _, extra in cur)
        x = ' hu-cl-x' if hidden_all else ''
        lst = (f'<ul class="{list_cls}{x if head is None else ""}">' + ''.join(h for h, _ in cur) + '</ul>') if cur else ''
        if head is not None:
            label = (f'<p class="hu-grp-label hu-grp-sub is-{head["cls"]}">{head["subhead"]}</p>' if head.get('cls')
                     else f'<p class="hu-subhead">{head["subhead"]}</p>')
            out.append(f'<div class="hu-subgrp{x}" data-subgrp>{label}{lst}</div>')
        elif lst:
            out.append(lst)
    for it in g['items']:
        if 'subhead' in it:
            flush()
            cur, head = [], it
        else:
            cur.append(li(it))
    flush()
    return ''.join(out)


def new_pill(date: str) -> str:
    """The "New" pill for a release no more than NEW_DAYS old on the build
    date; data-new-until lets the script drop it once that has passed."""
    if not date or not is_new(date):
        return ''
    try:
        until = (_dt.date.fromisoformat(date[:10]) + _dt.timedelta(days=NEW_DAYS)).isoformat()
    except ValueError:
        return ''
    return f'<span class="hu-pill hu-pill-new" data-new-until="{until}">New</span>'


# A release that opens by default (the latest) and has more than CLIP_AT
# changes shows about CLIP_SHOW of them, spread over its groups (at least two
# each), then "Show all N changes".
CLIP_AT, CLIP_SHOW = 10, 8


def _release_html(r: dict, idx: int, id_prefix: str) -> str:
    kinds_here = {k for g in r['groups'] for it in entries(g) for k in it['kinds']}
    total = sum(len(entries(g)) for g in r['groups'])
    groups = [g for g in r['groups'] if entries(g)]
    keep = max(2, -(-CLIP_SHOW // max(1, len(groups)))) if idx == 0 and total > CLIP_AT else None
    clip = keep is not None and any(len(entries(g)) > keep for g in groups)
    if not clip:
        keep = None
    head = [f'<span class="hu-ver">v{html.escape(r["version"])}</span>']
    if r['date']:
        head.append(f'<time class="hu-rel-date" datetime="{html.escape(r["date"])}">{html.escape(pretty_date(r["date"]))}</time>')
    if r.get('scope'):
        head.append(f'<span class="hu-rel-scope">{html.escape(r["scope"])}</span>')
    head.append(new_pill(r['date']))
    if idx == 0:
        head.append('<span class="hu-pill hu-pill-latest">Latest</span>')
    if 'security' in kinds_here:
        head.append(SEC_TAG)
    body = ''.join(f'<p class="hu-rel-intro" data-cl-intro>{t}</p>' for t in r['intro'])
    for g in r['groups']:
        # A Security group needs no label: every line in it carries the tag.
        # A WordPress release's groups are its editions (free plugin, Pro
        # add-on), each with kind labels inside (build_wordpress.by_kind()).
        if g['cls'] in ('free', 'pro'):
            label = f'<p class="hu-ed-label">{html.escape(g["label"])}</p>'
        else:
            label = (f'<p class="hu-grp-label is-{g["cls"]}">{html.escape(g["label"])}</p>'
                     if g['label'] and g['cls'] != 'security' else '')
        ed = ' hu-grp-ed' if g['cls'] in ('free', 'pro') else ''
        body += f'<div class="hu-grp{ed}" data-grp>{label}{group_html(g, "hu-cl-list", keep=keep)}</div>'
    rid = f'{id_prefix}-v{html.escape(r["version"])}'
    more = (f'<button type="button" class="hu-clip-btn hu-needs-js" data-clip-btn aria-expanded="false" '
            f'aria-controls="{rid}-body">Show all {total} changes</button>' if clip else '')
    return (f'<details class="hu-rel" id="{rid}" data-rel{" data-clip" if clip else ""}{" open" if idx == 0 else ""}>'
            f'<summary>{"".join(head)}</summary><div class="hu-rel-body" id="{rid}-body">{body}{more}</div></details>')


SHOW_FIRST = 5


def kind_filter(releases: list[dict], name: str, cls: str = 'hu-cl-tools', folded: int | None = None) -> str:
    """All / Security / Fixes / Features chips, only for kinds the notes
    contain. Shown from the first paint when scripts run (the hu-js class on
    <html>), so the list below never jumps when the script arrives. folded:
    how many releases show while the rest wait behind "Show all N releases"
    (the status line then says so on All, data-folded)."""
    counts = {k: 0 for k, _ in KIND_CHIPS}
    for r in releases:
        for g in r['groups']:
            for it in entries(g):
                for k in it['kinds']:
                    if k in counts:
                        counts[k] += 1
    chips = [(k, label, counts[k]) for k, label in KIND_CHIPS if counts[k]]
    if not chips:
        return ''
    total = len(releases)
    chip_html = (f'<label class="hu-chip"><input type="radio" name="{name}-kind" value="all" checked>'
                 f'<span>All</span></label>' + ''.join(
                     f'<label class="hu-chip"><input type="radio" name="{name}-kind" value="{k}">'
                     f'<span>{label} <span class="hu-chip-n" aria-hidden="true">{n}</span>'
                     f'<span class="sr-only">, {n} {"change" if n == 1 else "changes"}</span></span></label>' for k, label, n in chips))
    fold = (f' data-folded="Showing the latest {folded} of {total} releases."'
            if folded is not None and folded < total else '')
    return (f'<div class="{cls} hu-needs-js" data-cl-tools><fieldset class="hu-chips" data-cl-filter>'
            f'<legend>Show changes</legend>{chip_html}</fieldset>'
            f'<p class="hu-cl-status" role="status" data-cl-status data-all="Showing all {total} release{"" if total == 1 else "s"}."{fold}></p></div>')


def release_notes(releases: list[dict], product: str, full_url: str | None = None,
                  id_prefix: str = 'whats-new', lead_html: str | None = None) -> str:
    """The "What's new" block: latest release open, the rest folded, releases
    past the first five behind "Show all N releases" (a disclosure: the label
    stays put and aria-expanded carries the state), kind filter chips for the
    kinds the notes actually contain."""
    if not releases:
        return ''
    latest = releases[0]
    when = f', {pretty_date(latest["date"])}' if latest['date'] else ''
    full = (f' <a href="{full_url}">Full changelog<span class="sr-only"> for {html.escape(product)}</span></a>'
            if full_url else '')
    lead = lead_html or (f'<p class="hu-cl-lead">Latest release: <span class="font-mono">v{html.escape(latest["version"])}</span>'
                         f'{html.escape(when)}.{full}</p>')
    tools = kind_filter(releases, id_prefix, folded=SHOW_FIRST)
    first = ''.join(_release_html(r, i, id_prefix) for i, r in enumerate(releases[:SHOW_FIRST]))
    rest = ''
    if len(releases) > SHOW_FIRST:
        n = len(releases)
        more_id = f'{id_prefix}-older'
        rest = (f'<button type="button" class="btn btn-secondary hu-more-btn hu-needs-js" data-cl-more-btn '
                f'aria-controls="{more_id}" aria-expanded="false">Show all {n} releases</button>'
                f'<div class="hu-more" id="{more_id}" data-cl-more>'
                + ''.join(_release_html(r, i + SHOW_FIRST, id_prefix)
                          for i, r in enumerate(releases[SHOW_FIRST:])) + '</div>')
    return (f'{lead}<div data-changelog>{tools}<div class="hu-rels">{first}</div>{rest}</div>')


def price_range(plan: str, ccy: str = 'GBP') -> str:
    """'£2.95–£14.95' across the suite for one plan, from each plugin's price
    in one currency."""
    def amount(s):
        m = _re.search(r'[0-9][0-9.]*', s)
        return float(m.group(0)) if m else 0.0
    vals = sorted({p.get('pricing', CURRENCIES)[ccy][plan] for p in PLUGINS}, key=amount)
    return vals[0] if len(vals) == 1 else f'{vals[0]}–{vals[-1]}'


def ccy_range_html(plan: str) -> str:
    """The suite's price range for one plan, in GBP, following the currency
    picker (data-ccy-prices: the range in every currency the checkout bills)."""
    ranges = {cc: price_range(plan, cc) for cc in PURCHASABLE_CURRENCIES
              if all(cc in p.get('pricing', CURRENCIES) for p in PLUGINS)}
    return (f'<span data-ccy-prices="{html.escape(json.dumps(ranges, ensure_ascii=False))}">'
            f'{html.escape(ranges["GBP"])}</span>')


def index_page():
    def card_meta(p):
        bits = []
        dl = npm_downloads_last_month(p['pkg'])
        ytd = npm_downloads_this_year(p['pkg'])
        if dl:
            bits.append(f'{dl:,} downloads/mo')
        if ytd:
            bits.append(f'{ytd:,} this year')
        if p['slug'] in VENDURE_DIRECTORY_LISTED:
            bits.append('<a href="https://docs.vendure.io/plugins" class="underline underline-offset-2">Vendure directory</a>')
        elif p['slug'] in VENDURE_DIRECTORY_SUBMITTED:
            bits.append('Vendure directory: submitted')
        return ('<p class="mt-3 text-xs text-ink-500">' + ' · '.join(bits) + '</p>') if bits else ''
    short_features = {
        'business-credit': [
            'Applications, invitations, auto-approval, company accounts',
            'Pay on Account with net-terms invoices + prepaid funds',
            'Settlements by any method, Stripe pay links, payment plans',
            'Statements, dunning, late fees + a reward-points programme',
        ],
        'payments': [
            'Eleven payment systems behind one contract',
            'Hosted checkout page — no provider code in your storefront',
            'Wallets, 3-D Secure, holds, refunds, disputes, subscriptions',
            'Routing, rules, surcharges + one ledger dashboard',
        ],
        'checkout-guard': [
            'Stripe manual-capture holds that place the order',
            'Bank transfer with auto-expiry + reminders',
            'Failed-payment log + nightly Stripe reconciliation',
            # On by default since 0.2.1: after repeated declines from one IP (or
            # on one order) payments are refused (the package README,
            # "Card-testing gate").
            'Card-testing gate that refuses payments after repeated declines',
            'Session-bound order lookup, rate limits, funnel',
        ],
        'quotations': [
            'Quote builder with live catalogue prices',
            'Signed accept/decline link with typed-name signature',
            'Auto-chasers, expiry reminders + auto-expiry',
            'Accepted quote → draft order at the exact quoted total',
        ],
        'email-tracking': [
            'Every send, delivery, bounce, open and click as a raw event',
            'Verified Postmark / SendGrid / Mailgun / SES webhooks',
            'Human / machine classification (Gmail proxy, Safe Links, …)',
            'Order activity timeline + PDF evidence report',
        ],
        'geo-block': [
            '37 region presets (EU, EEA, GCC, NATO, …)',
            'Soft-block (browse-only) mode',
            'IPv4 / IPv6 allowlist, business hours, maintenance windows',
            '"What-if" simulator + stats panel',
        ],
        'visitor-analytics': [
            'Page views + funnel + exit pages',
            'Conversion goals with URL globs',
            'Bot detection + privacy-first defaults',
            'Every event recorded free, no daily cap',
        ],
        'fraud-prevention': [
            'Risk score on every order, server-side',
            'Card AVS postcode / address mismatch from the issuer',
            'Monitor / hold / enforce modes + review queue',
            'Threat feeds: FireHOL, Spamhaus, Tor, disposable emails',
            'Fulfilment held until a human approves',
        ],
        'review-requests': [
            'Trustpilot invitations timed off order dates',
            'Free Trustpilot — no paid Feedback Service',
            'Live TrustScore in the email as social proof',
            'Exclusions, cooldown, one-click unsubscribe',
        ],
    }
    cards = []
    for p in PLUGINS:
        feats_html = '\n'.join(
            f'<li><span class="text-accent-600 shrink-0" style="margin-top:2px">{TICK_SVG}</span><span>{html.escape(f)}</span></li>'
            for f in short_features[p['slug']]
        )
        # The version links to the product page's release notes when the
        # package has a changelog, else to the changelog page.
        notes_href = (f"/vendure-plugins/{p['slug']}/#whats-new" if p.get('releases')
                      else f"/vendure-plugins/{p['slug']}/changelog/")
        cards.append(f'''
<article class="vp-card pf-card" data-cats="{' '.join(categories_of(p['slug']))}" data-keywords="{html.escape(card_keywords(p['slug'], p['pkg']))}">
  <div class="vp-card-top">
    <img class="vp-plugin-logo" src="/vendure-plugins/logos/{p['slug']}.svg" alt="" width="56" height="56">
    <a href="{notes_href}" class="hu-ver-link">What's new<span class="sr-only"> in {html.escape(p['title'])} for Vendure, version</span> <span class="hu-ver" data-hulo-pkg="{html.escape(p['pkg'])}" data-hulo-version-prefix="v">v{p['version']}</span></a>
  </div>
  <h3>{html.escape(p['title'])}<span class="sr-only"> for Vendure</span></h3>
  <p class="vp-card-tagline">{_md_inline(p['tagline'])}</p>
  <ul>{feats_html}</ul>
  <div class="vp-card-actions">
    {card_meta(p)}
    <a href="/vendure-plugins/{p['slug']}/" class="btn btn-primary text-sm" style="padding:.6rem 1.2rem">Learn more<span class="sr-only"> about {html.escape(p['title'])} for Vendure</span> →</a>
  </div>
</article>''')

    # Comparison: one column per plugin, in catalogue order, from per-plugin
    # values (the shared rows are the same suite-wide features).
    same = lambda v: {p['slug']: v for p in PLUGINS}
    compare = [
        ('Drop-in install (one yarn add)', same('yes')),
        ('Channel-aware', same('yes')),
        ('Admin UI included', same('yes')),
        ('MySQL 8 / MariaDB / PostgreSQL', same('yes')),
        ('Licence activation in the admin', same('yes')),
        ('One-click in-app updates', same('yes')),
        # Counted in each package's source (2026-11-13, the parity-wave versions): its entities and the
        # tables it creates on boot, not the licence store every plugin shares.
        ('Database tables', {'quotations': '9', 'email-tracking': '4', 'geo-block': '1', 'visitor-analytics': '7',
                             'fraud-prevention': '10', 'review-requests': '8', 'checkout-guard': '7',
                             'business-credit': '15', 'payments': '7'}),
        ('Privacy controls', {'quotations': 'Signed links, no tracking pixels', 'email-tracking': 'IP hash',
                              'geo-block': 'IP allowlist', 'visitor-analytics': 'DNT, IP anonymisation, consent gate',
                              'fraud-prevention': 'Allowlist bypass', 'review-requests': 'Opt-out + exclusions',
                              'checkout-guard': 'Session-bound order access',
                              'business-credit': 'Customer-scoped API, no card data stored',
                              'payments': 'Saved cards stay with Stripe / Adyen'}),
        ('Offline licence verification', same('yes')),
        # † on every plugin that calls a third-party service (THIRD_PARTY);
        # the note under the table says which, and why.
        ('Self-hosted (no customer data sent to us)', {**same('yes'), **{s: 'yes-note' for s in NOTED_THIRD_PARTY}}),
    ]
    def fmt_cell(c, plain=False):
        if c == 'yes': return '<span class="text-accent-600 font-bold">✓</span>' if not plain else '✓'
        if c == 'yes-note':
            return ('<span class="text-accent-600 font-bold">✓</span>'
                    '<sup><a href="#threat-intel-note" class="text-ink-600" style="text-decoration:none;display:inline-block;min-width:24px;min-height:24px;text-align:center">†<span class="sr-only"> see the note on third-party services</span></a></sup>'
                    if not plain else '✓ †')
        if c == 'no': return '<span class="text-ink-500">—</span>' if not plain else '—'
        return html.escape(c)
    rows_html = '\n'.join(
        '<tr>' +
        f'<th class="p-4 font-semibold text-ink-800 border-t border-ink-100" style="font-size:14px; text-align:left">{html.escape(label)}</th>' +
        ''.join(
            f'<td class="p-4 border-t border-ink-100 text-sm {"text-ink-900 font-medium" if vals[p["slug"]] not in ("yes", "yes-note", "no") else ""}" style="text-align:center; vertical-align:middle">{fmt_cell(vals[p["slug"]])}</td>'
            for p in PLUGINS
        ) +
        '</tr>'
        for label, vals in compare
    )
    compare_head = ''.join(
        f'<th class="p-4 font-semibold text-ink-900" style="text-align:center">{html.escape(p["title"])}</th>' for p in PLUGINS)
    # Mobile fallback: render the same data as cards, one per plugin
    mobile_cards = []
    for p in PLUGINS:
        rows_for_card = '\n'.join(
            f'<div class="vp-cmp-row">'
            f'<span class="vp-cmp-key">{html.escape(label)}</span>'
            f'<span class="vp-cmp-val">{fmt_cell(vals[p["slug"]])}</span>'
            f'</div>'
            for label, vals in compare
        )
        mobile_cards.append(
            f'<article class="vp-compare-card">'
            f'<h3 class="font-bold text-lg text-ink-900 mb-1">{html.escape(p["title"])}</h3>'
            f'<div>{rows_for_card}</div>'
            f'</article>'
        )

    # Compatibility matrix — one row per plugin. The Vendure range is each
    # plugin's declared peer dependency; "Verified on" is the Vendure the
    # monorepo builds and runs the tests against before a release
    # (VERIFIED_VENDURE, read from the installed @vendure/core). No package
    # declares a Node or TypeScript range, so the table shows none.
    compat_rows_html = ''
    for p in PLUGINS:
        vendure_range = html.escape(range_text(vendure_peer_range(p['pkg'])) or '—')
        verified = f'<span class="vp-compat-ok">✓ {html.escape(VERIFIED_VENDURE)}</span>' if VERIFIED_VENDURE else '—'
        compat_rows_html += (
            '<tr>'
            f'<th style="text-align:left"><a href="/vendure-plugins/{p["slug"]}/">{html.escape(p["title"])}</a></th>'
            f'<td style="text-align:center"><span class="vp-compat-ver font-mono" data-hulo-pkg="{html.escape(p["pkg"])}" data-hulo-version-prefix="v">v{p["version"]}</span></td>'
            f'<td style="text-align:center"><span class="font-mono">{vendure_range}</span></td>'
            f'<td style="text-align:center">{verified}</td>'
            '</tr>'
        )
    min_v = suite_min()
    verified_h2 = (f'Verified on Vendure {html.escape(VERIFIED_VENDURE)}.' if VERIFIED_VENDURE
                   else f'Built for Vendure {min_v} and later 3.x.')
    verified_p = (f'Current releases are built and tested against Vendure {html.escape(VERIFIED_VENDURE)} before they are published.'
                  if VERIFIED_VENDURE else 'Current releases are built and tested before they are published.')
    # Source: the plugins whose GitHub repository is public right now.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=9) as ex:
        repos = dict(zip([p['slug'] for p in PLUGINS], ex.map(public_repo, [p['pkg'] for p in PLUGINS])))
    open_src = [p for p in PLUGINS if repos.get(p['slug'])]
    if len(open_src) == len(PLUGINS):
        src_sentence = ' The source of every plugin is public on GitHub under <a class="underline underline-offset-2" href="https://github.com/huloglobal">github.com/huloglobal</a>.'
    elif open_src:
        links = [f'<a class="underline underline-offset-2" href="{repos[p["slug"]]}">{html.escape(p["title"])}</a>' for p in open_src]
        src_sentence = (' The source of ' + ', '.join(links[:-1]) + (' and ' if len(links) > 1 else '') + links[-1]
                        + ' is public on GitHub under <a class="underline underline-offset-2" href="https://github.com/huloglobal">github.com/huloglobal</a>.')
    else:
        src_sentence = ''

    faqs = [
        ('How are the plugins licensed?', f'Each plugin is licensed individually. Every install gets <strong>14 days with every feature on, no card and no key</strong>. To keep the premium features, subscribe from the plugin\'s admin page at any point, as a monthly ({ccy_range_html("monthly")}/mo) or annual (two months free) subscription. Subscribe during the 14 days and the first charge is taken when they end (or 49 hours after checkout, if that is later), never before; subscribe after them and it is taken at checkout. You can cancel any time. Or buy a one-off lifetime licence ({ccy_range_html("lifetime")}, never expires, free updates for the lifetime of the plugin). Every option gives you a JWT licence key that installs itself in the admin.'),
        ('How do I buy and activate a licence?', 'Open the plugin\'s page in your Vendure admin, pick monthly or annual on the licence banner and click <strong>Subscribe</strong> (or choose lifetime and click <strong>Buy lifetime</strong>). Stripe Checkout opens in a new tab; within a minute of payment the licence installs itself in the admin — no email round-trip, no <code>.env</code> edit, no restart. Renewed subscription keys are picked up automatically. Prefer to buy on the web? Use the plugin\'s buy page and paste the emailed key into the admin instead.'),
        ('How do I manage / cancel my subscription?', 'Use <strong>Manage billing</strong> on the plugin\'s page in your Vendure admin, or the Customer Portal link in our subscription emails (for example the renewal reminder), to update your payment method, see invoices or cancel. You can also cancel by replying to the email your licence key came in. Cancelling takes effect at the end of the month or year you have paid for, and the licence keeps working until then. Lifetime customers have nothing to manage; reply to your receipt if you need a VAT invoice.'),
        ('I lost my licence key — what now?', f'Re-send every active key on file at <a class="underline underline-offset-2" href="{LICENCE_PAGES}/forgot">huloglobal.com/licence/forgot</a>. We always show the same confirmation regardless of whether the email is on file (anti-enumeration), so check spam if nothing arrives. Limited to 5 requests per email per day.'),
        ('Can I export or delete my data?', f'Yes — under UK GDPR you have a right to see, export and erase the personal data we hold. Visit <a class="underline underline-offset-2" href="{LICENCE_PAGES}/privacy">huloglobal.com/licence/privacy</a> and we\'ll email you a magic link to do both.'),
        ('Do the plugins call home?', 'Only about the licence, and never with customer data. The licence key itself is verified offline, against a public key built into the plugin. Once a day each plugin sends our licence server a heartbeat (the plugin\'s name and version, its licence id if it has one, and a fingerprint of the build) and, while it has no licence key, a check-in with an installation id (a hash of the server\'s hostname and platform, not the hostname itself) so the server can keep the 14-day evaluation clock. They carry usage counts, numbers only and never names, emails or orders, so the reminder and renewal emails can say what the plugin did. The licence server keeps the IP address a check-in last came from, and links an installation to your licence if you buy from its admin page; the <a class="underline underline-offset-2" href="/legal/privacy/">Privacy Policy</a> says what we keep and why. Once a week the plugin fetches the licence revocation list (cached and soft-fail, so a brief outage at our end never disables your store), after you click <strong>Subscribe</strong> in the admin it asks the licence server for your new key, and, with a licence key or during the evaluation, once a day it asks the licence server whether a newer version or a security fix is out (sending the plugin\'s name, version and its licence key or evaluation token). Set <code>HULO_HEARTBEAT_DISABLED=true</code> to stop the heartbeat; the licence keeps working.'),
        ('Where does customer data live?', 'On your Vendure server — same DB as the rest of your data. No third-party analytics provider. The visitor-analytics plugin\'s ingest endpoint is on your domain.'),
        ('What if I don\'t buy a licence?', 'Each plugin keeps running in its free tier after the 14 days, for as long as you like: every product page lists what the free tier includes under <strong>Free tier vs licensed</strong>. Geo-block, for example, keeps enforcing your rules with five presets, and Visitor Analytics keeps recording every event with no daily cap. The weekly report and the set-up checklist need a licence. Your settings and data are kept, so a key switches the licensed features straight back on.'),
        ('Can I see the source?', 'Yes. The plugins are free software under the GNU AGPL-3.0, on npm and GitHub alike; what we sell is the licence key that switches on the premium features, with update and security notices, hosted services and support. If you modify a plugin and let others use it over a network, the AGPL asks you to offer them your modified source. Each plugin\'s admin page links to the source of the exact version you run. See <a class="underline underline-offset-2" href="/legal/open-source/">Open source and licensing</a>.' + src_sentence),
        ('How do I get support?', 'Support is for licensed customers and installations in their evaluation. Email <a class="underline underline-offset-2" href="mailto:support@huloglobal.com">support@huloglobal.com</a> or use <a class="underline underline-offset-2" href="https://huloglobal.com/support">huloglobal.com/support</a>, and please quote your licence key or order number so we can find your licence.'),
        ('Do they work on Vendure 2.x?', f'They need Vendure {min_v} or later (any 3.x from {min_v}). Vendure 2.x isn\'t supported because we use some of the 3.x customField improvements.'),
    ]
    # Ids for the answers other pages link to (revealHash() opens them).
    faq_ids = {'Do the plugins call home?': 'call-home'}
    def faq_item(q, a):
        attr = f' id="{faq_ids[q]}"' if q in faq_ids else ''
        return f'<details{attr}><summary>{html.escape(q)}</summary><p>{a}</p></details>'
    faq_html = '\n'.join(faq_item(q, a) for q, a in faqs)

    body = f'''
<section class="vp-hero pf-vd">
<div class="container-page relative page-y">
<span class="pf-badge">For Vendure</span>
<h1 class="mt-5 max-w-3xl text-4xl sm:text-5xl md:text-6xl font-bold tracking-tight text-ink-900 leading-[1.04]">
Production-grade plugins for your Vendure store.
</h1>
<p class="mt-6 max-w-2xl text-lg md:text-xl text-ink-600 leading-relaxed">
Battle-tested in our own UK e-commerce stack. One <code class="font-mono text-sm bg-ink-100 px-1.5 py-0.5 rounded">yarn add</code>, one config line, ready in 5 minutes.
</p>
<p class="pf-install"><strong>Install:</strong> one npm package per plugin, <code>npm install @huloglobal/vendure-plugin-&lt;name&gt;</code> (or yarn / pnpm), then register it in <code>vendure-config.ts</code>. Building on WordPress instead? The same plugins exist as <a href="/wordpress-plugins/" class="underline underline-offset-4">WordPress plugins</a>.</p>
</div>
</section>

<section class="vp-section pf-vd" style="background:#fff">
<div class="container-page" data-catalog>
<h2 class="text-3xl md:text-4xl font-bold tracking-tight text-ink-900" style="margin-bottom:40px">All nine Vendure plugins</h2>
{catalog_controls([p['slug'] for p in PLUGINS], 'Vendure plugins')}
<div class="vp-cards-grid">
{''.join(cards)}
</div>
{catalog_empty('Vendure plugins')}
</div>
</section>

<section class="vp-section" style="background:var(--color-ink-50,#f8fafc)">
<div class="container-page">
<div class="max-w-2xl mx-auto text-center" style="margin-bottom:56px">
<p class="text-sm font-semibold uppercase tracking-wider text-accent-600">At a glance</p>
<h2 class="mt-4 text-3xl md:text-4xl font-bold tracking-tight text-ink-900">Same shape, focused on different problems.</h2>
</div>
<!-- Desktop / wide tablet: full comparison table -->
<div class="vp-compare-table rounded-2xl border border-ink-100 bg-white table-wrap" role="region" aria-label="Plugin comparison" tabindex="0">
<table class="w-full" style="min-width:1460px">
<thead>
<tr>
<th class="p-4 font-medium text-sm text-ink-500" style="text-align:left"><span class="sr-only">Feature</span></th>
{compare_head}
</tr>
</thead>
<tbody>{rows_html}</tbody>
</table>
</div>
<!-- Mobile: stacked cards, one per plugin -->
<div class="vp-compare-cards" aria-hidden="false">
{''.join(mobile_cards)}
</div>
<p id="threat-intel-note" class="mt-6 text-xs text-ink-500 leading-relaxed max-w-3xl mx-auto md:mx-0">
<strong>†</strong> These plugins also call third-party services from your server, never Hulo Global. Required for what they do: <strong>Payments</strong> sends each payment to the providers you connect (Stripe, Adyen, PayPal and the others); <strong>Checkout Guard</strong> uses your own Stripe account for holds and the nightly reconciliation; <strong>Business Credit</strong> creates card pay links and top-ups in your own Stripe account. Optional: <strong>Fraud Prevention</strong> fetches threat intelligence — IP-reputation lookups (<code class="font-mono">ip-api.com</code>) and nightly public blocklist feeds (FireHOL, Spamhaus, Tor, disposable-email domains), cached, and switchable off — and reads the card checks from your Stripe account; <strong>Review Requests</strong> reads your live rating from Trustpilot or Google if you show it, and sends invitation emails via your own SMTP. <strong>Email Tracking</strong> looks up the IP address of each open and click at ipinfo.io or ip-api.com only if you switch IP enrichment on, and checks Amazon SES webhooks against Amazon's signing certificate. Alerts from any plugin go only to the channels you set up. The licence check-ins every plugin sends us are described under <a class="underline underline-offset-2" href="#call-home">“Do the plugins call home?”</a> below.
</p>
</div>
</section>

<section class="vp-section" id="compatibility" style="background:#fff">
<div class="container-page">
<div class="max-w-2xl mx-auto text-center" style="margin-bottom:48px">
<p class="text-sm font-semibold uppercase tracking-wider text-accent-600">Compatibility</p>
<h2 class="mt-4 text-3xl md:text-4xl font-bold tracking-tight text-ink-900">{verified_h2}</h2>
<p class="mt-4 text-ink-600 leading-relaxed">{verified_p} The table below is the current support surface — installs cleanly with <code class="font-mono text-sm bg-ink-100 px-1.5 py-0.5 rounded">yarn</code> or <code class="font-mono text-sm bg-ink-100 px-1.5 py-0.5 rounded">npm</code>.</p>
</div>
<div class="vp-compat-wrap rounded-2xl border border-ink-100 bg-white table-wrap" role="region" aria-label="Compatibility matrix" tabindex="0">
<table class="vp-compat w-full" style="min-width:520px">
<thead>
<tr>
<th style="text-align:left">Plugin</th>
<th style="text-align:center">Latest</th>
<th style="text-align:center">Vendure&nbsp;core</th>
<th style="text-align:center">Verified&nbsp;on</th>
</tr>
</thead>
<tbody>{compat_rows_html}</tbody>
</table>
</div>
<p class="mt-6 text-sm text-ink-500 max-w-3xl mx-auto text-center">
A boot-time check emits a non-fatal warning if <code class="font-mono text-xs bg-ink-100 px-1 py-0.5 rounded">@vendure/core</code> is outside the supported range, so a future 3.x upgrade is always safe to try. Vendure 4.0 will be tested and re-declared once its changelog lands.
</p>
</div>
</section>

<section class="vp-section" style="background:var(--color-ink-50,#f8fafc)">
<div class="container-page max-w-3xl">
<p class="text-sm font-semibold uppercase tracking-wider text-accent-600">FAQ</p>
<h2 class="mt-4 text-3xl md:text-4xl font-bold tracking-tight text-ink-900" style="margin-bottom:40px">Common questions.</h2>
{EXPAND_BAR}<div class="vp-faq">{faq_html}</div>
</div>
</section>
'''
    return header('Vendure plugins by Hulo Global',
                  'https://huloglobal.com/vendure-plugins/',
                  'Nine self-hosted Vendure plugins by Hulo Global: payments, checkout protection, fraud prevention, '
                  'business credit, quotations, reviews, email and more.') + platform_band('vd') + body + FOOTER


def plugin_page(p):
    # Feature copy uses the changelog's markdown subset (`code`, **bold**).
    feats_html = '\n'.join(
        f'<div class="vp-feat"><div class="vp-feat-tick" aria-hidden="true">{TICK_SVG}</div><div><h3>{_md_inline(t)}</h3><p>{_md_inline(d)}</p></div></div>'
        for t, d in list(p['features']) + COMMON_FEATURES
    )
    endpoints_html = '\n'.join(
        f'<div class="vp-endpoint"><span class="vp-method {m}">{m}</span><code>{html.escape(path)}</code><span class="vp-desc">{html.escape(desc)}</span></div>'
        for m, path, desc in list(p['endpoints']) + common_endpoints(p['slug'])
    )
    env_var_name = 'HULO_LICENCE_KEY_' + p['slug'].upper().replace('-', '_')

    config_block = f'''<span class="vp-comment">// vendure-config.ts</span>
import {{ <span class="vp-key">{p['class']}</span> }} from <span class="vp-str">'{p['pkg']}'</span>;

export const config: VendureConfig = {{
  plugins: [
    <span class="vp-key">{p['class']}</span>.init({{
      publicBaseUrl: <span class="vp-str">'https://shop.example.com'</span>,
      licenceKey: process.env.<span class="vp-key">{env_var_name}</span>,
    }}),
    <span class="vp-comment">// ... your other plugins</span>
  ],
}};'''
    compile_block = f'''<span class="vp-comment">// compile-admin-ui.ts</span>
import {{ compileUiExtensions }} from <span class="vp-str">'@vendure/ui-devkit/compiler'</span>;
import {{ <span class="vp-key">{p['class']}</span> }} from <span class="vp-str">'{p['pkg']}'</span>;

compileUiExtensions({{
  outputPath: path.join(__dirname, <span class="vp-str">'admin-ui'</span>),
  extensions: [<span class="vp-key">{p['class']}</span>.uiExtensions],
}});'''

    short_id = p['slug']
    pkg = p['pkg']
    pkg_short = pkg.split('/')[-1]
    pricing = p.get('pricing', CURRENCIES)
    price_mo_gbp = pricing['GBP']['monthly']
    price_lt_gbp = pricing['GBP']['lifetime']
    # Annual: the licence server's buy-page prices (see annual_prices()).
    annual = annual_prices(p['slug'], pricing)
    if not has_full_annual(annual):
        annual = {}
    # Every plugin page carries an override: real prices for purchasable
    # currencies, estimates only for anything without a Stripe amount. The
    # Product offers are written from the same table.
    price_table = display_price_table(price_mo_gbp, price_lt_gbp, p.get('pricing'), annual)
    pricing_override_js = ('<script>window.HULO_PRICES_OVERRIDE = '
        + json.dumps(price_table) + ';</script>')
    def buy_link(plan: str, text: str) -> str:
        return f'<a class="underline underline-offset-2" href="{BUY_BASE}/{pkg_short}?plan={plan}">{text}<span class="sr-only"> licence for {html.escape(p["title"])}</span></a>'
    plans_text = (buy_link('monthly', 'monthly') + (', ' + buy_link('annual', 'annual') + ' (two months free)' if annual else '')
                  + ' or ' + buy_link('lifetime', 'lifetime'))
    needs_migration = p['slug'] in NEEDS_MIGRATION
    third = THIRD_PARTY.get(p['slug'], '')
    faqs = [
        ('How do I get a licence key?',
         f'Buy one on the web with Stripe Checkout: {plans_text}. You\'ll receive the JWT key by email. Paste it into the plugin\'s admin settings (Activate) — no redeploy — or set it as <code class="font-mono text-sm bg-ink-100 px-1 py-0.5 rounded">{env_var_name}</code> in your <code class="font-mono text-sm bg-ink-100 px-1 py-0.5 rounded">.env</code> if you prefer config-as-code; the env key wins when both are present.'),
        ('Does it work without a key?',
         'Yes. Every install runs with <strong>all premium features on for its first 14 days</strong> — no card, no licence key, nothing to configure — so you can judge it on your real traffic. After that it keeps working in the free tier. To keep them, click <strong>Subscribe</strong> on the plugin\'s admin page: the first charge is taken when the 14 days end (or 49 hours after checkout, if that is later), you can cancel any time before then, and the licence installs itself.'),
        ('Which databases are supported?',
         'MySQL 8, MariaDB and PostgreSQL. The current release passes its full end-to-end suite on MySQL 8.4, MariaDB 12 and PostgreSQL 17, both as a fresh install and as an upgrade from earlier releases. The plugin follows your Vendure <code class="font-mono text-sm bg-ink-100 px-1 py-0.5 rounded">dbConnectionOptions</code> automatically — there is nothing to configure.'),
        ('How do updates work?',
         f'With a licence key, or during the 14-day evaluation, the plugin asks our licence server daily whether a newer version or a security fix is out. When one is, the admin dashboard shows an update banner (and a security banner naming the advisory) with a What\'s-new link to the <a class="underline underline-offset-2" href="/vendure-plugins/{p["slug"]}/changelog/">changelog</a> and an "Update now" button that installs the registry-verified release via your own package manager and gracefully restarts under your process supervisor. Prefer manual control? Copy the install command instead, or set <code class="font-mono text-sm bg-ink-100 px-1 py-0.5 rounded">HULO_SELF_UPDATE=off</code>. Without a key the notices are off, but the package stays on the public npm registry and its source on GitHub: install or build any version yourself.'),
        # Owner sign-off: privacy copy (the same facts as the index FAQ
        # "Do the plugins call home?" and THIRD_PARTY).
        ('Where is data stored?',
         'In your Vendure database: the plugin keeps its data in its own tables there'
         + (' (added with a migration).' if needs_migration and p['slug'] not in ('payments', 'checkout-guard') else ', created on boot.')
         + ' Hulo Global never receives your customer data: the plugin sends our licence server only the licence check-ins and usage counts described under '
         + '<a class="underline underline-offset-2" href="/vendure-plugins/#call-home">“Do the plugins call home?”</a>.'
         + (' ' + html.escape(third) if third else '')),
        ('Will it survive a Vendure upgrade?',
         f'It supports Vendure <code class="font-mono text-sm bg-ink-100 px-1 py-0.5 rounded">{html.escape(vendure_peer_range(p["pkg"]) or ">=3.5.0 <4.0.0")}</code> (its peer dependency)'
         + (f', and current releases are built and tested against Vendure {html.escape(VERIFIED_VENDURE)} before they are published' if VERIFIED_VENDURE else '')
         + '. A boot-time compatibility check emits a non-fatal warning if <code class="font-mono text-sm bg-ink-100 px-1 py-0.5 rounded">@vendure/core</code> is outside that range, so upgrades to a future 3.x are safe to try. The 4.0 line will be tested and re-declared once its changelog lands.'),
    ]
    faq_html = '\n'.join(f'<details><summary>{html.escape(q)}</summary><p>{a}</p></details>' for q, a in faqs)

    # Proof strip under the tagline: real numbers only.
    proof_items = []
    dl = npm_downloads_last_month(p['pkg'])
    ytd = npm_downloads_this_year(p['pkg'])
    if dl:
        proof_items.append(f'<a href="https://www.npmjs.com/package/{p["pkg"]}" class="vp-proof-item">{dl:,} npm downloads last month</a>')
    if ytd:
        proof_items.append(f'<a href="https://npm-stat.com/charts.html?package={p["pkg"]}" class="vp-proof-item">{ytd:,} downloads in {__import__("datetime").date.today().year}</a>')
    if p['slug'] in VENDURE_DIRECTORY_LISTED:
        proof_items.append('<a href="https://docs.vendure.io/plugins" class="vp-proof-item">Listed in the Vendure plugin directory</a>')
    elif p['slug'] in VENDURE_DIRECTORY_SUBMITTED:
        proof_items.append('<span class="vp-proof-item">Submitted to the Vendure plugin directory</span>')
    peer = range_text(vendure_peer_range(p['pkg']))
    if peer:
        proof_items.append(f'<span class="vp-proof-item">Vendure {html.escape(peer)}'
                           + (f', verified on {html.escape(VERIFIED_VENDURE)}' if VERIFIED_VENDURE else '') + '</span>')
    proof_items.append('<span class="vp-proof-item">MySQL 8 · MariaDB · PostgreSQL</span>')
    repo = public_repo(p['pkg'])
    proof_items.append(f'<a href="{repo}" class="vp-proof-item">AGPL-3.0 source + paid licence key</a>' if repo
                       else '<span class="vp-proof-item">AGPL-3.0 + paid licence key</span>')
    proof_html = '<div class="mt-6 flex flex-wrap gap-x-5 gap-y-2 text-sm text-ink-600">' + ''.join(proof_items) + '</div>'

    tiers = TIERS.get(p['slug'])
    tiers_html = ''
    if tiers:
        free_li = ''.join(f'<li>{html.escape(t)}</li>' for t in tiers[0])
        paid_li = ''.join(f'<li>{html.escape(t)}</li>' for t in tiers[1])
        tiers_html = f'''
<section class="vp-section bg-white pf-vd" id="tiers">
<div class="container-page max-w-3xl">
<p class="text-sm font-semibold uppercase tracking-wider text-accent-600">Free tier vs licensed</p>
<h2 class="mt-3 text-3xl md:text-4xl font-bold tracking-tight text-ink-900">Try the whole thing, keep the core for free.</h2>
<p class="mt-4 text-ink-600">Every new install has every feature on for its first 14 days, with no card and no key. After that the free tier keeps working indefinitely, and a licence keeps the licensed features on. If a licence lapses, the licensed features stop and nothing is deleted.</p>
<div class="mt-8 grid gap-6 md:grid-cols-2" data-tabs data-tabs-label="Free tier or licensed">
<div class="rounded-lg border border-ink-200 bg-white p-6" data-tab="Free tier" id="tiers-free"><p class="text-xs font-semibold uppercase tracking-wider text-ink-500">Free tier (after the 14 days)</p><ul class="vp-tier-list mt-3">{free_li}</ul></div>
<div class="rounded-lg border border-accent-300 bg-accent-50 p-6" data-tab="First 14 days + licensed" id="tiers-licensed"><p class="text-xs font-semibold uppercase tracking-wider text-accent-700">First 14 days + licensed</p><ul class="vp-tier-list mt-3">{paid_li}</ul><a href="{BUY_BASE}/{pkg_short}?plan=monthly" class="btn btn-primary mt-5">Start 14-day free trial →</a></div>
</div>
</div>
</section>
'''
    step_count = 'Four' if needs_migration else 'Three'
    mig_html, _, mig_name = migration_text(p)
    migration_step = f'''
<div class="vp-step mt-10">
<h3 class="text-xl font-semibold text-ink-900 flex items-center">Run the migration</h3>
<p class="mt-2 text-ink-600">{mig_html}</p>
{code_block(f"yarn migration:generate {mig_name}{chr(10)}yarn migration:run", 'migration commands', 'vp-code', 'mt-3', tag='div')}
</div>''' if needs_migration else '''
<div class="mt-10 rounded-lg border border-ink-200 bg-white p-4 text-sm text-ink-700"><strong>No migration to run.</strong> The plugin creates its tables on first boot and upgrades them in place on later versions.</div>'''

    def pm_tabs(cls: str, wrap: str = '') -> str:
        """npm / yarn / pnpm, one command each (the choice is remembered)."""
        rows = [('npm', f'npm install {pkg}'), ('yarn', f'yarn add {pkg}'), ('pnpm', f'pnpm add {pkg}')]
        return ''.join(f'<div data-tab="{pm}"><p class="hu-tab-h">{pm}</p>{code_block(cmd, pm + " command", cls, wrap, tag="pre" if cls == "hu-code" else "div")}</div>'
                       for pm, cmd in rows)

    install_box = f'''<div class="pf-install hu-install" data-tabs data-tabs-group="pm" data-tabs-label="Install commands">
<p class="hu-install-lead"><strong>Install on Vendure:</strong> add the package with npm, yarn or pnpm, then register <code>{p['class']}</code> in <code>vendure-config.ts</code>. <a href="#install" class="underline underline-offset-4">All steps</a></p>
{pm_tabs('hu-code')}
<div data-tab="Config" data-tab-nopersist><p class="hu-tab-h">Register it in vendure-config.ts</p>{code_block(config_block, 'vendure-config.ts snippet')}</div>
</div>'''

    rels = p.get('releases', [])
    notes = release_notes(rels, f"{p['title']} for Vendure", f"/vendure-plugins/{p['slug']}/changelog/")
    whats_new_html = f'''
<section id="whats-new" class="vp-section bg-white pf-vd">
<div class="container-page max-w-3xl">
<p class="text-sm font-semibold uppercase tracking-wider text-accent-600">Changelog</p>
<h2 class="mt-3 text-3xl md:text-4xl font-bold tracking-tight text-ink-900">What's new.</h2>
{notes}
</div>
</section>
''' if notes else ''
    version_href = '#whats-new' if notes else f"/vendure-plugins/{p['slug']}/changelog/"
    nav = [('overview', 'Overview'), ('features', 'Features'), ('pricing', 'Pricing'), ('install', 'Install'), ('faq', 'FAQ')]
    if notes:
        nav.append(('whats-new', "What's new"))

    periods = ['monthly', 'lifetime'] + (['annual'] if annual else [])
    annual_plan = f'''
<div class="hu-plan" data-plan="annual" data-plan-unit="a year after the 14 free days">
<p class="text-xs uppercase tracking-wider text-accent-600 font-semibold">Annual · 14-day free trial</p>
<p class="vp-price-num mt-2"><span class="vp-trial-num">14</span><small>days free</small></p>
<p class="hu-plan-then">Then <strong class="hu-plan-price"><span data-annual-price data-plan-price>{html.escape(annual['GBP'])}</span>/year</strong></p>
<p class="mt-1 text-sm text-ink-700">{TRIAL_TEXT} Annual billing gets two months free.</p>
<a href="{BUY_BASE}/{pkg_short}?plan=annual" class="btn btn-secondary w-full mt-5" style="text-align:center">Start 14-day free trial<span class="sr-only">, annual plan</span> →</a>
<p class="vp-tiny-note">One trial per customer.</p>
</div>''' if annual else ''

    trail = [('Vendure plugins', '/vendure-plugins/'), (p['title'], None)]
    body = f'''
<section class="vp-hero pf-vd" id="overview">
<div class="container-page relative page-y">
{crumbs(trail)}
<div class="flex items-center gap-4 flex-wrap" style="margin-bottom:20px">
<img class="vp-plugin-logo" style="margin-bottom:0" src="/vendure-plugins/logos/{p['slug']}.svg" alt="" width="56" height="56">
<span class="pf-badge">For Vendure</span>
</div>
<h1 class="max-w-3xl text-4xl sm:text-5xl md:text-6xl font-bold tracking-tight text-ink-900 leading-[1.04]">{html.escape(p['title'])} for Vendure</h1>
<p class="mt-6 max-w-2xl text-lg md:text-xl text-ink-600 leading-relaxed">{_md_inline(p['tagline'])}</p>
{proof_html}
<div class="mt-8 flex flex-wrap items-center gap-3">
<a href="{BUY_BASE}/{pkg_short}?plan=monthly" class="btn btn-primary">Start 14-day free trial →</a>
<a href="{BUY_BASE}/{pkg_short}?plan=lifetime" class="btn btn-secondary">Buy lifetime</a>
<a href="#install" class="btn btn-secondary">Install</a>
<a href="/vendure-plugins/{short_id}/docs/" class="btn btn-secondary">Read the manual</a>
<a href="{version_href}" class="hu-ver-link hu-ver-hero">What's new<span class="sr-only">, version</span> <span class="hu-ver" data-hulo-pkg="{html.escape(p['pkg'])}" data-hulo-version-prefix="v">v{p['version']}</span></a>
</div>
{install_box}
</div>
</section>
{section_nav(nav, 'vd')}
<section class="vp-section bg-white" id="features">
<div class="container-page">
<div class="vp-grid-2">
<div>
<p class="text-sm font-semibold uppercase tracking-wider text-accent-600">What it does</p>
<h2 class="mt-3 text-3xl md:text-4xl font-bold tracking-tight text-ink-900">Built for production from day one.</h2>
<p class="mt-5 text-lg text-ink-700 leading-relaxed">{_md_inline(p['description'])}</p>
<div class="mt-10">
{feats_html}
</div>
</div>
{pricing_override_js}
<aside class="vp-pricing-aside pf-vd" id="pricing" aria-labelledby="pricing-title">
<h2 class="sr-only" id="pricing-title">Pricing</h2>
<div class="vp-price-card featured hu-plans" data-period>
{period_switch(periods)}
<div class="hu-plan" data-plan="monthly" data-plan-unit="a month after the 14 free days">
<p class="text-xs uppercase tracking-wider text-accent-600 font-semibold">Monthly · 14-day free trial</p>
<p class="vp-price-num mt-2"><span class="vp-trial-num">14</span><small>days free</small></p>
<p class="hu-plan-then">Then <strong class="hu-plan-price"><span data-monthly-price data-plan-price>{price_mo_gbp}</span>/month</strong></p>
<p class="mt-1 text-sm text-ink-700">{TRIAL_TEXT}</p>
<a href="{BUY_BASE}/{pkg_short}?plan=monthly" class="btn btn-secondary w-full mt-5" style="text-align:center">Start 14-day free trial<span class="sr-only">, monthly plan</span> →</a>
<p class="vp-tiny-note">One trial per customer.</p>
</div>{annual_plan}
<div class="hu-plan" data-plan="lifetime" data-plan-unit="one-off">
<p class="text-xs uppercase tracking-wider text-accent-600 font-semibold">Lifetime · Best value</p>
<p class="vp-price-num mt-2" data-lifetime-price data-plan-price>{price_lt_gbp}</p>
<p class="mt-2 text-sm text-ink-600">One payment for one installation (one Vendure deployment). Never expires; free updates for the lifetime of the plugin.</p>
<a href="{BUY_BASE}/{pkg_short}?plan=lifetime" class="btn btn-primary w-full mt-5" style="text-align:center">Buy lifetime →</a>
</div>
</div>
<p data-approx-note style="display:none" class="mt-3 text-xs text-ink-500">Prices marked ≈ are estimates — you'll be billed in £ GBP and your bank converts at its own rate.</p>
<p class="mt-4 text-xs text-ink-500 leading-relaxed">Payments processed by Stripe. VAT applied where applicable. 30-day refund on lifetime licences if it doesn't fit your stack. One licence covers one installation: one Vendure deployment (one hostname). By proceeding you accept our <a href="/legal/terms/" class="underline">Terms</a> and <a href="/legal/privacy/" class="underline">Privacy Policy</a>.</p>
</aside>
</div>
</div>
</section>

<section id="install" class="vp-section bg-ink-50 pf-vd">
<div class="container-page max-w-3xl" style="counter-reset: step;">
<p class="text-sm font-semibold uppercase tracking-wider text-accent-600">Install</p>
<h2 class="mt-3 text-3xl md:text-4xl font-bold tracking-tight text-ink-900">{step_count} steps, five minutes.</h2>
<div class="vp-step mt-10">
<h3 class="text-xl font-semibold text-ink-900 flex items-center">Add the package</h3>
<p class="mt-2 text-ink-600">Or run the one-line installer that does steps 1–3 for you:</p>
{code_block(f'curl -sSL https://huloglobal.com/vendure-plugins/{short_id}/install.sh | bash', 'installer command', 'vp-code', 'mt-3', tag='div')}
<p class="mt-3 text-sm text-ink-500">Prefer to do it by hand?</p>
<div class="hu-tabs mt-2" data-tabs data-tabs-group="pm" data-tabs-label="Package manager">
{pm_tabs('vp-code')}
</div>
</div>

<div class="vp-step mt-10">
<h3 class="text-xl font-semibold text-ink-900 flex items-center">Register it</h3>
<p class="mt-2 text-ink-600">In your <code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">vendure-config.ts</code>:</p>
{code_block(config_block, 'vendure-config.ts snippet', 'vp-code', 'mt-3', tag='div')}
</div>

<div class="vp-step mt-10">
<h3 class="text-xl font-semibold text-ink-900 flex items-center">Compile the admin UI</h3>
<p class="mt-2 text-ink-600">Add the extension to your <code class="font-mono text-sm bg-white px-1.5 py-0.5 rounded border border-ink-200">compileUiExtensions</code> call so the plugin's page appears in the admin:</p>
{code_block(compile_block, 'compile-admin-ui.ts snippet', 'vp-code', 'mt-3', tag='div')}
</div>
{migration_step}

<div class="mt-10 rounded-lg border border-ink-200 bg-white p-6">
<p class="text-sm text-ink-700"><strong>That's it.</strong> Restart Vendure and the plugin's page is in the admin with <strong>every feature on for 14 days</strong> — no card, no key. To keep it all on afterwards, open the page and click <strong>Subscribe</strong> (first charge when the 14 days end) — the key installs itself, no <code class="font-mono text-sm bg-ink-100 px-1 py-0.5 rounded">.env</code> edit, no redeploy.</p>
</div>
</div>
</section>

{tiers_html}
<section class="vp-section bg-white" id="endpoints">
<div class="container-page max-w-3xl">
<p class="text-sm font-semibold uppercase tracking-wider text-accent-600">HTTP endpoints</p>
<h2 class="mt-3 text-3xl md:text-4xl font-bold tracking-tight text-ink-900">Every route exposed.</h2>
<div class="mt-8 rounded-lg border border-ink-100 bg-white table-wrap" role="region" aria-label="HTTP endpoints" tabindex="0">
<div style="min-width:560px;padding:6px 12px">
{endpoints_html}
</div>
</div>
</div>
</section>

<section class="vp-section bg-ink-50" id="faq">
<div class="container-page max-w-3xl">
<p class="text-sm font-semibold uppercase tracking-wider text-accent-600">FAQ</p>
<h2 class="mt-3 text-3xl md:text-4xl font-bold tracking-tight text-ink-900 mb-8">Common questions.</h2>
{EXPAND_BAR}<div class="vp-faq">{faq_html}</div>
</div>
</section>
{whats_new_html}
<section class="vp-section bg-white border-t border-ink-100">
<div class="container-page max-w-2xl text-center">
<h2 class="text-3xl md:text-4xl font-bold tracking-tight text-ink-900">Ready to ship?</h2>
<p class="mt-5 text-lg text-ink-600 leading-relaxed">Install in five minutes, run the trial on real traffic, keep it if it earns its place.</p>
<div class="mt-8 flex flex-wrap items-center justify-center gap-3">
<a href="{BUY_BASE}/{pkg_short}?plan=monthly" class="btn btn-primary">Start 14-day free trial →</a>
<a href="{BUY_BASE}/{pkg_short}?plan=lifetime" class="btn btn-secondary">Buy lifetime</a>
<a href="mailto:hello@huloglobal.com?subject=Vendure%20plugin%20enquiry" class="btn btn-secondary">Email us</a>
</div>
</div>
</section>
'''
    canonical = f"https://huloglobal.com/vendure-plugins/{p['slug']}/"
    # A tagline longer than a search snippet has a short form for the meta
    # description (seo_description, taken from the tagline).
    description = p.get('seo_description') or p['tagline']
    # Product: the plans exactly as the price card shows them, in each
    # currency the picker can show (plan_offers()).
    offers = plan_offers(price_table, [('monthly', 'Monthly subscription'), ('annual', 'Annual subscription'),
                                       ('lifetime', 'Lifetime licence')], f'{BUY_BASE}/{pkg_short}')
    product = product_jsonld(f"{p['title']} for Vendure", plain_text(description), canonical, offers)
    return header(f"{p['title']} — Vendure plugin by Hulo Global", canonical, description, secnav=True,
                  crumbs=trail, jsonld=[product]) + platform_band('vd', p['slug'], p['title'], edition_title('wp', p['slug'], p['title'])) + body + FOOTER


CHANGELOG_STYLE = """
<style>
/* Changelog — self-contained styles so nothing inherits the plugin-card
   flex/grid list treatment (which splits <strong> lead-ins into columns). */
.cl-wrap { max-width: 50rem; margin: 0 auto; }
.cl-rail { position: relative; padding-left: 1.75rem; }
.cl-rail::before { content: ""; position: absolute; left: 8px; top: 10px; bottom: 10px;
  width: 2px; background: linear-gradient(to bottom, #e2e8f0, #f1f5f9); border-radius: 1px; }
.cl-release { position: relative; background: #ffffff; border: 1px solid #e2e8f0;
  border-radius: 14px; padding: 1.6rem 1.9rem 1.7rem; margin-bottom: 1.4rem;
  box-shadow: 0 1px 3px rgba(15,20,25,.04); }
.cl-release::before { content: ""; position: absolute; left: -1.75rem; top: 1.9rem;
  width: 12px; height: 12px; margin-left: 3px; border-radius: 50%;
  background: var(--pf-vd, #0f766e); border: 2.5px solid #fff; box-shadow: 0 0 0 2px #e2e8f0; }
.cl-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: .35rem .8rem; }
.cl-version { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 1.35rem; font-weight: 700; color: #0f1419; letter-spacing: -.01em; }
.cl-date { font-size: .875rem; color: #64748b; }
.cl-latest { font-size: .7rem; font-weight: 700; text-transform: uppercase; letter-spacing: .06em;
  color: #b45309; background: #fef3c7; border: 1px solid #fde68a;
  padding: .18rem .55rem; border-radius: 999px; }
.cl-badge { display: inline-block; font-size: .7rem; font-weight: 700; text-transform: uppercase;
  letter-spacing: .07em; padding: .22rem .6rem; border-radius: 999px; margin: 1.1rem 0 .1rem; }
/* Kind modifiers are is-*: a bare "fixed" is Tailwind's position: fixed. */
.cl-badge.is-added      { color: #15803d; background: #f0fdf4; border: 1px solid #bbf7d0; }
.cl-badge.is-changed    { color: #b45309; background: #fffbeb; border: 1px solid #fde68a; }
.cl-badge.is-fixed      { color: #1d4ed8; background: #eff6ff; border: 1px solid #bfdbfe; }
.cl-badge.is-security   { color: #b91c1c; background: #fef2f2; border: 1px solid #fecaca; }
.cl-badge.is-removed, .cl-badge.is-deprecated, .cl-badge.is-other
                        { color: #475569; background: #f8fafc; border: 1px solid #e2e8f0; }
.cl-list { margin: .55rem 0 0; padding: 0; list-style: none; }
.cl-list li { display: block; position: relative; padding-left: 1.15rem;
  margin: .55rem 0; color: #334155; font-size: .975rem; line-height: 1.7; }
.cl-list li::before { content: ""; position: absolute; left: 0; top: .68em;
  width: 6px; height: 6px; border-radius: 50%; background: #cbd5e1; }
.cl-list li strong { color: #0f1419; font-weight: 650; }
.cl-intro { margin: .9rem 0 0; color: #334155; font-size: .975rem; line-height: 1.7; }
.cl-intro code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: .85em;
  background: #f1f5f9; border: 1px solid #e2e8f0; padding: .08em .35em; border-radius: 5px; }
.cl-list li .hu-tag { margin-right: .2rem; vertical-align: .08em; }
.cl-head .hu-pill { align-self: center; }
.cl-list li code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: .85em; background: #f1f5f9; border: 1px solid #e2e8f0;
  padding: .08em .35em; border-radius: 5px; overflow-wrap: anywhere; }
@media (max-width: 640px) {
  .cl-rail { padding-left: 0; }
  .cl-rail::before, .cl-release::before { display: none; }
  .cl-release { padding: 1.2rem 1.1rem 1.3rem; }
}
</style>
"""

MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
          'August', 'September', 'October', 'November', 'December']


def pretty_date(iso: str) -> str:
    m = _re.match(r'(\d{4})-(\d{2})-(\d{2})', iso)
    if not m:
        return iso
    return f"{int(m.group(3))} {MONTHS[int(m.group(2)) - 1]} {m.group(1)}"


def changelog_page(p):
    rels = p.get('releases', [])
    latest = rels[0] if rels else None
    rel_html = []
    for idx, r in enumerate(rels):
        secs = []
        for g in r['groups']:
            secs.append(
                f'<div data-grp><span class="cl-badge is-{g["cls"]}">{html.escape(g["label"])}</span>'
                f'{group_html(g, "cl-list", tag_each=False)}</div>')
        intro = ''.join(f'<p class="cl-intro" data-cl-intro>{t}</p>' for t in r['intro'])
        latest_chip = '<span class="cl-latest">Latest</span>' if idx == 0 else ''
        rel_html.append(f"""
<article class="cl-release" id="v{html.escape(r['version'])}" data-rel>
  <div class="cl-head">
    <h2 class="cl-version">v{html.escape(r['version'])}</h2>
    <span class="cl-date"><time datetime="{html.escape(r['date'])}">{html.escape(pretty_date(r['date']))}</time></span>
    {new_pill(r['date'])}{latest_chip}
  </div>
  {intro}{''.join(secs)}
</article>""")
    latest_line = (
        f"Latest release: <span class='font-mono'>v{html.escape(latest['version'])}</span> — {html.escape(pretty_date(latest['date']))}."
        if latest else 'No releases published yet.')
    trail = [('Vendure plugins', '/vendure-plugins/'), (p['title'], f"/vendure-plugins/{p['slug']}/"), ('Changelog', None)]
    body = f'''
<section class="vp-hero pf-vd">
<div class="container-page relative page-y">
{crumbs(trail)}
<span class="pf-badge">For Vendure</span>
<h1 class="mt-4 max-w-3xl text-4xl sm:text-5xl font-bold tracking-tight text-ink-900 leading-[1.04]">{html.escape(p['title'])} for Vendure: changelog</h1>
<p class="mt-4 max-w-2xl text-lg text-ink-600 leading-relaxed">Release notes for <code class="font-mono text-base">{html.escape(p['pkg'])}</code>. {latest_line}</p>
<div class="mt-6 flex flex-wrap items-center gap-3">
<a href="/vendure-plugins/{p['slug']}/" class="btn btn-secondary">Plugin page</a>
<a href="/vendure-plugins/{p['slug']}/docs/" class="btn btn-secondary">Manual</a>
</div>
</div>
</section>
<section class="vp-section pf-vd" style="background:#f8fafc">
<div class="container-page" data-changelog>
{kind_filter(rels, 'cl', 'cl-tools')}
<div class="cl-wrap"><div class="cl-rail">
{''.join(rel_html)}
</div></div>
</div>
</section>
'''
    return header(f"Changelog — {p['title']} — Hulo Global",
                  f"https://huloglobal.com/vendure-plugins/{p['slug']}/changelog/",
                  f"Release history and version notes for {p['pkg']}.", crumbs=trail) + CHANGELOG_STYLE + platform_band('vd', p['slug'], p['title'], edition_title('wp', p['slug'], p['title'])) + body + FOOTER


INSTALL_SH = '''#!/usr/bin/env bash
# {title} — installer
# Run this from the root of your Vendure project (where vendure-config.ts lives).

set -euo pipefail

PKG="{pkg}"
CLASS="{class_name}"
ENV_VAR="{env_var}"

cd "$(dirname "$(pwd)/vendure-config.ts")" 2>/dev/null || true
if [[ ! -f "src/vendure-config.ts" && ! -f "vendure-config.ts" ]]; then
  echo "✗ Couldn't find vendure-config.ts in $(pwd). Run from your Vendure project root." >&2
  exit 1
fi
CONFIG=$( [[ -f "src/vendure-config.ts" ]] && echo "src/vendure-config.ts" || echo "vendure-config.ts" )

echo "→ Installing $PKG"
if [[ -f "yarn.lock" ]]; then
  yarn add "$PKG"
elif [[ -f "pnpm-lock.yaml" ]]; then
  pnpm add "$PKG"
else
  npm install "$PKG"
fi

if ! grep -q "$PKG" "$CONFIG"; then
  echo
  echo "→ Add the following to $CONFIG:"
  echo
  cat <<EOF
import {{ $CLASS }} from '$PKG';

// inside your VendureConfig.plugins[]:
$CLASS.init({{
  publicBaseUrl: process.env.VENDURE_PUBLIC_URL || 'http://localhost:3000',
  licenceKey: process.env.$ENV_VAR,
}}),
EOF
  echo
  echo "→ Then add the UI extension to your compile-admin-ui.ts (if you have one):"
  echo "  extensions: [..., $CLASS.uiExtensions]"
else
  echo "✓ $PKG already referenced in $CONFIG"
fi

echo
if [[ "{needs_migration}" == "1" ]]; then
  echo "→ Generate + run the migration ({migration_why}):"
  echo "  yarn migration:generate {migration_name}"
  echo "  yarn migration:run"
else
  echo "→ No migration needed: tables are created on first boot."
fi
echo
echo "→ Set your licence key:"
echo "  echo '$ENV_VAR=...' >> .env"
echo
echo "✓ Done. Restart Vendure to pick up the plugin."
echo "  Buy a key:  {buy_base}/{pkg_short}"
echo "  Manual:     https://huloglobal.com/vendure-plugins/{slug}/docs/"
'''


def install_sh(p):
    return INSTALL_SH.format(
        title=p['title'],
        pkg=p['pkg'],
        class_name=p['class'],
        env_var='HULO_LICENCE_KEY_' + p['slug'].upper().replace('-', '_'),
        buy_base=BUY_BASE,
        pkg_short=p['pkg'].split('/')[-1],
        slug=p['slug'],
        needs_migration='1' if p['slug'] in NEEDS_MIGRATION else '0',
        migration_why=migration_text(p)[1],
        migration_name=migration_text(p)[2],
    )



ROADMAP_STYLE = """
<style>
.rm-hero { text-align:center; max-width:720px; margin:0 auto 8px; }
.rm-grid { display:grid; grid-template-columns:1fr 1fr; gap:32px; align-items:start; }
@media (max-width:900px){ .rm-grid{ grid-template-columns:1fr; } }
.rm-form-card { border:1px solid var(--color-ink-100,#e2e8f0); border-radius:18px; padding:28px; background:#fff; box-shadow:0 1px 3px rgba(15,23,42,.05); position:sticky; top:96px; }
.rm-field { margin-bottom:16px; }
.rm-field label { display:block; font-size:13px; font-weight:700; color:var(--color-ink-800,#1e293b); margin-bottom:6px; }
.rm-field input, .rm-field select, .rm-field textarea { width:100%; padding:10px 12px; border:1px solid var(--color-ink-200,#cbd5e1); border-radius:10px; font-size:14px; font-family:inherit; color:var(--color-ink-900,#0f172a); background:#fff; }
.rm-field textarea { min-height:120px; resize:vertical; }
.rm-field input:focus, .rm-field select:focus, .rm-field textarea:focus { outline:none; border-color:var(--color-accent-500,#f59e0b); box-shadow:0 0 0 3px rgba(245,158,11,.2); }
.rm-msg { margin-top:12px; font-size:14px; padding:10px 12px; border-radius:10px; display:none; }
.rm-msg.ok { display:block; background:#dcfce7; color:#166534; }
.rm-msg.err { display:block; background:#fee2e2; color:#991b1b; }
.rm-cols { display:grid; grid-template-columns:repeat(auto-fit,minmax(230px,1fr)); gap:16px; }
.rm-col h3 { font-size:12px; font-weight:800; text-transform:uppercase; letter-spacing:.06em; color:var(--color-ink-500,#64748b); margin:0 0 12px; display:flex; align-items:center; gap:8px; }
.rm-dot { width:9px; height:9px; border-radius:999px; display:inline-block; }
.rm-dot.considering{background:#eab308;} .rm-dot.planned{background:#0ea5e9;} .rm-dot.in_progress{background:#f97316;} .rm-dot.shipped{background:#22c55e;}
.rm-item { border:1px solid var(--color-ink-100,#e2e8f0); border-radius:14px; padding:14px 16px; background:#fff; margin-bottom:12px; box-shadow:0 1px 2px rgba(15,23,42,.04); }
.rm-item-plugin { font-size:11px; font-weight:700; color:#334155; background:#f1f5f9; padding:2px 8px; border-radius:6px; display:inline-block; margin-bottom:8px; }
.rm-item h4 { font-size:14px; font-weight:700; color:var(--color-ink-900,#0f172a); margin:0 0 6px; line-height:1.35; }
.rm-item p { font-size:13px; color:var(--color-ink-600,#475569); margin:0 0 8px; line-height:1.5; }
.rm-item .rm-resp { font-size:12.5px; color:#166534; background:#f0fdf4; border-left:3px solid #22c55e; padding:6px 10px; border-radius:6px; margin:8px 0 0; }
.rm-vote { display:inline-flex; align-items:center; gap:7px; border:1px solid var(--color-ink-200,#cbd5e1); background:#fff; border-radius:999px; padding:5px 14px; font-size:13px; font-weight:700; color:var(--color-ink-700,#334155); cursor:pointer; transition:all .12s; }
.rm-vote:hover:not(:disabled){ border-color:var(--color-accent-500,#f59e0b); color:#b45309; }
.rm-vote:disabled{ cursor:default; opacity:.75; }
.rm-vote.voted{ background:#fff7ed; border-color:#f59e0b; color:#b45309; }
.rm-empty { color:var(--color-ink-500,#5e6670); font-size:13px; }
.rm-loading { color:var(--color-ink-500,#64748b); font-size:14px; padding:20px 0; }
.rm-votes { display:inline-flex; align-items:center; gap:7px; font-size:13px; font-weight:700; color:var(--color-ink-700,#334155); }
.rm-noscript { font-size:14px; color:var(--color-ink-800,#1e293b); background:#fffbeb; border-left:3px solid var(--color-accent-500,#f59e0b); padding:10px 12px; border-radius:8px; margin:0 0 16px; }
/* The form and the votes are sent by the script below. Without scripts the
   form's controls stay disabled (a <noscript> note offers e-mail instead, so
   nothing is ever sent as a plain GET with the address in the URL), the
   "vote" hint is not shown, and the board is the one written into the page
   at build time. */
html:not(.hu-scripts) .rm-needs-js { display:none; }
</style>
"""

# The feature-request API on the ELITE backend: the board, votes and requests.
# Not a licence or payment address, so it stays on elite.charity (the site's
# CSP connect-src allows it).
ROADMAP_API = 'https://elite.charity/feature-requests'
ROADMAP_LABELS = {'considering': 'Considering', 'planned': 'Planned', 'in_progress': 'In progress', 'shipped': 'Shipped'}

ROADMAP_SCRIPT = """
<script>
(function(){
  var API = '""" + ROADMAP_API + """';
  var LABELS = { considering:'Considering', planned:'Planned', in_progress:'In progress', shipped:'Shipped' };
  var voted = {};
  try { voted = JSON.parse(localStorage.getItem('hulo-fr-voted')||'{}'); } catch(e){}

  function el(tag, cls, text){ var e=document.createElement(tag); if(cls)e.className=cls; if(text!=null)e.textContent=text; return e; }

  function renderBoard(data){
    if (!data || !data.statuses || !data.groups) throw new Error('roadmap: unexpected response');
    var cols = document.getElementById('rm-cols');
    cols.innerHTML='';
    (data.statuses||[]).forEach(function(status){
      var items = (data.groups&&data.groups[status])||[];
      var col = el('div','rm-col');
      var h = el('h3'); var dot=el('span','rm-dot '+status); h.appendChild(dot); h.appendChild(document.createTextNode(LABELS[status]+' ('+items.length+')')); col.appendChild(h);
      if(!items.length){ col.appendChild(el('p','rm-empty','Nothing here yet.')); }
      items.forEach(function(it){
        var card = el('div','rm-item');
        card.appendChild(el('span','rm-item-plugin', it.plugin));
        card.appendChild(el('h4', null, it.title));
        if(it.description) card.appendChild(el('p', null, it.description));
        if(it.adminResponse) card.appendChild(el('p','rm-resp', it.adminResponse));
        if(status!=='shipped'){
          var b = el('button','rm-vote'+(voted[it.id]?' voted':''));
          b.type='button';
          b.innerHTML='<span aria-hidden=\"true\">▲</span> <span class=\"rm-vote-n\">'+it.votes+'</span>';
          if(voted[it.id]) b.disabled=true;
          b.addEventListener('click', function(){ vote(it.id, b); });
          card.appendChild(b);
        } else {
          card.appendChild(el('span','rm-vote voted','✓ '+it.votes));
        }
        col.appendChild(card);
      });
      cols.appendChild(col);
    });
  }

  function vote(id, btn){
    btn.disabled=true;
    fetch(API+'/'+id+'/vote',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'}})
      .then(function(r){return r.json();})
      .then(function(j){
        if(j && typeof j.votes==='number'){ var n=btn.querySelector('.rm-vote-n'); if(n)n.textContent=j.votes; }
        btn.classList.add('voted'); voted[id]=1;
        try{ localStorage.setItem('hulo-fr-voted', JSON.stringify(voted)); }catch(e){}
      })
      .catch(function(){ btn.disabled=false; });
  }

  function load(){
    // The live board replaces the one written in at build time (and adds the
    // vote buttons); if it cannot be fetched, that one stays.
    fetch(API+'/roadmap').then(function(r){return r.json();}).then(renderBoard)
      .catch(function(){
        var cols = document.getElementById('rm-cols');
        if (!cols.querySelector('.rm-col')) cols.innerHTML='<p class=\"rm-empty\">Roadmap is temporarily unavailable.</p>';
      });
  }

  var form = document.getElementById('rm-form');
  // The controls are disabled in the HTML (nothing to send without scripts).
  Array.prototype.forEach.call(form.querySelectorAll('[disabled]'), function(c){ c.disabled = false; });
  form.addEventListener('submit', function(ev){
    ev.preventDefault();
    var msg = document.getElementById('rm-msg'); msg.className='rm-msg';
    var btn = form.querySelector('button[type=submit]'); btn.disabled=true;
    var body = new URLSearchParams(new FormData(form)).toString();
    fetch(API,{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:body})
      .then(function(r){return r.json().then(function(j){return {ok:r.ok,j:j};});})
      .then(function(res){
        btn.disabled=false;
        if(res.ok && res.j.ok){ msg.className='rm-msg ok'; msg.textContent=res.j.message||'Thanks! Your idea has been submitted.'; form.reset(); }
        else { msg.className='rm-msg err'; msg.textContent=(res.j&&res.j.message)||'Something went wrong — please try again.'; }
      })
      .catch(function(){ btn.disabled=false; msg.className='rm-msg err'; msg.textContent='Network error — please try again.'; });
  });

  load();
})();
</script>
"""

# The feature-request API (ELITE backend) files a request under its plugin
# only for the slugs it knows, anything else as 'general': the form offers
# exactly those, read from the controller at build time.
FEATURE_REQUEST_TS = Path(_os.environ.get(
    'HULO_FEATURE_REQUEST_TS', '/root/ee.software/src/plugins/ees/api/feature-request.controller.ts'))


def roadmap_plugins() -> list[dict]:
    try:
        src = FEATURE_REQUEST_TS.read_text(encoding='utf-8')
        m = _re.search(r'const PLUGINS\s*=\s*new Set\(\[(.*?)\]\)', src, _re.S)
        known = set(_re.findall(r"'([a-z0-9-]+)'", m.group(1))) if m else None
    except OSError:
        known = None
    if known is None:
        print(f'  WARNING {FEATURE_REQUEST_TS}: plugin list not found, so the roadmap form offers every plugin')
        return list(PLUGINS)
    left_out = [p['title'] for p in PLUGINS if p['slug'] not in known]
    if left_out:
        print(f"  note roadmap: the feature-request API does not take {', '.join(left_out)} yet "
              f"(PLUGINS in {FEATURE_REQUEST_TS.name}), so the form leaves them out")
    return [p for p in PLUGINS if p['slug'] in known]


def roadmap_board() -> str:
    """The public board as it is at build time, written into the page so it
    reads without JavaScript (and for crawlers and link previews); the script
    swaps in the live board, with vote buttons, when the page loads. The same
    markup as the script's renderBoard(). '' (the script alone fills it, as
    before) when the API cannot be reached."""
    import urllib.request
    try:
        req = urllib.request.Request(ROADMAP_API + '/roadmap', headers={'User-Agent': 'huloglobal-site-build',
                                                                         'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=8) as r:
            data = json.load(r)
        statuses, groups = data['statuses'], data['groups']
    except Exception as e:
        print(f'  note roadmap: the board is not written into the page ({e}); the script loads it')
        return ''
    cols = []
    for status in statuses:
        items = groups.get(status) or []
        out = [f'<div class="rm-col"><h3><span class="rm-dot {html.escape(status)}"></span>'
               f'{html.escape(ROADMAP_LABELS.get(status, status))} ({len(items)})</h3>']
        if not items:
            out.append('<p class="rm-empty">Nothing here yet.</p>')
        for it in items:
            card = [f'<div class="rm-item"><span class="rm-item-plugin">{html.escape(str(it.get("plugin", "")))}</span>',
                    f'<h4>{html.escape(str(it.get("title", "")))}</h4>']
            if it.get('description'):
                card.append(f'<p>{html.escape(str(it["description"]))}</p>')
            if it.get('adminResponse'):
                card.append(f'<p class="rm-resp">{html.escape(str(it["adminResponse"]))}</p>')
            n = int(it.get('votes') or 0)
            card.append(f'<span class="rm-vote voted">✓ {n}</span>' if status == 'shipped' else
                        f'<span class="rm-votes"><span aria-hidden="true">▲</span> {n} <span class="sr-only">vote{"" if n == 1 else "s"}</span></span>')
            out.append(''.join(card) + '</div>')
        cols.append(''.join(out) + '</div>')
    return ''.join(cols)


def roadmap_page():
    head = header(
        'Feature roadmap & requests — HULO Vendure plugins',
        'https://huloglobal.com/vendure-plugins/roadmap/',
        'See what we\'re building for the HULO Vendure plugins, vote on what matters to you, and request a feature of your own.',
    )
    board = roadmap_board() or ('<p class="rm-loading rm-needs-js">Loading the roadmap…</p>'
                                '<noscript><p class="rm-empty">The board loads with JavaScript.</p></noscript>')
    body = """
<section class="bg-ink-50">
<div class="container-page page-y">
<div class="rm-hero">
<span class="vp-pill">Roadmap</span>
<h1 class="mt-4 text-4xl md:text-5xl font-bold tracking-tight text-ink-900">Help shape the plugins</h1>
<p class="mt-4 text-lg text-ink-700">Tell us what would make the HULO plugins better for your store. Vote on ideas already on the board, or submit your own — real requests from real stores drive what we build next.</p>
</div>
</div>
</section>

<section class="vp-section bg-white">
<div class="container-page">
<div class="rm-grid">

<div>
<form id="rm-form" class="rm-form-card" novalidate>
<h2 class="text-xl font-bold text-ink-900 mb-1">Request a feature</h2>
<p class="text-sm text-ink-600 mb-5">We read every submission. Add your email if you'd like a reply.</p>
<noscript><p class="rm-noscript">This form is sent with JavaScript, which is off in this browser. Email your idea to <a class="underline underline-offset-2" href="mailto:hello@huloglobal.com?subject=Feature%20request">hello@huloglobal.com</a> instead.</p></noscript>
<div class="rm-field">
<label for="rm-plugin">Which plugin?</label>
<select id="rm-plugin" name="plugin" disabled>
<option value="general">General / a new plugin</option>
""" + ''.join(f'<option value="{p["slug"]}">{html.escape(p["title"])}</option>\n' for p in sorted(roadmap_plugins(), key=lambda p: p['title'])) + """</select>
</div>
<div class="rm-field">
<label for="rm-title">Your idea, in a sentence</label>
<input id="rm-title" name="title" maxlength="160" required placeholder="e.g. Export the audit log as CSV" disabled>
</div>
<div class="rm-field">
<label for="rm-desc">Any detail? <span style="font-weight:500;color:#5e6670">(optional)</span></label>
<textarea id="rm-desc" name="description" maxlength="4000" placeholder="What problem would this solve for you?" disabled></textarea>
</div>
<div class="rm-field">
<label for="rm-email">Email <span style="font-weight:500;color:#5e6670">(optional — for a reply)</span></label>
<input id="rm-email" name="email" type="email" maxlength="255" placeholder="you@store.com" disabled>
</div>
<button type="submit" class="btn btn-primary w-full" style="text-align:center" disabled>Submit idea →</button>
<div id="rm-msg" class="rm-msg" role="status" aria-live="polite"></div>
<p class="text-xs text-ink-500 mt-3">Submissions are reviewed before appearing on the public board.</p>
</form>
</div>

<div>
<h2 class="text-xl font-bold text-ink-900 mb-1">On the board</h2>
<p class="text-sm text-ink-600 mb-5">What we're considering, building and have shipped.<span class="rm-needs-js"> Click ▲ to vote.</span></p>
<div id="rm-cols" class="rm-cols">""" + board + """</div>
</div>

</div>
</div>
</section>
"""
    return head + ROADMAP_STYLE + body + ROADMAP_SCRIPT + FOOTER



def npm_published_versions(pkg: str) -> list[str] | None:
    try:
        out = subprocess.check_output(['npm', 'view', pkg, 'versions', '--json'],
                                      stderr=subprocess.DEVNULL, timeout=10)
        v = json.loads(out.decode() or '[]')
        return [v] if isinstance(v, str) else list(v)
    except Exception:
        return None


def check_changelog_against_npm(pkg: str, logged: list[str], published: str) -> None:
    """Warn (never fail) when CHANGELOG.md and npm disagree: a version on npm,
    up to the published one, with no changelog entry, or an entry for a
    version npm never published. The pages mirror the changelog either way;
    the fix belongs in the package's CHANGELOG.md."""
    on_npm = npm_published_versions(pkg)
    if on_npm is None or not published:
        return
    upto = [v for v in on_npm if _semver(v) <= _semver(published)]
    missing = [v for v in upto if v not in logged]
    extra = [v for v in logged if _semver(v) <= _semver(published) and v not in on_npm]
    if missing:
        print(f"  WARNING {pkg}: published on npm but not in CHANGELOG.md: {', '.join(missing)}")
    if extra:
        print(f"  WARNING {pkg}: in CHANGELOG.md but never published on npm: {', '.join(extra)}")


def main():
    # Refresh the version numbers from npm. Falls back to the hardcoded
    # value when offline so the build always works.
    for p in PLUGINS:
        latest = fetch_npm_version(p['pkg']) or local_pkg_version(p['pkg'])
        if latest:
            if latest != p['version']:
                print(f"  {p['pkg']}: {p['version']} → {latest}")
            p['version'] = latest

    # Release notes, once per plugin: CHANGELOG.md up to the published version.
    for p in PLUGINS:
        raw = parse_changelog(p['pkg'])
        if raw and raw[0]['version'] != p['version']:
            print(f"  WARNING {p['pkg']}: changelog top {raw[0]['version']} != published {p['version']}")
        p['releases'] = published_only(vendure_releases(raw), p['version'], p['pkg'])
        check_changelog_against_npm(p['pkg'], [r['version'] for r in raw], p['version'])

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / 'index.html').write_text(index_page(), encoding='utf-8')
    rm = OUT / 'roadmap'
    rm.mkdir(exist_ok=True)
    (rm / 'index.html').write_text(roadmap_page(), encoding='utf-8')
    # Emit a flat versions map the client-side updater fetches on load —
    # so version chips always show the current npm version even if the
    # HTML itself was baked hours ago.
    versions_map = {p['pkg']: p['version'] for p in PLUGINS}
    versions_map['_generated_at_utc'] = subprocess.check_output(
        ['date', '-u', '+%Y-%m-%dT%H:%M:%SZ']).decode().strip()
    (OUT / 'versions.json').write_text(
        json.dumps(versions_map, indent=2) + '\n', encoding='utf-8')
    for p in PLUGINS:
        d = OUT / p['slug']
        d.mkdir(exist_ok=True)
        (d / 'index.html').write_text(plugin_page(p), encoding='utf-8')
        cl = d / 'changelog'
        cl.mkdir(exist_ok=True)
        (cl / 'index.html').write_text(changelog_page(p), encoding='utf-8')
        sh = d / 'install.sh'
        sh.write_text(install_sh(p), encoding='utf-8')
        sh.chmod(0o755)

    # Mirror the static/vendure-plugins tree into the dist output so
    # `deploy.sh` — which only tar/rsyncs `dist/vendure-plugins` —
    # picks up brand assets like the plugin logos. Deliberately copies
    # every file so future additions (favicons, OG images, etc.) land
    # under the same URL prefix without needing another wiring change.
    import shutil
    src_static = HERE / 'static' / 'vendure-plugins'
    if src_static.is_dir():
        for sub in src_static.iterdir():
            dest = OUT / sub.name
            if sub.is_dir():
                shutil.copytree(sub, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns(*NOT_SERVED))
            else:
                shutil.copy2(sub, dest)

    emit_assets()
    print(f'Wrote {len(PLUGINS) + 1} pages + {len(PLUGINS)} install scripts + versions.json to {OUT}'
          f' (build date {BUILD_DATE.isoformat()} for the "New" release pills)')


if __name__ == '__main__':
    main()
