"""Evidence-backed creator review. Commands: prepare, fetch, review, expand-seeds."""
from __future__ import annotations

import argparse
import base64
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
import re
from pathlib import Path
import statistics
import subprocess
import tempfile
import time
import tomllib
from typing import Literal
import urllib.error
import urllib.parse
import urllib.request

from dotenv import load_dotenv
from pydantic import BaseModel, Field
import pipeline as p

State = Literal['yes', 'no', 'unknown']


class Evidence(BaseModel):
    criterion: Literal['vocal', 'locality', 'naturalness', 'integration', 'presentation', 'personality', 'content_fit', 'individual_creator', 'safety', 'language']
    reel_url: str
    timestamp_seconds: float = Field(ge=0)
    observation: str


class MediaAssessment(BaseModel):
    vocal: State
    content_fit: State = 'unknown'
    individual_creator: State = 'unknown'
    spoken_languages: list[str]
    creator_types: list[str]
    locality: State
    naturalness: State
    integration: State
    presentation: State = 'unknown'
    personality_observations: list[str] = Field(default_factory=list)
    safety: Literal['clear', 'reject', 'unknown']
    evidence: list[Evidence]
    uncertainties: list[str]


def config() -> dict:
    with (p.ROOT/'config/config.toml').open('rb') as file:
        return tomllib.load(file)


def read_csv(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(encoding='utf-8-sig', newline='') as file:
        return list(csv.DictReader(file))


def write_csv(path: Path, columns: list[str], rows: list[dict]) -> None:
    from export_results import write_csv as write
    write(path, columns, rows)


def media_index() -> dict[str, list[dict]]:
    """Index already-paid-for media metadata; comments are not creator samples."""
    indexed = {}
    def visit(value, owner=''):
        if isinstance(value, list):
            for item in value:
                visit(item, owner)
        elif isinstance(value, dict):
            if 'latestPosts' in value and value.get('username'):
                visit(value['latestPosts'], value['username'].lower())
            handle = (value.get('ownerUsername') or owner).lower()
            if handle and value.get('url') and (value.get('videoUrl') or value.get('type') == 'Video' or value.get('productType') == 'clips'):
                key = value.get('shortCode') or value['url'].rstrip('/')
                previous = indexed.setdefault(handle, {}).get(key, {})
                indexed[handle][key] = {**previous, **value, 'ownerUsername': handle,
                                       'videoUrl': value.get('videoUrl') or previous.get('videoUrl')}
            for key, child in value.items():
                if key not in ('latestPosts', 'latestComments', 'comments', 'childPosts') and isinstance(child, (list, dict)):
                    visit(child, owner)
    for path in sorted((p.DATA/'raw').rglob('*.json')):
        if path.name in ('profiles.json', 'posts.json', 'live_reel_results.json') or 'shared' in path.parts or path.name == 'media_reels.json':
            visit(p.load_json(path))
    return {handle: sorted(rows.values(), key=lambda row: row.get('timestamp') or '', reverse=True)
            for handle, rows in indexed.items()}


def review_dir(city: str) -> Path:
    return p.RESULTS/'evidence'/city


def eligible_reels(reels: list[dict], settings: dict) -> list[dict]:
    result = []
    for reel in reels:
        date = p.parse_time(reel.get('timestamp'))
        if not date or date.tzinfo is None:
            continue
        age = (datetime.now(timezone.utc)-date).total_seconds()/86400
        if reel.get('videoUrl') and not reel.get('isPinned') and 0 <= age <= settings['metadata_days']:
            result.append(reel)
    return result


def queue(city: str, cfg: dict, index: dict) -> list[dict]:
    creators = {row['handle']: row for row in read_csv(p.city_dir(city)/f'{city}_creators.csv')}
    rejected = {row['handle']: row['reason'] for row in read_csv(p.city_dir(city)/f'{city}_rejected.csv')}
    rows = []
    for profile in p.load_json(p.raw(city, 'profiles')):
        handle = profile['username'].lower()
        if not re.fullmatch(r'[a-z0-9_.]{1,30}', handle):
            continue
        metrics = p.metrics(profile)
        if p.hard_filter(profile, metrics, cfg['filters']):
            continue
        reason = rejected.get(handle, '')
        bio = f"{profile.get('fullName') or ''} {profile.get('biography') or ''}".lower()
        locality = p.has_word(bio, cfg['city'].get('local_terms', []))
        if reason.startswith(('not a creator', 'brand safety:')):
            continue
        reels = eligible_reels(index.get(handle, []), cfg['media_review'])
        preference = cfg['ranking']['minimum_posts_preference']
        band = next((f"5K–{edge//1000}K" if i == 0 else f"{cfg['ranking']['follower_band_edges'][i-1]//1000}K–{edge//1000}K"
                     for i, edge in enumerate(cfg['ranking']['follower_band_edges']) if metrics['followers'] < edge),
                    f"{cfg['ranking']['follower_band_edges'][-1]//1000}K+")
        views = [r.get('videoViewCount', r.get('videoPlayCount')) for r in index.get(handle, []) if not r.get('isPinned')]
        views = [v for v in views if isinstance(v, (float, int)) and v >= 0]
        rows.append({'city': city, 'handle': handle, 'profile_url': f'https://www.instagram.com/{handle}/',
                     'followers': metrics['followers'], 'follower_band': band,
                     'source_group': 'existing_shortlist' if handle in creators else 'reconsider_text_rejection' if reason else 'new_candidate',
                     'previous_reason': reason, 'bio_locality_signal': locality or '',
                     'cached_reels': len(reels), 'posts_preference_met': metrics['posts'] >= preference,
                     'median_sampled_reel_views': statistics.median(views) if views else '',
                     'view_sample_size': len(views), 'status': 'needs_review'})
    return sorted(rows, key=lambda r: (not bool(r['bio_locality_signal']), r['source_group'] != 'existing_shortlist', -r['cached_reels'], r['handle']))


QUEUE_COLUMNS = ['city', 'handle', 'profile_url', 'followers', 'follower_band', 'source_group', 'previous_reason',
                 'bio_locality_signal', 'cached_reels', 'posts_preference_met', 'median_sampled_reel_views', 'view_sample_size', 'status']


def prepare(cities: list[str]) -> None:
    index = media_index()
    settings = config()['media_review']
    calibration_path = p.RESULTS/'calibration/founder_review.csv'
    previous = {(row['city'], row['handle']): row for row in read_csv(calibration_path)}
    for city in cities:
        cfg = p.load_config(str(p.ROOT/'config/cities'/f'{city}.toml'))
        rows = queue(city, cfg, index)
        write_csv(review_dir(city)/'candidate_queue.csv', QUEUE_COLUMNS, rows)
        for group in ('existing_shortlist', 'reconsider_text_rejection'):
            for row in [r for r in rows if r['source_group'] == group][:settings['founder_samples_per_group']]:
                previous.setdefault((city, row['handle']), {'city': city, 'handle': row['handle'], 'profile_url': row['profile_url'],
                    'source_group': group, 'founder_decision': '', 'reason': '', 'voice_checked': '', 'quality_checked': ''})
        print(f"{city}: {len(rows)} evidence-review candidates; {sum(r['cached_reels'] > 0 for r in rows)} have cached video links")
    write_csv(calibration_path, ['city', 'handle', 'profile_url', 'source_group', 'founder_decision', 'reason', 'voice_checked', 'quality_checked'], list(previous.values()))


def fetch(cities: list[str], limit: int, refresh: bool) -> None:
    """One bounded metadata run; no paid transcript/video-download add-ons."""
    settings = config()['media_review']
    index = media_index()
    wanted = []
    for city in cities:
        cfg = p.load_config(str(p.ROOT/'config/cities'/f'{city}.toml'))
        for row in queue(city, cfg, index):
            if refresh or row['cached_reels'] < settings['reels_per_creator']:
                wanted.append(row['handle'])
    wanted = list(dict.fromkeys(wanted))[:limit or settings['metadata_max_profiles']]
    if not wanted:
        print('Enough cached metadata; no Apify request needed.')
        return
    items, cost, status = p.run_actor(settings['actor'], {'username': wanted,
        'resultsLimit': settings['reels_per_creator'], 'onlyPostsNewerThan': f"{settings['metadata_days']} days",
        'skipPinnedPosts': True, 'includeTranscript': False, 'includeDownloadedVideo': False},
        settings['metadata_run_cap_usd'], run_timeout_seconds=config()['apify']['run_timeout_seconds'])
    path = p.DATA/'raw/shared/media_reels.json'
    old = {r.get('url'): r for r in p.load_json(path)}
    for item in items:
        if item.get('url') and not item.get('error'):
            old[item['url']] = item
    p.save_json(path, list(old.values()))
    p.record_run({'stage': 'media_metadata', 'city': 'shared', 'profiles': wanted, 'apify_usd': cost, 'status': status})
    print(f'Saved {len(items)} reel records, actual reported cost ${cost:.3f}, status {status}')


def allowed_media_url(url: str) -> bool:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or '').lower()
    return parsed.scheme == 'https' and not parsed.username and any(host.endswith('.'+domain) or host == domain
                 for domain in ('cdninstagram.com', 'fbcdn.net', 'instagram.com'))


class SafeRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_media_url(newurl):
            raise ValueError('Untrusted media redirect')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def clip(reel: dict, settings: dict) -> tuple[Path, float]:
    signature = json.dumps([reel['url'], settings['clip_seconds'], settings['clip_width'], settings['clip_fps'],
                            settings['video_bitrate_kbps'], settings['audio_bitrate_kbps']])
    path = p.DATA/'media/clips'/(hashlib.sha256(signature.encode()).hexdigest()+'.mp4')
    if not path.exists():
        url = reel.get('videoUrl', '')
        if not allowed_media_url(url):
            raise ValueError('Missing or untrusted video URL')
        path.parent.mkdir(parents=True, exist_ok=True)
        opener = urllib.request.build_opener(SafeRedirect())
        request = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with opener.open(request, timeout=settings['request_timeout_seconds']) as response:
            data = response.read(settings['max_download_mb']*1024*1024+1)
        if len(data) > settings['max_download_mb']*1024*1024:
            raise ValueError('Video exceeds configured download size')
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary)/'source.mp4'
            target = Path(temporary)/'clip.mp4'
            source.write_bytes(data)
            subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-y', '-i', str(source),
                '-t', str(settings['clip_seconds']), '-vf', f"scale={settings['clip_width']}:-2",
                '-r', str(settings['clip_fps']), '-c:v', 'libx264', '-preset', 'fast',
                '-b:v', f"{settings['video_bitrate_kbps']}k", '-c:a', 'aac', '-b:a', f"{settings['audio_bitrate_kbps']}k", str(target)],
                check=True, capture_output=True, timeout=settings['request_timeout_seconds'])
            temporary_output = path.with_suffix('.tmp')
            temporary_output.write_bytes(target.read_bytes())
            temporary_output.replace(path)
    result = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'json', str(path)],
                            check=True, capture_output=True, timeout=20)
    duration = float(json.loads(result.stdout)['format']['duration'])
    return path, duration


def ground(assessment: MediaAssessment, durations: dict[str, float]) -> MediaAssessment:
    """Unsupported claims become unknown rather than being silently trusted."""
    valid = [e for e in assessment.evidence if e.reel_url in durations and 0 <= e.timestamp_seconds <= durations[e.reel_url] and e.observation.strip()]
    data = assessment.model_dump()
    data['evidence'] = [e.model_dump() for e in valid]
    for field in ('vocal', 'locality', 'naturalness', 'integration', 'presentation', 'content_fit', 'individual_creator'):
        if data[field] != 'unknown' and not any(e.criterion == field for e in valid):
            data[field] = 'unknown'
    if not any(e.criterion == 'personality' for e in valid):
        data['personality_observations'] = []
    if data['safety'] == 'reject' and not any(e.criterion == 'safety' for e in valid):
        data['safety'] = 'unknown'
    if not any(e.criterion == 'language' for e in valid):
        data['spoken_languages'] = ['unknown']
    return MediaAssessment.model_validate(data)


def decision(assessment: MediaAssessment, row: dict, settings: dict, count: int) -> str:
    if assessment.safety == 'reject':
        return 'rejected_media'
    supported_language = bool({v.casefold() for v in assessment.spoken_languages} & {v.casefold() for v in settings['allowed_spoken_languages']})
    locality_sources = {e.reel_url for e in assessment.evidence if e.criterion == 'locality'}
    if count >= settings['minimum_reviewed_reels'] and assessment.content_fit == 'yes' and assessment.individual_creator == 'yes' and assessment.vocal == 'yes' and supported_language and assessment.locality == 'yes' and row['bio_locality_signal'] and len(locality_sources) >= 2 and assessment.naturalness == 'yes' and assessment.integration == 'yes' and assessment.presentation == 'yes' and assessment.safety == 'clear':
        return 'media_supported'
    return 'needs_review'


def score(assessment: MediaAssessment | None, row: dict, cfg: dict, profile: dict) -> tuple[int, dict]:
    weights = cfg['ranking']
    values = {key: 0 for key in ('locality', 'vocal', 'integration', 'naturalness', 'presentation', 'barter_openness')}
    if assessment:
        for key in ('locality', 'vocal', 'integration', 'naturalness', 'presentation'):
            values[key] = weights[key+'_weight'] if getattr(assessment, key) == 'yes' else 0
    if assessment and (not row.get('bio_locality_signal') or len({e.reel_url for e in assessment.evidence if e.criterion == 'locality'}) < 2):
        values['locality'] = 0
    bio = (profile.get('biography') or '').lower()
    if p.has_word(bio, cfg['filters']['gifting_open_words']):
        values['barter_openness'] = weights['barter_openness_weight']
    return sum(values.values()), values


def gemini(parts: list[dict], cfg: dict) -> tuple[MediaAssessment, str]:
    settings = cfg['media_review']
    key = p.secret(settings['api_key_env'])
    prompt = cfg['prompts']['media']['system']+'\nReturn exactly this JSON schema:\n'+json.dumps(MediaAssessment.model_json_schema())
    body = {'systemInstruction': {'parts': [{'text': prompt}]}, 'contents': [{'role': 'user', 'parts': parts}],
            'generationConfig': {'temperature': 0, 'responseMimeType': 'application/json',
                                 'maxOutputTokens': settings['max_output_tokens']}}
    last_error = None
    for model in [settings['model'], *settings['fallback_models']]:
        for attempt in range(settings['provider_retries']+1):
            request = urllib.request.Request(settings['api_base'].rstrip('/')+'/models/'+model+':generateContent',
                data=json.dumps(body).encode(), headers={'x-goog-api-key': key, 'Content-Type': 'application/json'})
            try:
                with urllib.request.urlopen(request, timeout=settings['request_timeout_seconds']) as response:
                    result = json.load(response)
                result_parts = result.get('candidates', [{}])[0].get('content', {}).get('parts', [])
                text = ''.join(part.get('text', '') for part in result_parts if not part.get('thought'))
                parsed = MediaAssessment.model_validate_json(text)
                usage = result.get('usageMetadata', {})
                p.record_run({'stage': 'media_model', 'city': cfg.get('slug', 'shared'), 'model': model,
                              'input_tokens': usage.get('promptTokenCount'), 'output_tokens': usage.get('candidatesTokenCount')})
                return parsed, model
            except urllib.error.HTTPError as error:
                if error.code in (400, 401, 403):
                    raise
                last_error = error
                if attempt < settings['provider_retries']:
                    time.sleep(settings['retry_delay_seconds'])
            except (urllib.error.URLError, TimeoutError) as error:
                last_error = error
                if attempt < settings['provider_retries']:
                    time.sleep(settings['retry_delay_seconds'])
    raise last_error or RuntimeError('No media model response')


def error_label(error: Exception) -> str:
    label = type(error).__name__
    if isinstance(error, urllib.error.HTTPError):
        label += f" HTTP {error.code}"
        try:
            message = json.loads(error.read()).get('error', {}).get('message', '')
            label += ': '+str(message)[:400]
        except Exception:
            pass
    for name in ('GEMINI_API_KEY', 'GOOGLE_API_KEY', 'OPENAI_API_KEY', 'APIFY_TOKEN', 'ANTHROPIC_API_KEY'):
        value = os.environ.get(name)
        if value:
            label = label.replace(value, '[REDACTED]')
    return label


def analyze(row: dict, cfg: dict, index: dict, refresh: bool) -> dict:
    city, handle = row['city'], row['handle']
    settings = cfg['media_review']
    profile = next(r for r in p.load_json(p.raw(city, 'profiles')) if r['username'].lower() == handle)
    reels = eligible_reels(index.get(handle, []), cfg['media_review'])[:settings['reels_per_creator']]
    durations, parts, hashes, errors = {}, [], [], []
    parts.append({'text': json.dumps({'city': {'name': cfg['city']['city'], 'local_terms': cfg['city'].get('local_terms', [])}, 'profile': json.loads(p.profile_text(profile, cfg)), 'hard_no': cfg['brand']['hard_no'], 'competitors': cfg['brand']['competitors'], 'creator_criteria': cfg['brand']['creator_criteria'], 'instruction': 'Only the uploaded clips have been watched. Clip timestamps start at zero. Samples may be incomplete.'}, ensure_ascii=False)})
    total_bytes = 0
    for reel in reels:
        try:
            path, duration = clip(reel, settings)
            data = path.read_bytes()
            if total_bytes+len(data) > settings['max_inline_mb']*1024*1024:
                errors.append('inline_size_limit')
                continue
            total_bytes += len(data)
            durations[reel['url']] = duration
            hashes.append(hashlib.sha256(data).hexdigest())
            parts.extend([{'text': f"Reel URL: {reel['url']}; supplied first {duration:.2f} seconds only."},
                          {'inlineData': {'mimeType': 'video/mp4', 'data': base64.b64encode(data).decode()}}])
        except Exception as error:
            errors.append(error_label(error))
    cache = p.DATA/'evidence'/city/(handle+'.json')
    signature = hashlib.sha256(json.dumps([hashes, durations, parts[0], cfg['prompts']['media'], settings['model'], settings['fallback_models'], MediaAssessment.model_json_schema()], sort_keys=True).encode()).hexdigest()
    old = json.loads(cache.read_text()) if cache.exists() else {}
    assessment = None
    provider_error = False
    actual_model = old.get('model', '')
    if durations:
        try:
            if old.get('fingerprint') == signature and not refresh and old.get('assessment'):
                assessment = MediaAssessment.model_validate(old['assessment'])
            else:
                returned, actual_model = gemini(parts, cfg)
                assessment = ground(returned, durations)
                p.save_json(cache, {'fingerprint': signature, 'model': actual_model, 'captured_at': datetime.now(timezone.utc).isoformat(),
                                   'clips': durations, 'assessment': assessment.model_dump()})
        except Exception as error:
            provider_error = True
            errors.append(error_label(error))
    status = decision(assessment, row, settings, len(durations)) if assessment else 'needs_review'
    total, components = score(assessment, row, cfg, profile)
    return {**row, 'status': status, 'ranking_score': total, 'score_components': json.dumps(components),
            'reviewed_reels': len(durations) if assessment else 0, 'provider_error': provider_error, 'model': actual_model if assessment else '', 'vocal': assessment.vocal if assessment else 'unknown',
            'content_fit': assessment.content_fit if assessment else 'unknown',
            'individual_creator': assessment.individual_creator if assessment else 'unknown',
            'spoken_languages': ';'.join(assessment.spoken_languages) if assessment else 'unknown',
            'creator_types': ';'.join(assessment.creator_types) if assessment else 'unknown',
            'naturalness': assessment.naturalness if assessment else 'unknown', 'locality': assessment.locality if assessment else 'unknown',
            'integration': assessment.integration if assessment else 'unknown',
            'presentation': assessment.presentation if assessment else 'unknown',
            'personality_observations': '; '.join(assessment.personality_observations) if assessment else '', 'safety': assessment.safety if assessment else 'unknown',
            'human_approved': '', 'evidence': json.dumps([e.model_dump() for e in assessment.evidence], ensure_ascii=False) if assessment else '[]',
            'uncertainties': '; '.join(assessment.uncertainties if assessment else ['Video/audio analysis unavailable'])+'; '+'; '.join(errors)}


def review(cities: list[str], limit: int, refresh: bool) -> None:
    index = media_index()
    for city in cities:
        cfg = p.load_config(str(p.ROOT/'config/cities'/f'{city}.toml'))
        rows = queue(city, cfg, index)
        if limit:
            # Check a balanced mix of existing picks and previous content rejections.
            old = [r for r in rows if r['source_group'] == 'existing_shortlist']
            reconsider = [r for r in rows if r['source_group'] != 'existing_shortlist']
            rows = (sorted(old, key=lambda r: -r['cached_reels'])[:(limit+1)//2]+sorted(reconsider, key=lambda r: -r['cached_reels'])[:limit//2])[:limit]
        existing = {r['handle']: r for r in read_csv(review_dir(city)/'assessed.csv')}
        workers = cfg['media_review']['workers']
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for start in range(0, len(rows), workers):
                results = list(pool.map(lambda row, cfg=cfg: analyze(row, cfg, index, refresh), rows[start:start+workers]))
                paused = False
                for result in results:
                    if result['handle'] in existing:
                        result['human_approved'] = existing[result['handle']].get('human_approved', '')
                    existing[result['handle']] = result
                    fields = list(result)
                    write_csv(review_dir(city)/'assessed.csv', fields, list(existing.values()))
                    for status in ('media_supported', 'needs_review', 'rejected_media'):
                        write_csv(review_dir(city)/(status+'.csv'), fields, [r for r in existing.values() if r['status'] == status])
                    print(city, result['handle'], result['status'], 'clips', result['reviewed_reels'], flush=True)
                    if result['provider_error'] and any(f'HTTP {code}' in result['uncertainties'] for code in (401,403,404,429,500,502,503,504)):
                        paused = True
                if paused:
                    print('Paused media review because provider access/quota is unavailable. Cached evidence and human edits are preserved.', flush=True)
                    return


REVIEW_COLUMNS = QUEUE_COLUMNS + ['ranking_score', 'score_components', 'reviewed_reels', 'model', 'captured_at',
    'vocal', 'content_fit', 'individual_creator', 'spoken_languages', 'creator_types', 'sample_contains_travel', 'naturalness', 'presentation',
    'locality', 'integration', 'safety', 'human_approved', 'evidence', 'uncertainties']


def report(cities: list[str]) -> dict:
    """Regenerate complete ranked/review lists from saved evidence; never calls a provider."""
    index = media_index()
    all_rows, stats = [], {}
    calibration = {(r['city'],r['handle']): r for r in read_csv(p.RESULTS/'calibration/founder_review.csv')}
    for city in cities:
        cfg = p.load_config(str(p.ROOT/'config/cities'/f'{city}.toml'))
        attempted = {r['handle']: r for r in read_csv(review_dir(city)/'assessed.csv')}
        profiles = {r['username'].lower(): r for r in p.load_json(p.raw(city, 'profiles'))}
        rows = []
        for row in queue(city, cfg, index):
            previous = attempted.get(row['handle'], {})
            result = {**row, 'ranking_score': 0, 'reviewed_reels': 0, 'model': '', 'captured_at': '',
                'vocal': 'unknown', 'content_fit': 'unknown', 'individual_creator': 'unknown', 'spoken_languages': 'unknown', 'creator_types': 'unknown',
                'sample_contains_travel': 'unknown', 'naturalness': 'unknown', 'presentation': 'unknown',
                'locality': 'unknown', 'integration': 'unknown', 'safety': 'unknown',
                'human_approved': previous.get('human_approved', ''), 'evidence': '[]',
                'uncertainties': previous.get('uncertainties') or 'Not yet reviewed against actual video/audio'}
            cache = p.DATA/'evidence'/city/(row['handle']+'.json')
            if cache.exists():
                saved = json.loads(cache.read_text())
                assessment = ground(MediaAssessment.model_validate(saved['assessment']), saved['clips'])
                captured = p.parse_time(saved.get('captured_at'))
                recent_urls = {r['url'] for r in eligible_reels(index.get(row['handle'], []), cfg['media_review'])}
                stale = (not captured or captured.tzinfo is None or
                         (datetime.now(timezone.utc)-captured).days >= cfg['media_review']['refresh_after_days'] or
                         any(url not in recent_urls for url in saved['clips']))
                total, components = score(assessment, row, cfg, profiles[row['handle']])
                result.update(status=decision(assessment,row,cfg['media_review'],len(saved['clips'])) if not stale else 'needs_review',
                    ranking_score=total, score_components=json.dumps(components), reviewed_reels=len(saved['clips']),
                    model=saved['model'], captured_at=saved.get('captured_at',''), vocal=assessment.vocal,
                    content_fit=assessment.content_fit, individual_creator=assessment.individual_creator,
                    spoken_languages=';'.join(assessment.spoken_languages), creator_types=';'.join(assessment.creator_types),
                    sample_contains_travel='yes' if any('travel' in t.casefold() for t in assessment.creator_types) else 'no' if assessment.creator_types else 'unknown',
                    naturalness=assessment.naturalness, presentation=assessment.presentation, locality=assessment.locality,
                    integration=assessment.integration, safety=assessment.safety,
                    evidence=json.dumps([e.model_dump() for e in assessment.evidence],ensure_ascii=False),
                    uncertainties='; '.join(assessment.uncertainties+(['Evidence needs refresh'] if stale else [])))
            human = calibration.get((city,row['handle']), {})
            if human.get('founder_decision','').casefold() in ('approve','approved') and human.get('voice_checked','').casefold()=='yes' and human.get('quality_checked','').casefold()=='yes':
                result['human_approved'] = 'yes'
            elif human.get('founder_decision','').casefold() in ('reject','rejected'):
                result['human_approved'] = 'no'
            rows.append(result)
        rows.sort(key=lambda r: (r['status'] != 'media_supported', -r['ranking_score'], r['handle']))
        write_csv(review_dir(city)/'ranked_candidates.csv', REVIEW_COLUMNS, rows)
        for status in ('media_supported','needs_review','rejected_media'):
            write_csv(review_dir(city)/(status+'.csv'), REVIEW_COLUMNS, [r for r in rows if r['status']==status])
        all_rows += rows
        stats[city] = {'candidates': len(rows), 'with_media_assessment': sum(bool(r['reviewed_reels']) for r in rows),
                       'statuses': dict(Counter(r['status'] for r in rows))}
    combined = p.RESULTS/'evidence/combined'
    write_csv(combined/'ranked_candidates.csv', REVIEW_COLUMNS, all_rows)
    for status in ('media_supported','needs_review','rejected_media'):
        write_csv(combined/(status+'.csv'), REVIEW_COLUMNS, [r for r in all_rows if r['status']==status])
    write_csv(combined/'founder_approved.csv', REVIEW_COLUMNS, [r for r in all_rows if r.get('human_approved')=='yes' and r['status']!='rejected_media'])
    summary = {'generated_at': datetime.now(timezone.utc).isoformat(), 'cities': stats,
               'with_media_assessment': sum(bool(r['reviewed_reels']) for r in all_rows),
               'media_supported': sum(r['status']=='media_supported' for r in all_rows),
               'unique_candidates': len({r['handle'] for r in all_rows}),
               'human_approval_required': True,
               'scope': 'Only supplied clips are assessed; unknowns and provider errors are never proof of a mismatch.'}
    p.save_json(combined/'summary.json', summary)
    print(json.dumps(summary,indent=2))
    return summary


def expand_seeds(cities: list[str], provisional: bool = False, add_discovered: bool = False) -> None:
    seeds = read_csv(p.ROOT/'config/seeds/approved_creators.csv')
    index = media_index()
    for city in cities:
        approved = {row['handle'].lower().lstrip('@') for row in seeds if row['city'].casefold() == city and row['approved'].casefold() in ('yes', 'true', '1')}
        for row in read_csv(p.RESULTS/'calibration/founder_review.csv'):
            if row['city']==city and row.get('founder_decision','').casefold() in ('approve','approved') and row.get('voice_checked','').casefold()=='yes' and row.get('quality_checked','').casefold()=='yes':
                approved.add(row['handle'].lower().lstrip('@'))
        if provisional:
            approved |= {row['handle'].lower() for row in read_csv(p.city_dir(city)/f'{city}_creators.csv')}
        known = set(p.discovery_sources(p.load_config(str(p.ROOT/'config/cities'/f'{city}.toml'))))
        targets = {}
        for handle in sorted(approved):
            for reel in index.get(handle, []):
                candidates = [(r.get('username'), 'coauthor') for r in reel.get('coauthorProducers') or []]
                candidates += [(r.get('username'), 'tagged_creator') for r in reel.get('taggedUsers') or []]
                for username, relation in candidates:
                    if username and re.fullmatch(r'[A-Za-z0-9_.]{1,30}', username) and username.lower() not in approved and username.lower() not in known:
                        targets[username.lower()] = {'city': city, 'handle': username.lower(), 'seed': handle,
                            'relation': relation, 'seed_approval': 'provisional' if provisional else 'founder_approved', 'evidence_url': reel['url'], 'status': 'needs_locality_and_creator_checks'}
        write_csv(review_dir(city)/('provisional_seed_expansion.csv' if provisional else 'seed_expansion.csv'), ['city', 'handle', 'seed', 'relation', 'seed_approval', 'evidence_url', 'status'], list(targets.values()))
        if add_discovered:
            path = p.raw(city, 'discoveries')
            records = {(r['handle'], r['source'], r['query']): r for r in p.load_json(path)}
            for row in targets.values():
                source = 'provisional_seed_'+row['relation'] if provisional else 'approved_seed_'+row['relation']
                records[row['handle'], source, row['seed']] = {'handle': row['handle'], 'source': source, 'query': row['seed']}
            p.save_json(path, list(records.values()))
        print(city, len(approved), ('provisional seeds;' if provisional else 'approved seeds;'), len(targets), 'discovery leads')


if __name__ == '__main__':
    load_dotenv(p.ROOT/'.env', override=True)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['prepare', 'fetch', 'review', 'report', 'expand-seeds'])
    parser.add_argument('--city', action='append', dest='cities')
    parser.add_argument('--limit', type=int, default=0)
    parser.add_argument('--refresh', action='store_true')
    parser.add_argument('--provisional-seeds', action='store_true', help='explore existing shortlist connections without claiming founder approval')
    parser.add_argument('--add-discovered', action='store_true', help='save seed leads for later enrichment; no API calls')
    args = parser.parse_args()
    if args.limit < 0:
        parser.error('--limit must be nonnegative')
    cities = args.cities or config()['media_review']['cities']
    if not set(cities) <= set(config()['batch']['cities']):
        parser.error('Unknown city')
    if args.command == 'review':
        p.secret(config()['media_review']['api_key_env'])
    if args.command == 'prepare':
        prepare(cities)
    elif args.command == 'fetch':
        fetch(cities, args.limit, args.refresh)
    elif args.command == 'review':
        review(cities, args.limit, args.refresh)
        report(cities)
    elif args.command == 'report':
        report(cities)
    else:
        expand_seeds(cities, args.provisional_seeds, args.add_discovered)
