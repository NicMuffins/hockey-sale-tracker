#!/usr/bin/env python3
"""
monitor.py — Hockey Sale Tracker (GitHub Actions edition)
Runs on GitHub's servers on a daily schedule. No computer required.

Searches all teams whose sale window is active or upcoming.
Only reads/writes teams_data.json when a new find is recorded.
Sends one daily summary email, only on days with new finds (no per-team alerts).
"""

import base64
import json
import os
import re
import smtplib
from datetime import date, datetime
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests

# ── Config ────────────────────────────────────────────────────────────────────
REPO       = 'NicMuffins/hockey-sale-tracker'
BRANCH     = 'main'
ALERT_TO   = 'noknic@gmail.com'
GH_API     = 'https://api.github.com'

GITHUB_TOKEN   = os.environ['GITHUB_TOKEN']
TAVILY_KEY     = os.environ['TAVILY_API_KEY']
GMAIL_USER     = os.environ['GMAIL_USER']
GMAIL_PASS     = os.environ['GMAIL_APP_PASSWORD']

GH_HEADERS = {
    'Authorization':        f'Bearer {GITHUB_TOKEN}',
    'Accept':               'application/vnd.github.v3+json',
    'X-GitHub-Api-Version': '2022-11-28',
}


# ── GitHub helpers ─────────────────────────────────────────────────────────────
def gh_get(path: str) -> tuple[str, str]:
    """Fetch a repo file. Returns (text, sha)."""
    r = requests.get(
        f'{GH_API}/repos/{REPO}/contents/{path}',
        params={'ref': BRANCH},
        headers=GH_HEADERS,
        timeout=15,
    )
    r.raise_for_status()
    d = r.json()
    return base64.b64decode(d['content']).decode(), d['sha']


def gh_put(path: str, text: str, sha: str, message: str) -> str:
    """Commit text to path. Returns new SHA."""
    r = requests.put(
        f'{GH_API}/repos/{REPO}/contents/{path}',
        json={
            'message': message,
            'content': base64.b64encode(text.encode()).decode(),
            'sha':     sha,
            'branch':  BRANCH,
        },
        headers=GH_HEADERS,
        timeout=15,
    )
    r.raise_for_status()
    return r.json()['content']['sha']


# ── Search ─────────────────────────────────────────────────────────────────────
def tavily_search(query: str) -> list[dict]:
    """Run a Tavily web search. Returns list of result dicts."""
    r = requests.post(
        'https://api.tavily.com/search',
        json={
            'api_key':      TAVILY_KEY,
            'query':        query,
            'search_depth': 'basic',
            'max_results':  8,
            'days_back':    30,   # only results from the last 30 days
        },
        timeout=30,
    )
    r.raise_for_status()
    return r.json().get('results', [])


def tavily_search_social(query: str) -> list[dict]:
    """Search X/Twitter and Facebook only. Returns list of result dicts."""
    r = requests.post(
        'https://api.tavily.com/search',
        json={
            'api_key':         TAVILY_KEY,
            'query':           query,
            'search_depth':    'basic',
            'max_results':     5,
            'days_back':       60,
            'include_domains': ['x.com', 'twitter.com', 'facebook.com'],
        },
        timeout=30,
    )
    r.raise_for_status()
    return r.json().get('results', [])


# ── Window status ──────────────────────────────────────────────────────────────
def window_status(pw: dict | None) -> str:
    if not pw:
        return 'active'
    try:
        today  = date.today()
        y      = today.year
        sm, sd = map(int, pw['start'].split('-'))
        em, ed = map(int, pw['end'].split('-'))
        start  = date(y, sm, sd)
        end    = date(y, em, ed)
        if end < start:               # window spans year boundary
            end = date(y + 1, em, ed)
        if today > end:               return 'past'
        if today >= start:            return 'active'
        return 'upcoming' if (start - today).days <= 30 else 'waiting'
    except Exception:
        return 'active'


# ── Result evaluation ──────────────────────────────────────────────────────────
SALE_KEYWORDS = [
    'equipment sale', 'gear sale', 'equipment and clothing sale',
    'pro stock', 'game-used', 'game used', 'used equipment',
    'jersey sale', 'stick sale', 'skate sale', 'annual sale',
    'end of year sale', 'end-of-year sale',
    'end of season sale', 'end-of-season sale',
    'season-end sale', 'clearance sale', 'locker room sale',
    'dressing room sale',
]
SKIP_DOMAINS = [
    'sidelineswap.com', 'ebay.com', 'fanatics.com', 'amazon.com',
    'walmart.com', 'fansedge.com', 'rallyhouse.com', 'sportchek.ca',
    'gameworn.us', 'mitchellandness.com', 'redbubble.com',
    'hockeyworld.com', 'shopncaasports.com', 'shop.nhl.com',
    'picclick.com', 'vividseats.com', 'seatgeek.com', 'ticketmaster.com',
    'vividseat', 'axs.com', 'stubhub.com',
    '.co.uk',     # excludes UK hockey clubs (e.g. Coventry, Whitley)
    '.org.uk',
]
SURPLUS_DOMAINS  = ['dispo.umich.edu', 'msusurplusstore.com']
# Teams whose searches target a surplus store. Anything found for them on another
# site must be about hockey AND name the school.
SURPLUS_TEAMS    = {
    'michigan':       re.compile(r'\b(?:university of michigan|umich\w*|wolverines?)\b', re.I),
    'michigan-state': re.compile(r'\b(?:michigan state|msu|spartans?)\b', re.I),
}
# Surplus sites sell everything, so look for actual hockey gear: a hockey word
# followed closely by a gear word ("Hockey Jersey", "Bauer Vapor Hockey Skates").
# Whole words only: a plain "ice" check also matches "price".
HOCKEY_GEAR_RE = re.compile(
    r'(?<!field )\b(?:hockey|goalie|bauer|ccm)\b(?:\s+[\w/"+()]+){0,4}?\s+\(?'
    r'(?:jerseys?|sticks?|skates?|helmets?|gloves?|pants?|shells?|socks?|bags?|'
    r'cages?|masks?|tape|laces|pucks?|pads?|girdles?|blades?|gear|equipment)\b',
    re.IGNORECASE,
)


def has_hockey_gear(text: str) -> bool:
    return bool(HOCKEY_GEAR_RE.search(re.sub(r'[-_]+', ' ', text)))


# Sports2K forum: only threads about a sale by a local team.
SPORTS2K_ID = 'sports2k-pro-equipment-sales'
LOCAL_RE = re.compile(
    r'\b(?:detroit|red wings|toledo|walleye|windsor|spitfires|spits|saginaw|flint|'
    r'firebirds|sarnia|ntdp|plymouth|ann arbor|michigan|wolverines|spartans|'
    r'kalamazoo|k-wings|bowling green|falcons|grand rapids|griffins|'
    r'london knights|cleveland|monsters)\b', re.IGNORECASE)


def is_local_forum_sale(result: dict) -> bool:
    """Title looks like 'Thread name - [Page N -] Section - Pro Stock Hockey - Sports2k.com'."""
    title  = result.get('title', '')
    thread = title.split(' - ')[0]
    if 'sports2k.com' not in result.get('url', '').lower() or not LOCAL_RE.search(thread):
        return False
    # Members selling their own gear
    if re.search(r' - (?:for sale|gear wanted)\b', title, re.IGNORECASE):
        return False
    if not (re.search(r'\bsales?\b', thread, re.IGNORECASE)
            or 'pro equipment sales' in title.lower()):
        return False
    # Old threads: if post dates are visible, one must be from this year
    years = {int(y) for y in _DATE_RE.findall(result.get('content', ''))}
    return not years or date.today().year in years


def with_current_year(query: str) -> str:
    """Drop any year already in the query and add the current one."""
    query = re.sub(r'\s*\b20\d\d\b', '', query).strip()
    return f'{query} {date.today().year}'


NON_SALE_EVENTS = [
    'book signing', 'autograph signing', 'autograph session',
    'signing session', 'meet and greet', 'meet & greet',
]


_MONTH_PATTERN = (
    r'(?:January|February|March|April|May|June|July|August|September|'
    r'October|November|December)\s+\d{1,2},?\s+(\d{4})'
)
_DATE_RE = re.compile(_MONTH_PATTERN, re.IGNORECASE)


def _content_year(result: dict) -> int | None:
    """Extract the most likely publication year from article content.

    Looks for explicit 'Month DD, YYYY' date patterns in the title and body.
    This avoids false positives from '2025-26 season' references in body text.
    """
    for field in ('title', 'content'):
        m = _DATE_RE.search(result.get(field, ''))
        if m:
            return int(m.group(1))
    return None


def is_find(result: dict, team_id: str = '') -> bool:
    url      = result.get('url', '').lower()
    title    = result.get('title', '').lower()
    combined = (title + ' ' + result.get('content', '')).lower()

    if any(d in url for d in SKIP_DOMAINS):
        return False
    # Skip results mentioning unrelated teams
    if 'cardiff' in combined or 'golden knights' in combined or 'covington blaze' in combined:
        return False
    # Skip non-equipment-sale events (book signings, autograph sessions, etc.)
    if any(e in combined for e in NON_SALE_EVENTS):
        return False
    # Sports2K has its own rule (and its own date check)
    if team_id == SPORTS2K_ID:
        return is_local_forum_sale(result)
    # Date staleness checks
    current_year = date.today().year
    prior_years  = [current_year - i for i in range(1, 5)]
    # 1. Tavily published_date (when present)
    pub = result.get('published_date', '')
    if pub:
        try:
            if (date.today() - datetime.fromisoformat(pub[:10]).date()).days > 90:
                return False
        except Exception:
            pass
    # 2. Explicit "Month DD, YYYY" date extracted from article content
    cy = _content_year(result)
    if cy is not None and cy in prior_years:
        return False
    # 3. URL year check — news URLs often encode publication year in path
    for yr in prior_years:
        s = str(yr)
        if f'/{s}/' in url or f'/{s}-' in url or f'-{s}/' in url:
            return False
    # 4. Title year check — reject if title cites only a prior year
    #    (avoids "2025-26 season" false positives in body text)
    if any(str(yr) in title for yr in prior_years) and str(current_year) not in title:
        return False
    # Surplus sites: must list actual hockey gear
    if any(d in url for d in SURPLUS_DOMAINS):
        return (has_hockey_gear(result.get('title', ''))
                or has_hockey_gear(result.get('content', '')))
    # Other sites turned up by a surplus team's search
    if team_id in SURPLUS_TEAMS:
        if not re.search(r'(?<!field )\bhockey\b', combined) \
                or not SURPLUS_TEAMS[team_id].search(combined):
            return False
    # General: must contain a sale keyword
    return any(kw in combined for kw in SALE_KEYWORDS)


# ── Email ──────────────────────────────────────────────────────────────────────
def send_daily_summary(today: str, run_count: int,
                       teams_searched: list[dict], skipped_teams: list[dict],
                       finds_by_team: dict):
    """Send one daily digest email. Only called when there are new finds."""
    sales_found = sum(len(v) for v in finds_by_team.values())

    # Teams searched table
    team_rows = ''.join(
        f'<tr><td style="padding:3px 8px">{t["name"]}</td>'
        f'<td style="padding:3px 8px;color:#888">{t.get("league","")}</td>'
        f'<td style="padding:3px 8px;text-align:center">'
        f'{"&#10003; " + str(len(finds_by_team[t["id"]])) + " find(s)" if t["id"] in finds_by_team else "&#8212;"}'
        f'</td></tr>'
        for t in teams_searched
    )

    # Skipped teams (window past or waiting)
    skipped_rows = ''.join(
        f'<tr style="color:#aaa"><td style="padding:3px 8px">{t["name"]}</td>'
        f'<td style="padding:3px 8px">{t.get("league","")}</td>'
        f'<td style="padding:3px 8px">window closed / waiting</td></tr>'
        for t in skipped_teams
    )

    # Finds detail (if any)
    if finds_by_team:
        find_items = ''.join(
            f'<li style="margin-bottom:10px">'
            f'<strong>{f["team_name"]}</strong> &mdash; '
            f'<a href="{f["url"]}">{f["title"]}</a><br>'
            f'<span style="color:#666;font-size:12px">{f["snippet"]}</span></li>'
            for items in finds_by_team.values()
            for f in items
        )
        finds_section = (
            f'<h3 style="color:#c0392b">New finds ({sales_found})</h3>'
            f'<ul style="padding-left:18px">{find_items}</ul>'
        )
    else:
        finds_section = (
            '<p style="color:#27ae60">'
            'Nothing new found &mdash; no sales announced yet.</p>'
        )

    html = f'''
<h2 style="margin-bottom:4px">Hockey Sale Monitor &mdash; Daily Summary</h2>
<p style="color:#888;margin-top:0">{today} &nbsp;|&nbsp; Run #{run_count}</p>

{finds_section}

<h3>Teams searched ({len(teams_searched)})</h3>
<table style="border-collapse:collapse;font-size:13px">
  <thead>
    <tr style="background:#f0f0f0">
      <th style="padding:4px 8px;text-align:left">Team</th>
      <th style="padding:4px 8px;text-align:left">League</th>
      <th style="padding:4px 8px">Result</th>
    </tr>
  </thead>
  <tbody>{team_rows}{skipped_rows}</tbody>
</table>

<p style="font-size:12px;color:#888;margin-top:20px">
Dashboard: <a href="https://nicmuffins.github.io/hockey-sale-tracker/">nicmuffins.github.io/hockey-sale-tracker/</a>
</p>
'''

    subject = (
        f'Hockey monitor: {sales_found} new find(s) - {today}'
        if sales_found else
        f'Hockey monitor: nothing new - {today}'
    )

    msg = MIMEMultipart('alternative')
    msg['Subject'] = Header(subject, 'utf-8')
    msg['From']    = GMAIL_USER
    msg['To']      = ALERT_TO
    msg.attach(MIMEText(html, 'html', 'utf-8'))   # charset declared — no more garbled text

    with smtplib.SMTP_SSL('smtp.gmail.com', 465) as s:
        s.login(GMAIL_USER, GMAIL_PASS)
        s.sendmail(GMAIL_USER, ALERT_TO, msg.as_bytes())
    print(f'  [email] Daily summary sent ({sales_found} find(s))')


# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    today = date.today().isoformat()
    print(f'\n=== Hockey Sale Monitor - {today} ===')

    # Step 1 - Load state
    ms_txt,   ms_sha   = gh_get('monitor_state.json')
    seen_txt, seen_sha = gh_get('seen_announcements.json')
    log_txt,  log_sha  = gh_get('monitor_log.txt')
    ms   = json.loads(ms_txt)
    seen = json.loads(seen_txt)

    run_count = ms.get('run_count', 0)
    print(f'run_count={run_count}')

    # Step 2 - Determine teams to search (active/upcoming windows only)
    team_lookup = {t['id']: t for t in ms['teams']}
    to_search = [
        t for t in ms['teams']
        if window_status(t.get('predicted_window')) not in ('past', 'waiting')
    ]
    skipped = [
        t for t in ms['teams']
        if window_status(t.get('predicted_window')) in ('past', 'waiting')
    ]
    print(f'Teams to search: {[t["id"] for t in to_search]}')
    print(f'Teams skipped (window closed/waiting): {[t["id"] for t in skipped]}')

    # Step 3 - Collect known URLs (to avoid re-reporting)
    seen_urls: set[str] = {
        e['url']
        for entries in seen.values()
        for e in entries
    }

    # Step 4 - Search and evaluate
    finds_by_team: dict[str, list[dict]] = {}

    def record(team_id: str, team_name: str, team_league: str, result: dict):
        url = result.get('url', '')
        if not url or url in seen_urls or not is_find(result, team_id):
            return
        seen_urls.add(url)
        finds_by_team.setdefault(team_id, []).append({
            'title':        result.get('title', url)[:140],
            'url':          url,
            'snippet':      result.get('content', '')[:220],
            'team_name':    team_name,
            'team_league':  team_league,
        })
        print(f'    + {url}')

    # Per-team searches
    for team in to_search:
        q = with_current_year(team['search_query'])
        print(f'  [{team["id"]}] {q}')
        try:
            for r in tavily_search(q):
                record(team['id'], team['name'], team['league'], r)
        except Exception as e:
            print(f'  x  search error: {e}')

        # Social search — X/Twitter + Facebook
        social_q = with_current_year(f'"{team["name"]}" sale')
        print(f'  [{team["id"]}:social] {social_q}')
        try:
            for r in tavily_search_social(social_q):
                record(team['id'], team['name'], team['league'], r)
        except Exception as e:
            print(f'  x  social search error: {e}')

    # Meta-source searches (always run)
    for meta in ms.get('meta_sources', []):
        print(f'  [meta:{meta["id"]}]')
        team_id = meta.get('team_id', meta['id'])
        t = team_lookup.get(team_id, {})
        try:
            for r in tavily_search(meta['search_query']):
                record(team_id, t.get('name', team_id), t.get('league', ''), r)
        except Exception as e:
            print(f'  x  search error: {e}')

    sales_found = sum(len(v) for v in finds_by_team.values())
    print(f'\nNew finds: {sales_found}')

    # Step 5 - Commit finds (only if any)
    if finds_by_team:
        # Update seen_announcements.json
        for team_id, items in finds_by_team.items():
            seen.setdefault(team_id, []).extend(
                {'title': f['title'], 'url': f['url'], 'detected_at': today}
                for f in items
            )
        seen_sha = gh_put(
            'seen_announcements.json',
            json.dumps(seen, indent=2, ensure_ascii=False),
            seen_sha,
            f'monitor: update seen_announcements {today}',
        )
        print('  Committed seen_announcements.json')

        # Update teams_data.json
        td_txt, td_sha = gh_get('teams_data.json')
        td = json.loads(td_txt)
        td['last_updated'] = today
        td_map = {t['id']: t for t in td['teams']}
        for team_id, items in finds_by_team.items():
            if team_id not in td_map:
                continue
            primary = items[0]
            extras  = [{'label': f['title'][:60], 'url': f['url']} for f in items[1:]]
            td_map[team_id]['latest_news'] = {
                'summary':         f'{len(items)} new find(s) - {primary["title"]}',
                'url':             primary['url'],
                'detected_at':     today,
                'is_announcement': True,
                'source':          'GitHub Actions Monitor',
                **(({'extra_sources': extras}) if extras else {}),
            }
        gh_put(
            'teams_data.json',
            json.dumps(td, indent=2, ensure_ascii=False),
            td_sha,
            f'monitor: new find(s) {today}',
        )
        print('  Committed teams_data.json')

        # NOTE: Individual per-team alert emails removed.
        # Only the daily summary (Step 8) is sent — and only when there are new finds.

    # Step 6 - Always update monitor_state.json
    ms['run_count']      = run_count + 1
    ms['last_monitored'] = today
    gh_put(
        'monitor_state.json',
        json.dumps(ms, indent=2, ensure_ascii=False),
        ms_sha,
        f'monitor: state update {today} (run_count={run_count + 1})',
    )
    print(f'  Committed monitor_state.json (run_count={run_count + 1})')

    # Step 7 - Append to log
    log_line = (
        f'{today} | run_count={run_count + 1}'
        f' | teams_searched={len(to_search)} | sales_found={sales_found}\n'
    )
    gh_put(
        'monitor_log.txt',
        log_txt + log_line,
        log_sha,
        f'monitor: log {today}',
    )
    print(f'  Logged: {log_line.strip()}')

    # Step 8 - Send the daily summary email, but only if something new was found
    if sales_found:
        try:
            send_daily_summary(today, run_count + 1, to_search, skipped, finds_by_team)
        except Exception as e:
            print(f'  x  summary email error: {e}')
    else:
        print('  [email] Nothing new found - no email sent')

    print('=== Done ===\n')


if __name__ == '__main__':
    main()
