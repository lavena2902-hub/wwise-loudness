"""Batched read-only Wwise object discovery; no persistent project-state cache."""


OBJECT_BATCH_SIZE = 200
IDENTITY_FIELDS = ['id', 'name', 'type', 'parent']


def query_objects(call, ids, fields, selection=None):
    """Keep object.get payloads bounded and deduplicate overlapping descendants."""
    ids = list(dict.fromkeys(oid for oid in ids if oid))
    found = {}
    for start in range(0, len(ids), OBJECT_BATCH_SIZE):
        args = {'from': {'id': ids[start:start + OBJECT_BATCH_SIZE]},
                'options': {'return': list(fields)}}
        if selection:
            args['transform'] = [{'select': [selection]}]
        response = call('ak.wwise.core.object.get', args)
        if not isinstance(response, dict) or not isinstance(response.get('return'), list):
            raise ValueError('Wwise 对象查询未返回完整结果，请重新读取选区')
        for obj in response['return']:
            if isinstance(obj, dict) and obj.get('id'):
                found[obj['id']] = obj
    return list(found.values())


def resolve_audio(query, identities, audio_types):
    """Expand containers and Event -> Action -> Target using batched reads.

    A Sound or Music Track already identifies its complete audio owner. Its
    AudioFileSource children cannot contribute another Sound or Music Track.
    Event targets remain references rather than descendants.
    """
    picked = {obj['id']: obj for obj in identities if obj.get('type') in audio_types}
    containers = [obj['id'] for obj in identities if obj.get('type') not in audio_types | {'Action'}]
    descendants = query(containers, IDENTITY_FIELDS, 'descendants') if containers else []
    picked.update((obj['id'], obj) for obj in descendants if obj.get('type') in audio_types)
    action_ids = [obj['id'] for obj in identities + descendants if obj.get('type') == 'Action']
    actions = query(action_ids, IDENTITY_FIELDS + ['target']) if action_ids else []
    target_ids = [(action.get('target') or {}).get('id') for action in actions
                  if isinstance(action.get('target'), dict)]
    targets = query(target_ids, IDENTITY_FIELDS) if target_ids else []
    picked.update((obj['id'], obj) for obj in targets if obj.get('type') in audio_types)
    target_containers = [obj['id'] for obj in targets if obj.get('type') not in audio_types]
    if target_containers:
        target_descendants = query(target_containers, IDENTITY_FIELDS, 'descendants')
        picked.update((obj['id'], obj) for obj in target_descendants if obj.get('type') in audio_types)
    return list(picked.values())
