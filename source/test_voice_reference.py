"""Voice reference, shared-gain bias and no-selection guard; no native UI."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

import app
import language_choices as choices
import processing
from pipeline import Pipeline, WaapiError
import test_languages


class VoiceReferenceTests(unittest.TestCase):
    setUp = test_languages.LanguageTests.setUp
    def test_multilingual_voice_requires_reference_and_sfx_stays_selected(self):
        langs = [('zh-CN', 20), ('zh-TW', 20), ('en-US', 20)]
        self.assertFalse(any(choices.default_choices(langs, {}, 'sound').values()))
        self.assertTrue(choices.default_choices(langs + [('SFX', 1)], {}, 'sound')['SFX'])
        self.assertTrue(choices.default_choices([('zh-CN', 20)], {}, 'sound')['zh-CN'])
        self.assertTrue(all(choices.default_choices(langs, {}, 'music').values()))
        kept = choices.default_choices(langs, {'zh-CN': True, 'zh-TW': False, 'en-US': False}, 'sound')
        self.assertEqual([k for k, v in kept.items() if v], ['zh-CN'])
        self.assertIn('最响版本', choices.selection_hint({k: True for k, _ in langs}))

    def test_actual_recorded_language_difference_explains_quieter_voice(self):
        pipe = self.project.pipeline()
        zh = self.project.objects['zh']['originalFilePath']
        en = self.project.objects['en']['originalFilePath']
        self.project.levels[zh] = -15.874
        self.project.levels[en] = -11.690
        self.project.objects['en']['VolumeOffset'] = 0
        self.project.objects['one'].update(Volume=0, MakeUpGain=0)
        self.project.objects['owner'].update(Volume=0, MakeUpGain=0)
        self.project.objects['bus'].update(Volume=0, BusVolume=1.5)
        pipe.collect_routing()
        pipe.measure(languages=['zh-CN', 'en-US'])
        multi = next(p for p in pipe.make_plan({'Voice': -18}, peak_guard=False) if p['id'] == 'one')
        self.assertEqual(multi['new_makeup_gain'], -7.8)
        outputs = {s['lang']: s['output_lufs'] for s in multi['language_outputs']}
        self.assertAlmostEqual(outputs['zh-CN'], -22.174, places=3)
        self.assertIn('最响版本', multi['note'])
        pipe.measure(languages=['zh-CN'])
        single = next(p for p in pipe.make_plan({'Voice': -18}, peak_guard=False) if p['id'] == 'one')
        self.assertEqual(single['new_makeup_gain'], -3.6)
        self.assertAlmostEqual(single['output_lufs'], -17.974, places=3)
        self.assertEqual(len(single['language_outputs']), 1)

    def test_empty_language_list_blocks_measurement_in_core_and_ui(self):
        pipe = self.project.pipeline()
        with self.assertRaises(WaapiError): pipe.measure(languages=[])
        ui = SimpleNamespace(working=False, pipe=pipe, has_selection=True,
                             _checked_langs=lambda: [], _status=Mock(), _collect_targets=Mock())
        app.App.on_measure(ui)
        ui._status.assert_called_once()
        ui._collect_targets.assert_not_called()

    def test_screenshot_peak_guard_bias_and_target_priority(self):
        pipe = Pipeline(log=lambda *_: None)
        pipe.rows = [dict(id=oid, name=oid, bus_name='Voice', volume=0, makeup_gain=0,
                         parent_chain_gain=0, bus_gain=4.5, source_gain=0) for oid in ('one', 'two')]
        pipe.loudness = {'one': -16.534, 'two': -16.634}
        pipe.peaks = {'one': 0.1, 'two': -0.1}
        protected = pipe.make_plan({'Voice': -13}, peak_guard=True)
        self.assertEqual([p['new_makeup_gain'] for p in protected], [-4.6, -4.4])
        self.assertEqual([p['output_lufs'] for p in protected], [-16.634, -16.534])
        self.assertTrue(all(p['peak_guard_limited'] for p in protected))
        self.assertIn('3.63 dB', protected[0]['note'])
        priority = pipe.make_plan({'Voice': -13}, peak_guard=False)
        self.assertTrue(all(abs(p['output_lufs'] + 13) < .051 for p in priority))
        self.assertTrue(all(p['estimated_output_true_peak'] > 0 for p in priority))
        self.assertFalse(any(p['peak_guard_limited'] for p in priority))
        defaults = processing.defaults()
        self.assertFalse(defaults['sound']['peak_guard'])
        self.assertTrue(defaults['music']['peak_guard'])
        pipe.peak_guard = True
        pipe.collect_routing = Mock(side_effect=AssertionError('stale peak policy reached writer'))
        with self.assertRaises(WaapiError): pipe.apply()

    def test_warning_survives_write_invalidation_without_duplicate_text(self):
        class Tree:
            def __init__(self): self.tags, self.status = ['warning'], '真峰值限制：比目标低 3.63 dB'
            def get_children(self): return ['one']
            def item(self, key, field=None, **kwargs):
                if kwargs: self.tags = list(kwargs['tags'])
                else: return self.tags
            def set(self, key, field, value=None):
                if value is None: return self.status
                self.status = value
        ui = SimpleNamespace(has_plan=True, has_preview=True, preview=Tree(),
            preview_hint=Mock(), detail_var=Mock(), _status=Mock(),
            _set_buttons_working=Mock(), working=False)
        app.App._invalidate_preview(ui, '写入已完成')
        app.App._invalidate_preview(ui, '请重新读取')
        self.assertIn('比目标低 3.63 dB', ui.preview.status)
        self.assertEqual(ui.preview.status.count('需重新测量'), 1)

    def test_peak_limit_difference_is_visible_in_main_preview(self):
        pipe = Pipeline(log=lambda *_: None)
        pipe.rows = [dict(id='one', name='Voice', bus_name='Voice', volume=0,
                         makeup_gain=0, parent_chain_gain=0, bus_gain=4.5)]
        pipe.loudness, pipe.peaks = {'one': -16.534}, {'one': .1}
        pipe.make_plan({'Voice': -13}, peak_guard=True)
        ui = SimpleNamespace(pipe=pipe, preview=Mock(), preview_empty=Mock(),
            empty_copy=Mock(), preview_hint=Mock(), detail_var=Mock(),
            metric_var=SimpleNamespace(get=lambda: 'momentary'))
        ui.preview.get_children.return_value = []
        app.App._render_preview(ui)
        status = ui.preview.insert.call_args.kwargs['values'][-1]
        self.assertIn('真峰值限制', status)
        self.assertIn('比目标低 3.63 dB', status)


if __name__ == '__main__': unittest.main()
