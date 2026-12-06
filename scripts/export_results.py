"""Combine saved city outputs into a shortlist and an audit CSV. No API calls."""
from __future__ import annotations

from collections import Counter
import csv
from datetime import datetime, timezone
import json
from pathlib import Path
import tomllib

import pipeline as p


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline='', encoding='utf-8-sig') as file:
        return list(csv.DictReader(file))


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    """Write a generated sheet with Unicode support and literal public text cells."""
    def cell(value):
        if isinstance(value, str) and value.lstrip().startswith(('=', '+', '-', '@')):
            return "'" + value
        return value
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', newline='', encoding='utf-8-sig') as file:
        writer = csv.DictWriter(file, fieldnames=columns, extrasaction='ignore')
        writer.writeheader()
        writer.writerows({key: cell(value) for key, value in row.items()} for row in rows)


def export() -> dict:
    with (p.ROOT / 'config' / 'config.toml').open('rb') as file:
        cities = tomllib.load(file)['batch']['cities']
    configs = {city: p.load_config(str(p.ROOT / 'config' / 'cities' / f'{city}.toml')) for city in cities}
    creators = {city: read_csv(p.city_dir(city) / f'{city}_creators.csv') for city in cities}
    rejections = {city: read_csv(p.city_dir(city) / f'{city}_rejected.csv') for city in cities}
    kept = {}
    shortlist = []
    for city, rows in creators.items():
        for row in rows:
            handle = row['handle'].lower()
            if handle in kept:
                raise ValueError(f'Duplicate shortlisted handle across cities: {handle}')
            kept[handle] = city
            shortlist.append({'city': configs[city]['city']['city'], **row})
    audit = []
    stats = {}
    unique_profiles = set()
    for city, cfg in configs.items():
        sources = p.discovery_sources(cfg)
        profiles = {row['username'].lower(): row for row in p.load_json(p.raw(city, 'profiles'))}
        failed = set(p.load_json(p.raw(city, 'failed_profiles')))
        own_rejections = {row['handle'].lower(): row['reason'] for row in rejections[city]}
        global_rejections = {row['handle'].lower(): row['reason'] for other, rows in rejections.items()
                             if other != city for row in rows
                             if row['reason'] not in cfg['screening']['city_specific_rejection_reasons']}
        own_creators = {row['handle'].lower(): row for row in creators[city]}
        statuses = Counter()
        for handle in sorted(set(sources) | set(profiles)):
            profile = profiles.get(handle)
            metrics = p.metrics(profile) if profile else {}
            notes = p.activity_review_note(profile, cfg['filters']) if profile else ''
            if handle in own_creators:
                status, reason = 'shortlisted_for_review', ''
                notes = own_creators[handle].get('notes', '')
            elif handle in kept:
                status, reason = 'shortlisted_in_other_city', kept[handle]
            elif handle in own_rejections:
                status, reason = 'model_rejected', own_rejections[handle]
            elif handle in global_rejections:
                status, reason = 'previous_global_rejection', global_rejections[handle]
            elif profile:
                reason = p.hard_filter(profile, metrics, cfg['filters'])
                status = 'filter_dropped' if reason else 'awaiting_assessment'
            else:
                status = 'profile_unavailable' if handle in failed else 'not_enriched'
                reason = 'Profile lookup returned no usable matching handle' if handle in failed else ''
            statuses[status] += 1
            audit.append({'city': cfg['city']['city'], 'handle': handle,
                          'profile_url': f'https://www.instagram.com/{handle}/',
                          'name': (profile or {}).get('fullName', ''), **metrics,
                          'source': ';'.join(sorted(sources.get(handle, {'unknown'}))),
                          'status': status, 'reason': reason or '', 'notes': notes})
        unique_profiles.update(profiles)
        stats[city] = {'discovered_handles': len(sources), 'saved_profiles': len(profiles),
                       'shortlisted': len(creators[city]), 'statuses': dict(statuses)}
    write_csv(p.RESULTS / 'combined' / 'all_cities_creators.csv', ['city', *p.CREATOR_COLUMNS], shortlist)
    columns = ['city', 'handle', 'profile_url', 'name', 'followers', 'posts', 'last_post_date',
               'avg_likes', 'avg_comments', 'engagement_rate', 'source', 'status', 'reason', 'notes']
    write_csv(p.RESULTS / 'combined' / 'all_cities_discovery_audit.csv', columns, audit)
    summary = {'generated_at': datetime.now(timezone.utc).isoformat(),
               'status': ('pending_assessment_for_some_saved_profiles' if any(
                   row['statuses'].get('awaiting_assessment', 0) or row['statuses'].get('not_enriched', 0)
                   for row in stats.values()) else 'completed_sampled_live_run'),
               'filters': {'min_followers': next(iter(configs.values()))['filters']['min_followers'],
                           'max_days_since_post': next(iter(configs.values()))['filters']['max_days_since_post']},
               'cities': stats,
               'shortlisted': len(shortlist),
               'dm_drafts': sum(bool(row['dm_draft'].strip()) for row in shortlist),
               'missing_drafts': sum(not row['dm_draft'].strip() for row in shortlist),
               'unique_saved_profiles': len(unique_profiles),
               'audit_rows': len(audit),
               'review_required': 'Verify talking/voiceover, video quality, weekly consistency, audience fit and barter openness before outreach.'}
    summary_path = p.DATA / 'runs' / 'latest.json'
    if summary_path.exists():
        previous = json.loads(summary_path.read_text())
        for key in ('apify_account_usage_usd', 'apify_account_limit_usd'):
            if key in previous:
                summary[key] = previous[key]
    p.save_json(summary_path, summary)
    print(json.dumps(summary, indent=2))
    return summary


if __name__ == '__main__':
    export()
