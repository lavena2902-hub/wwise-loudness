"""Independent language Make-Up Gain using a fake Wwise project; no native UI."""
import copy
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from openpyxl import load_workbook
import app
import language_choices
import processing
from pipeline import WaapiError
import test_processing


TARGETS = {'en-US': -18, 'ja-JP': -17, 'ko-KR': -16, 'zh-CN': -15}


class LanguageGainTests(unittest.TestCase):
    def setUp(self):
        test_processing.ProcessingTests.setUp(self)
        self.project.objects['voice'] = dict(id='voice', name='Voice', type='ActorMixer',
            parent={'id': 'mixed'}, Volume=1.5, MakeUpGain=-2)
        self.project.objects['master'] = dict(id='master', name='Master', type='Bus', Volume=1,
            BusVolume=-1, MakeUpGain=.5)
        self.project.objects['bus']['parent'] = {'id': 'master'}
        for i in range(20):
            oid = 'sound%d' % i
            self.project.objects[oid].update(parent={'id': 'voice'}, Volume=2, MakeUpGain=-1.5)
            self.project.objects.pop('media_' + oid)
            for lang, gain in [('en-US', -3.904), ('ja-JP', -8.612), ('ko-KR', -2.438),
                               ('zh-CN', .956), ('zh-TW', -1.517)]:
                sid = oid + '_' + lang
                wav = self.folder / 'Originals/Voices' / lang / (sid + '.wav')
                wav.parent.mkdir(parents=True, exist_ok=True)
                wav.write_bytes(b'unchanged-original')
                self.project.levels[str(wav)] = -12 - i
                self.project.objects[sid] = dict(id=sid, name=oid, type='AudioFileSource',
                    path='\\Actor-Mixer Hierarchy\\Voice\\' + oid + '\\' + sid,
                    parent={'id': oid}, originalFilePath=str(wav), VolumeOffset=gain)
        self.project.objects['action']['target'] = {'id': 'voice'}

    def pipe(self):
        pipe = self.project.pipeline(self.folder, 'sound')
        pipe.mode = 'perlang'
        pipe.collect_medias()
        return pipe

    def plan(self, pipe, **kwargs):
        pipe.measure(languages=list(TARGETS), metric=kwargs.pop('metric', 'momentary'))
        return pipe.make_plan(TARGETS, peak_guard=kwargs.pop('peak_guard', False), **kwargs)

    def test_eighty_sources_reach_four_targets_keep_shared_gains_and_exact_undo(self):
        for metric in ('momentary', 'integrated'):
            with self.subTest(metric=metric):
                before = copy.deepcopy(self.project.objects)
                pipe = self.pipe()
                plans = self.plan(pipe, metric=metric)
                self.assertEqual(len(plans), 80)
                self.assertEqual({p['lang'] for p in plans}, set(TARGETS))
                for p in plans:
                    self.assertAlmostEqual(p['fixed_chain'], -1.5)
                    self.assertAlmostEqual(p['current_output_lufs'],
                        p['src_lufs'] - 1.5 + p['old_volume_offset'], places=3)
                    self.assertAlmostEqual(p['output_lufs'], TARGETS[p['lang']], places=3)
                self.assertEqual(pipe.apply(), (80, []))
                writes = self.project.writes[-80:]
                self.assertTrue(all(set(w) == {'object', '@VolumeOffset'} for w in writes))
                touched = {w['object'] for w in writes}
                for oid, obj in before.items():
                    if oid not in touched:
                        self.assertEqual(self.project.objects[oid], obj)
                    elif obj['type'] == 'AudioFileSource':
                        self.assertEqual(Path(obj['originalFilePath']).read_bytes(), b'unchanged-original')
                report = pipe.last_write_report
                self.assertTrue(report['lookup_complete'], report['warnings'])
                self.assertEqual(report['events'][0]['object_count'], 80)
                self.assertEqual({e['language'] for e in report['changed_entries']}, set(TARGETS))
                book = load_workbook(report['xlsx_path'])
                try:
                    sheet = book['修改明细']
                    self.assertEqual(sheet['K6'].value, '语言')
                    self.assertEqual(sheet['E7'].value, '语言 Make-Up Gain (dB)')
                    self.assertEqual({r[10].value for r in sheet.iter_rows(min_row=7)}, set(TARGETS))
                    self.assertTrue(all(r[11].value == TARGETS[r[10].value] for r in sheet.iter_rows(min_row=7)))
                finally:
                    book.close()
                self.assertEqual(pipe.revert(), 80)
                self.assertEqual(self.project.objects, before)

    def test_reduce_only_changes_loud_languages_and_keeps_quiet_languages(self):
        pipe = self.pipe()
        plans = self.plan(pipe, reduce_only=True)
        self.assertTrue(plans)
        self.assertTrue(pipe.unchanged)
        self.assertTrue(all(p['new_volume_offset'] < p['old_volume_offset'] and
                            p['current_output_lufs'] > p['target'] for p in plans))
        self.assertTrue(all(p['current_output_lufs'] <= p['target'] and
                            p['output_lufs'] == p['current_output_lufs'] for p in pipe.unchanged))

    def test_direct_language_selection_does_not_expand_sibling_sources(self):
        self.project.selected = ['sound0_en-US']
        pipe = self.pipe()
        self.assertEqual([m['media_id'] for m in pipe.medias], ['sound0_en-US'])
        self.assertEqual(len(self.plan(pipe)), 1)
        pipe.apply()
        self.assertEqual([w['object'] for w in self.project.writes], ['sound0_en-US'])

    def test_event_mapping_includes_parent_sound_and_ancestor_excludes_sibling(self):
        self.project.selected = ['sound0']
        for name, target in [('direct', 'sound0'), ('sibling', 'sound1')]:
            self.project.objects[name] = dict(id=name, name=name, type='Event')
            self.project.objects[name + '-action'] = dict(id=name + '-action', type='Action', name='Play',
                parent={'id': name}, target={'id': target}, ActionType=1)
        pipe = self.pipe()
        self.plan(pipe)
        pipe.apply()
        self.assertEqual({e['id'] for e in pipe.last_write_report['events']}, {'event', 'direct'})
        self.assertTrue(all(e['object_count'] == 4 for e in pipe.last_write_report['events']))

    def test_source_or_routing_drift_blocks_all_writes(self):
        for field, value in [('VolumeOffset', 7), ('originalFilePath', 'other.wav'),
                             ('parent', {'id': 'sound1'}), ('path', 'moved')]:
            before = copy.deepcopy(self.project.objects)
            pipe = self.pipe()
            self.plan(pipe)
            self.project.objects['sound0_en-US'][field] = value
            with self.assertRaisesRegex(WaapiError, '预览后语言音频源'):
                pipe.apply()
            self.assertFalse(self.project.writes)
            self.project.objects = before
        for oid, field in [('sound0', 'MakeUpGain'), ('sound0', 'Volume'),
                            ('voice', 'MakeUpGain'), ('master', 'BusVolume')]:
            before = copy.deepcopy(self.project.objects)
            pipe = self.pipe()
            self.plan(pipe)
            self.project.objects[oid][field] += 1
            with self.assertRaises(WaapiError): pipe.apply()
            self.assertFalse(self.project.writes)
            self.project.objects = before

    def test_changed_mode_metric_targets_language_and_rules_block_write(self):
        for field, value in [('mode', 'object'), ('loudness_metric', 'integrated'),
                             ('language_targets', {'en-US': -20}), ('measurement_languages', ('en-US',)),
                             ('reduce_only', True), ('peak_guard', True)]:
            pipe = self.pipe()
            self.plan(pipe)
            setattr(pipe, field, value)
            with self.assertRaises(WaapiError): pipe.apply()
            self.assertFalse(self.project.writes)

    def test_missing_or_nonfinite_gain_skips_source_without_writing_unknown_old_value(self):
        for value in (None, float('nan'), float('inf')):
            self.project.objects['sound0_en-US']['VolumeOffset'] = value
            pipe = self.pipe()
            plans = self.plan(pipe)
            self.assertNotIn('sound0_en-US', {p['media_id'] for p in plans})
            self.assertTrue(any('当前语言 Make-Up Gain' in why for _, why in pipe.skipped))

    def test_missing_selected_file_skips_that_language_only(self):
        Path(self.project.objects['sound0_en-US']['originalFilePath']).unlink()
        pipe = self.pipe()
        plans = self.plan(pipe)
        self.assertEqual(len(plans), 79)
        self.assertTrue(any(name == 'sound0[en-US]' for name, _ in pipe.skipped))

    def test_skipped_language_remains_visible_even_when_sound_name_is_long(self):
        self.project.objects['sound0']['name'] = 'Long Sound Name ' * 40
        Path(self.project.objects['sound0_en-US']['originalFilePath']).unlink()
        pipe = self.pipe()
        self.plan(pipe)
        ui = SimpleNamespace(pipe=pipe, preview=Mock(), preview_empty=Mock(), empty_copy=Mock(),
                             preview_hint=Mock(), detail_var=Mock(), metric_var=test_processing.Var('momentary'))
        ui.preview.get_children.return_value = []
        app.App._render_preview(ui)
        skipped = [call.kwargs['values'] for call in ui.preview.insert.call_args_list
                   if call.kwargs['tags'] == ('skip',)]
        self.assertEqual(len(skipped), 1)
        self.assertEqual(skipped[0][1], 'en-US')

    def test_peak_guard_difference_is_reported_and_target_priority_preserved(self):
        pipe = self.pipe()
        pipe.measure(languages=['en-US'])
        pipe.peaks = {m['media_id']: 0 for m in pipe.medias}
        protected = pipe.make_plan({'en-US': -13}, peak_guard=True)
        self.assertTrue(any(p['peak_guard_limited'] for p in protected))
        self.assertTrue(all('比目标低' in p['note'] for p in protected if p['peak_guard_limited']))
        priority = pipe.make_plan({'en-US': -13}, peak_guard=False)
        self.assertTrue(all(abs(p['output_lufs'] + 13) < .001 for p in priority))

    def test_independent_mode_rejects_music_and_invalid_targets(self):
        pipe = self.pipe()
        pipe.measure(languages=['en-US'])
        for targets in ({}, {'en-US': 17}, {'en-US': float('nan')}):
            with self.assertRaises(WaapiError): pipe.make_plan(targets)
        pipe.processing_kind = 'music'
        with self.assertRaises(WaapiError): pipe.collect_medias()

    def test_ui_read_measure_and_write_use_the_language_targets(self):
        Var = test_processing.Var
        pipe = self.project.pipeline(self.folder, 'sound')
        ui = SimpleNamespace(working=False, has_selection=False, pipe=pipe, q=Queue(), log=Mock(),
            processing_kind_var=Var('sound'), mode_var=Var('perlang'), music_level_var=Var('track'),
            pad_var=Var(False), guard_var=Var(False), metric_var=Var('integrated'), reduce_var=Var(False),
            lang_vars={lg: Var(True) for lg in TARGETS},
            _language_target_entries={lg: Var(str(v)) for lg, v in TARGETS.items()},
            _language_targets_by_metric={'momentary': {}, 'integrated': {}},
            _invalidate_preview=Mock(), _set_buttons_working=Mock(), _status=Mock())
        ui._checked_langs = lambda: app.App._checked_langs(ui)
        ui._collect_targets = lambda: app.App._collect_targets(ui)
        class ImmediateThread:
            def __init__(self, target, **kwargs): self.target = target
            def start(self): self.target()
        with patch.object(app, 'threading', SimpleNamespace(Thread=ImmediateThread)):
            app.App.on_read(ui)
            message = ui.q.get_nowait()
            self.assertEqual(message[0], 'selection')
            self.assertEqual(message[-1], 'perlang')
            self.assertEqual(message[-2], 100)
            ui.q.get_nowait()  # idle
            ui.has_selection = True
            app.App.on_measure(ui)
            message = ui.q.get_nowait()
            self.assertEqual(message, ('plan_ready', 80, 0))
        self.assertEqual(pipe.language_targets, TARGETS)
        self.assertEqual(pipe.loudness_metric, 'integrated')
        self.assertEqual(pipe.apply(), (80, []))


class LanguageSettingsTests(unittest.TestCase):
    def test_defaults_and_migration_preserve_independent_mode_and_both_metrics(self):
        self.assertEqual([processing.default_language_target(lg) for lg in TARGETS], ['-18', '-17', '-16', '-15'])
        self.assertEqual(processing.default_language_target('Chinese(Simplified)'), '-15')
        self.assertTrue(all(language_choices.default_choices(list(TARGETS.items()), {}, 'sound', 'perlang').values()))
        self.assertFalse(language_choices.default_choices([('SFX', 2)], {}, 'sound', 'perlang')['SFX'])
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            profiles = processing.defaults()
            profiles['sound']['write_mode'] = 'perlang'
            profiles['sound']['language_targets']['momentary'] = TARGETS
            profiles['sound']['language_targets']['integrated'] = {'en-US': '-21'}
            processing.save_profiles(folder, profiles)
            loaded = processing.load_profiles(folder)
            self.assertEqual(loaded['sound']['write_mode'], 'perlang')
            self.assertEqual(loaded['sound']['language_targets']['integrated'], {'en-US': '-21'})
            self.assertEqual(loaded['sound']['language_targets']['momentary'], {k: str(v) for k, v in TARGETS.items()})
            self.assertEqual(loaded['music']['write_mode'], 'object')

    def test_ui_collects_only_checked_language_targets_and_rejects_positive_values(self):
        Var = test_processing.Var
        ui = SimpleNamespace(mode_var=Var('perlang'), metric_var=Var('momentary'),
            lang_vars={'en-US': Var(True), 'ja-JP': Var(False)},
            _language_target_entries={'en-US': Var('-18'), 'ja-JP': Var('invalid')},
            _language_targets_by_metric={'momentary': {}, 'integrated': {}})
        self.assertEqual(app.App._checked_langs(ui), ['en-US'])
        self.assertEqual(app.App._collect_targets(ui), {'en-US': -18})
        ui._language_target_entries['en-US'].set('18')
        with self.assertRaises(WaapiError): app.App._collect_targets(ui)
        ui.lang_vars['en-US'].set(False)
        self.assertEqual(app.App._checked_langs(ui), [])
        with self.assertRaises(WaapiError): app.App._collect_targets(ui)

    def test_language_remains_visible_in_compact_preview(self):
        ui = SimpleNamespace(mode_var=test_processing.Var('perlang'),
                             show_measure_details=test_processing.Var(False), preview=Mock())
        app.App._toggle_preview_details(ui)
        self.assertIn('lang', ui.preview.configure.call_args.kwargs['displaycolumns'])

    def test_initial_mode_setup_does_not_invent_selection_or_error_state(self):
        ui = SimpleNamespace(_processing_switching=False, processing_kind_var=test_processing.Var(''),
            _refresh_processing_copy=Mock(), _toggle_preview_details=Mock(), _render_langs=Mock(),
            lbl_sel=Mock(), _save_processing_profile=Mock())
        app.App._on_mode_change(ui)
        ui._render_langs.assert_not_called()
        ui.lbl_sel.configure.assert_not_called()

    def test_language_table_renders_checked_targets_and_wraps_long_names_without_native_tk(self):
        class Widget:
            def __init__(self, parent=None, **kwargs):
                self.parent, self.kwargs, self.children = parent, kwargs, []
                if parent: parent.children.append(self)
                self.grid_info = {}
            def winfo_children(self): return list(self.children)
            def destroy(self):
                if self.parent: self.parent.children.remove(self)
            def pack(self, **kwargs): pass
            def grid(self, **kwargs): self.grid_info = kwargs
            def configure(self, **kwargs): self.kwargs.update(kwargs)
            def columnconfigure(self, *args, **kwargs): pass
        class Var(test_processing.Var):
            def trace_add(self, *args): pass
        ui = SimpleNamespace(lang_vars={}, mode_var=Var('perlang'), processing_kind_var=Var('sound'),
            metric_var=Var('momentary'), _ui_inputs=[], _lang_buttons=[], frm_langs=Widget(),
            language_group=Widget(), target_separator=Widget(), settings_canvas=Mock(),
            _language_targets_by_metric={'momentary': {'en-US': '-20'}, 'integrated': {}},
            _settings_changed=Mock(), _language_selection_changed=Mock(), _language_inventory_read=False)
        ui.settings_canvas.winfo_width.return_value = 300
        ui._layout_languages = lambda width: app.App._layout_languages(ui, width)
        with patch.multiple(app.ttk, Frame=Widget, Label=Widget, Checkbutton=Widget, Entry=Widget), \
             patch.multiple(app.tk, BooleanVar=Var, StringVar=Var):
            app.App._render_langs(ui, [])
            self.assertIn('读取选区后', ui.frm_langs.children[0].kwargs['text'])
            ui._language_inventory_read = True
            app.App._render_langs(ui, [])
            self.assertIn('未找到语言源', ui.frm_langs.children[0].kwargs['text'])
            langs = [('en-US', 20), ('Chinese(Simplified)', 20), ('SFX', 5)]
            app.App._render_langs(ui, langs)
            self.assertEqual(app.App._checked_langs(ui), ['en-US', 'Chinese(Simplified)'])
            self.assertEqual(app.App._collect_targets(ui), {'en-US': -20, 'Chinese(Simplified)': -15})
            self.assertTrue(all(label.kwargs['wraplength'] == 126 for label in ui._language_labels))
            self.assertEqual(len(ui._language_target_entries), 3)
            ui.metric_var.set('integrated')
            app.App._render_langs(ui, langs)
            self.assertEqual(app.App._collect_targets(ui), {'en-US': -18, 'Chinese(Simplified)': -15})


if __name__ == '__main__': unittest.main()
