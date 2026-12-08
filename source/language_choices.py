"""Explicit voice reference selection; a cleared selection never means all."""


def default_choices(languages, previous, processing_kind, mode='object'):
    names = [name for name, _ in languages]
    if mode == 'perlang':
        return {name: previous.get(name, name not in ('SFX', '未识别语言')) for name in names}
    voices = [name for name in names if name != 'SFX']
    require_reference = processing_kind == 'sound' and len(voices) > 1
    return {name: previous[name] if name in previous else
            (name == 'SFX' or not require_reference) for name in names}


def selection_hint(choices, mode='object'):
    if mode == 'perlang':
        return ('各语言分别按自己的目标调整 Make-Up Gain；未勾选语言保持原值。'
                if any(choices.values()) else '请勾选要调整的语言，并填写各自的目标响度。')
    voices = [name for name, checked in choices.items() if checked and name != 'SFX']
    if not any(choices.values()):
        return '先勾选要校准的语音基准语言，再测量。'
    if len(voices) > 1:
        return ('多语言按最响版本计算共享增益；其他版本可能低于目标。\n'
                '校准某一种语音时，请只勾选该语言。')
    return ('语音基准：%s。' % voices[0] if voices else '当前只处理 SFX。') + '\nMake-Up Gain 会影响同一对象的全部语言。'
