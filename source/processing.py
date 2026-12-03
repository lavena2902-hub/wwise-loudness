"""Independent processing preferences; category is chosen afresh each session."""
import copy
import json
from pathlib import Path

from updater import write_json

KINDS = {'music': '音乐', 'sound': '音效 / 人声'}
RULES = {True: '仅降低超标项', False: '升降到目标响度'}


def defaults():
    return {kind: {'reduce_only': kind == 'music', 'metric': 'momentary',
                   'music_write_level': 'track',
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
            if stored.get('metric') in ('momentary', 'integrated'):
                profile['metric'] = stored['metric']
            if stored.get('music_write_level') in ('track', 'segment', 'container'):
                profile['music_write_level'] = stored['music_write_level']
            for metric in ('momentary', 'integrated'):
                targets = stored.get('targets', {}).get(metric, {})
                if isinstance(targets, dict):
                    profile['targets'][metric] = {str(k): str(v) for k, v in targets.items()
                                                  if isinstance(v, (str, int, float))}
    except (OSError, ValueError, TypeError, AttributeError):
        return defaults()
    return profiles


def save_profiles(base, profiles):
    write_json(Path(base) / 'processing_config.json',
               {'schema': 1, 'profiles': copy.deepcopy(profiles)})
