"""Independent processing preferences; category is chosen afresh each session."""
import copy
import json
import re
from pathlib import Path

from updater import write_json

KINDS = {'music': '音乐', 'sound': '音效 / 人声'}
RULES = {True: '仅降低超标项', False: '升降到目标响度'}


def defaults():
    return {kind: {'reduce_only': kind == 'music', 'peak_guard': kind == 'music', 'metric': 'momentary',
                   'music_write_level': 'track',
                   'write_mode': 'object',
                   'language_targets': {'momentary': {}, 'integrated': {}},
                   'targets': {'momentary': {}, 'integrated': {}}} for kind in KINDS}


def load_profiles(base):
    profiles = defaults()
    path = Path(base) / 'processing_config.json'
    if not path.exists():
        return profiles
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if data.get('schema') != 1:
            return profiles
        for kind, profile in profiles.items():
            stored = data.get('profiles', {}).get(kind, {})
            if type(stored.get('reduce_only')) is bool:
                profile['reduce_only'] = stored['reduce_only']
            if type(stored.get('peak_guard')) is bool:
                profile['peak_guard'] = stored['peak_guard']
            if stored.get('metric') in ('momentary', 'integrated'):
                profile['metric'] = stored['metric']
            if stored.get('music_write_level') in ('track', 'segment', 'container'):
                profile['music_write_level'] = stored['music_write_level']
            if kind == 'sound' and stored.get('write_mode') in ('object', 'perlang'):
                profile['write_mode'] = stored['write_mode']
            for metric in ('momentary', 'integrated'):
                targets = stored.get('targets', {}).get(metric, {})
                if isinstance(targets, dict):
                    profile['targets'][metric] = {str(k): str(v) for k, v in targets.items()
                                                  if isinstance(v, (str, int, float))}
                targets = stored.get('language_targets', {}).get(metric, {})
                if isinstance(targets, dict):
                    profile['language_targets'][metric] = {str(k): str(v) for k, v in targets.items()
                                                          if isinstance(v, (str, int, float))}
    except (OSError, ValueError, TypeError, AttributeError):
        return defaults()
    return profiles


def save_profiles(base, profiles):
    write_json(Path(base) / 'processing_config.json',
               {'schema': 1, 'profiles': copy.deepcopy(profiles)})


def default_language_target(language):
    """Aliases seed editable defaults only; exact language keys identify writes."""
    key = language.strip().lower()
    for pattern, value in [(r'^(en(?:[-_ ]|$)|english)', '-18'),
                           (r'^(ja(?:[-_ ]|$)|jp(?:[-_ ]|$)|japanese|日)', '-17'),
                           (r'^(ko(?:[-_ ]|$)|kr(?:[-_ ]|$)|korean|韩)', '-16'),
                           (r'^(zh(?:[-_ ]|$)|chinese|中文|中国)', '-15')]:
        if re.search(pattern, key):
            return value
    return '-24'
