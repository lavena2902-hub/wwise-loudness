"""Mixed Wwise scopes, independent preferences and UI transitions; no native UI."""
import copy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import app
import processing
from pipeline import Pipeline, WaapiError


class Project:
    def __init__(self, folder):
        self.selected = ['mixed']
        self.writes, self.measured, self.levels = [], [], {}
        self.objects = {
            'mixed': dict(id='mixed', name='Mixed Work Unit', type='WorkUnit'),
            'event': dict(id='event', name='Mixed Event', type='Event'),
            'action': dict(id='action', name='Play', type='Action', parent={'id': 'event'},
                           target={'id': 'mixed'}, ActionType=1),
            'container': dict(id='container', name='Music', type='MusicPlaylistContainer',
                              parent={'id': 'mixed'}, Volume=0, MakeUpGain=0),
            'bus': dict(id='bus', name='Shared Bus', type='Bus', Volume=0, BusVolume=-2, MakeUpGain=0),
        }
        for i in range(20):
            segment = 'segment%d' % i
            self.objects[segment] = dict(id=segment, name=segment, type='MusicSegment',
                parent={'id': 'container'}, Volume=0, MakeUpGain=0)
            for kind, parent, language in [('MusicTrack', segment, 'SFX'), ('Sound', 'mixed', 'Voices/zh-CN')]:
                oid = ('track' if kind == 'MusicTrack' else 'sound') + str(i)
                self.objects[oid] = dict(id=oid, name=oid, type=kind, parent={'id': parent},
                    Volume=0, MakeUpGain=2, OutputBus={'id': 'bus', 'name': 'Shared Bus'})
                path = folder / 'Originals' / language / (oid + '.wav')
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()
                self.levels[str(path)] = -16 if i < 10 else -30
                sid = 'media_' + oid
                self.objects[sid] = dict(id=sid, name=sid, type='AudioFileSource', parent={'id': oid},
                    VolumeOffset=0, originalFilePath=str(path))

    def descendants(self, ids):
        children = [o for o in self.objects.values() if (o.get('parent') or {}).get('id') in ids]
        return children + (self.descendants([o['id'] for o in children]) if children else [])

    def call(self, uri, args=None):
        if uri.endswith('getSelectedObjects'):
            return {'objects': [{'id': oid} for oid in self.selected]}
        if uri.endswith('.set'):
            self.writes.extend(copy.deepcopy(args['objects']))
            for entry in args['objects']:
                self.objects[entry['object']].update({k[1:]: v for k, v in entry.items() if k.startswith('@')})
            return {}
        ids = args['from']['id']
        select = (args.get('transform') or [{}])[0].get('select')
        if select == ['descendants']:
            rows = self.descendants(ids)
        elif select == ['children']:
            rows = [o for o in self.objects.values() if (o.get('parent') or {}).get('id') in ids]
        elif select == ['ancestors']:
            rows = []
            for oid in ids:
                parent = (self.objects[oid].get('parent') or {}).get('id')
                while parent:
                    rows.append(self.objects[parent])
                    parent = (self.objects[parent].get('parent') or {}).get('id')
        elif select == ['referencesTo']:
            rows = [o for o in self.objects.values() if (o.get('target') or {}).get('id') in ids]
        else:
            rows = [self.objects[i] for i in ids if i in self.objects]
        return {'return': [{k: copy.deepcopy(v) for k, v in row.items() if k in args['options']['return']} for row in rows]}

    def pipeline(self, folder, kind, level='track'):
        pipe = Pipeline(log=lambda *_: None)
        pipe._call = self.call
        pipe.processing_kind, pipe.music_write_level = kind, level
        pipe.undo_file = str(folder / 'undo.json')
        def measure(wav, *_):
            self.measured.append(wav)
            return dict(max_m=self.levels[wav], integrated=self.levels[wav], peak=-20,
                        padded=False, dur=4, pad_bias=0, error=None)
        pipe._measure_one = measure
        pipe.read_selection()
        pipe.collect_routing()
        return pipe


class ProcessingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.project = Project(self.folder)
        self.state = patch.dict(os.environ, {'X3_WAAPI_STATE_DIR': str(self.folder / 'records')})
        self.state.start()
        self.addCleanup(self.state.stop)

    def test_mixed_workunit_event_and_direct_source_filter_by_object_type(self):
        for selection in [['mixed'], ['event'], ['media_track0', 'media_sound0']]:
            self.project.selected = selection
            for kind, object_type in [('music', 'MusicTrack'), ('sound', 'Sound')]:
                pipe = self.project.pipeline(self.folder, kind)
                self.assertTrue(all(s['type'] == object_type for s in pipe.sounds))
                self.assertTrue(pipe.excluded_objects)
                self.assertEqual(pipe.selection_processing_kind, kind)
                self.assertEqual(dict(pipe.available_languages()), {'SFX': len(pipe.sounds)}
                                 if kind == 'music' else {'zh-CN': len(pipe.sounds)})

    def test_music_reduces_ten_but_voice_raises_quiet_objects_both_metrics(self):
        for metric in ['momentary', 'integrated']:
            for kind, count in [('music', 10), ('sound', 20)]:
                pipe = self.project.pipeline(self.folder, kind)
                pipe.measure(metric=metric)
                plans = pipe.make_plan({'Shared Bus': -24}, peak_guard=False,
                                       reduce_only=processing.defaults()[kind]['reduce_only'])
                self.assertEqual(len(plans), count)
                self.assertTrue(all(p['processing_kind'] == kind for p in plans))
                self.assertTrue(all(p['id'].startswith('track' if kind == 'music' else 'sound') for p in plans))
                if kind == 'music':
                    self.assertEqual(len(pipe.unchanged), 10)
                    self.assertTrue(all(p['new_makeup_gain'] < p['makeup_gain'] for p in plans))
                else:
                    self.assertEqual(sum(p['new_makeup_gain'] > p['makeup_gain'] for p in plans), 10)
                    self.assertTrue(all(abs(p['output_lufs'] + 24) < .01 for p in plans))

    def test_music_segment_and_container_never_include_sounds(self):
        for level, object_type, count in [('segment', 'MusicSegment', 10),
                                         ('container', 'MusicPlaylistContainer', 1)]:
            pipe = self.project.pipeline(self.folder, 'music', level)
            pipe.measure(metric='integrated')
            plans = pipe.make_plan({'Shared Bus': -24}, peak_guard=False, reduce_only=True)
            self.assertEqual(len(plans), count)
            self.assertTrue(all(self.project.objects[p['id']]['type'] == object_type for p in plans))
            self.assertTrue(all(p['processing_kind'] == 'music' for p in plans))

    def test_actual_writes_touch_only_selected_category_makeup_gain(self):
        for kind, prefix, count in [('music', 'track', 10), ('sound', 'sound', 20)]:
            project = Project(self.folder)
            pipe = project.pipeline(self.folder, kind)
            before = copy.deepcopy(project.objects)
            pipe.measure(metric='integrated')
            pipe.make_plan({'Shared Bus': -24}, peak_guard=False, reduce_only=kind == 'music')
            pipe.apply()
            self.assertEqual(len(project.writes), count)
            self.assertTrue(all(w['object'].startswith(prefix) and set(w) == {'object', '@MakeUpGain'} for w in project.writes))
            for oid, obj in before.items():
                if not oid.startswith(prefix) or obj['type'] == 'AudioFileSource':
                    self.assertEqual(project.objects[oid], obj)

    def test_switching_category_or_rule_blocks_stale_write(self):
        for change in ['kind', 'rule']:
            pipe = self.project.pipeline(self.folder, 'music')
            pipe.measure(metric='integrated')
            pipe.make_plan({'Shared Bus': -24}, peak_guard=False, reduce_only=True)
            if change == 'kind': pipe.processing_kind = 'sound'
            else: pipe.reduce_only = False
            with self.assertRaises(WaapiError): pipe.apply()
            self.assertEqual(self.project.writes, [])

    def test_wrong_type_selection_has_actionable_error(self):
        self.project.selected = ['sound0']
        pipe = Pipeline(log=lambda *_: None)
        pipe._call, pipe.processing_kind = self.project.call, 'music'
        with self.assertRaisesRegex(WaapiError, '切换处理类型'):
            pipe.read_selection()
        self.assertEqual(pipe.sounds, [])
        self.assertIsNone(pipe.selection_processing_kind)

    def test_profiles_are_independent_and_persist(self):
        profiles = processing.load_profiles(self.folder)
        self.assertTrue(profiles['music']['reduce_only'])
        self.assertFalse(profiles['sound']['reduce_only'])
        profiles['music'].update(metric='integrated', music_write_level='segment')
        profiles['music']['targets']['integrated']['Shared Bus'] = '-24'
        profiles['sound']['targets']['momentary']['Shared Bus'] = '-18'
        processing.save_profiles(self.folder, profiles)
        self.assertEqual(processing.load_profiles(self.folder), profiles)
        self.assertEqual(profiles['sound']['metric'], 'momentary')

    def test_peak_policy_migrates_old_profiles_and_persists_per_category(self):
        old = processing.defaults()
        for profile in old.values():
            profile.pop('peak_guard')
        (self.folder / 'processing_config.json').write_text(
            json.dumps({'schema': 1, 'profiles': old}), encoding='utf-8')
        profiles = processing.load_profiles(self.folder)
        self.assertTrue(profiles['music']['peak_guard'])
        self.assertFalse(profiles['sound']['peak_guard'])
        profiles['music']['peak_guard'] = False
        profiles['sound']['peak_guard'] = True
        processing.save_profiles(self.folder, profiles)
        self.assertEqual(processing.load_profiles(self.folder), profiles)

    def test_ui_switch_restores_rules_targets_and_hides_music_options(self):
        ui = app.App.__new__(app.App)
        ui.working = False
        ui._active_processing_kind, ui._processing_switching = '', False
        ui.processing_profiles = processing.defaults()
        ui.processing_kind_var, ui.reduce_var = Var('music'), Var(True)
        ui.guard_var = Var(True)
        ui.music_level_var, ui.metric_var = Var('track'), Var('momentary')
        ui._target_entries, ui._bus_targets_by_metric = {}, {'momentary': {}, 'integrated': {}}
        ui._active_metric = 'momentary'
        ui.mode_var = Var('object')
        ui._language_target_entries = {}
        ui._language_targets_by_metric = {'momentary': {}, 'integrated': {}}
        ui._toggle_preview_details = Mock()
        ui._lang_buttons, ui._ui_inputs = [], []
        ui.has_selection = True
        ui.pipe = Mock(sounds=['stale'], rows=['stale'], plan=['stale'], medias=['stale'])
        for name in ['frm_langs', 'processing_options', 'processing_hint', 'music_options',
                     'rule_options', 'lbl_sel', 'settings_canvas', 'sound_options']:
            setattr(ui, name, Mock())
        ui.frm_langs.winfo_children.return_value = []
        ui._refresh_processing_copy = Mock()
        def render_targets(buses):
            ui._buses = list(buses)
            ui._target_entries = {name: Var(ui.bus_targets.get(name, '-24')) for name, _ in buses}
        ui._render_targets = render_targets
        ui.target_unit, ui.preview, ui.metric_hint = Mock(), Mock(), Mock()
        ui._invalidate_preview, ui.log = Mock(), Mock()
        with patch.object(app.ttk, 'Label', return_value=Mock()), patch.object(app, 'BASE', str(self.folder)):
            ui._on_processing_kind_change()
            self.assertTrue(ui.reduce_var.get())
            self.assertTrue(ui.guard_var.get())
            ui.guard_var.set(False)
            ui.reduce_var.set(False)
            ui._render_targets([('Shared Bus', 20)])
            ui._target_entries['Shared Bus'].set('-22')
            ui._save_processing_profile()
            self.assertEqual(ui.bus_targets, {'Shared Bus': '-22'})
            ui.metric_var.set('integrated')
            ui._on_metric_change()
            ui._target_entries['Shared Bus'].set('-26')
            ui.processing_kind_var.set('sound')
            ui._on_processing_kind_change()
            self.assertFalse(ui.reduce_var.get())
            self.assertFalse(ui.guard_var.get())
            ui.guard_var.set(True)
            self.assertEqual(ui.metric_var.get(), 'momentary')
            self.assertEqual(ui.bus_targets, {})
            ui.music_options.pack_forget.assert_called_once()
            self.assertEqual(ui.pipe.plan, [])
            self.assertFalse(ui.has_selection)
            ui.reduce_var.set(True)
            ui._render_targets([('Shared Bus', 20)])
            ui._target_entries['Shared Bus'].set('-18')
            ui.processing_kind_var.set('music')
            ui._on_processing_kind_change()
            self.assertFalse(ui.reduce_var.get())
            self.assertFalse(ui.guard_var.get())
            self.assertEqual(ui.metric_var.get(), 'integrated')
            self.assertEqual(ui.bus_targets, {'Shared Bus': '-26'})
            ui.metric_var.set('momentary')
            ui._on_metric_change()
            self.assertEqual(ui.bus_targets, {'Shared Bus': '-22'})
            stored = processing.load_profiles(self.folder)
            self.assertEqual(stored['sound']['targets']['momentary'], {'Shared Bus': '-18'})
            self.assertTrue(stored['sound']['reduce_only'])
            self.assertTrue(stored['sound']['peak_guard'])
            self.assertFalse(stored['music']['peak_guard'])
            ui._invalidate_preview.assert_called()
            ui.working = True
            ui.processing_kind_var.set('sound')
            ui._on_processing_kind_change()
            self.assertEqual(ui.processing_kind_var.get(), 'music')

    def test_invalid_preferences_fall_back_to_category_defaults(self):
        path = self.folder / 'processing_config.json'
        for payload in ['{', 'null', '{"schema": 1, "profiles": []}']:
            path.write_text(payload, encoding='utf-8')
            self.assertEqual(processing.load_profiles(self.folder), processing.defaults())


class Var:
    def __init__(self, value): self.value = value
    def get(self): return self.value
    def set(self, value): self.value = value


@unittest.skipUnless(os.environ.get('WWISE_UI_LAYOUT_TESTS') == '1', 'Tk checks run on isolated CI only')
class ProcessingLayoutTests(unittest.TestCase):
    def test_category_options_layout_targets_and_busy_lock(self):
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch.object(app, 'BASE', temp.name):
            ui = app.App(root, check_updates=False)
            ui.pipe = Mock(client=object(), has_undo=lambda: False, excluded_objects=[])
            ui._set_buttons_working(False)
            self.assertEqual(ui.processing_kind_var.get(), '')
            self.assertEqual(str(ui.btn_read['state']), 'disabled')
            self.assertEqual(ui.processing_options.winfo_manager(), '')
            for kind in ('music', 'sound'):
                ui.processing_kind_var.set(kind)
                self.assertEqual(ui.reduce_var.get(), kind == 'music')
                self.assertEqual(ui.music_options.winfo_manager(), 'pack' if kind == 'music' else '')
                self.assertIn(processing.KINDS[kind], ui.processing_summary_var.get())
                self.assertEqual(str(ui.btn_read['state']), 'normal')
                self.assertEqual(str(ui.btn_measure['state']), 'disabled')
                for geometry in ('1040x680', '1280x820', '1600x940'):
                    root.geometry(geometry)
                    root.deiconify()
                    root.update()
                    self.assertTrue(ui.processing_options.winfo_ismapped())
                    self.assertLess(ui.processing_hint.winfo_y(), ui.processing_options.winfo_y())
                    for button in (ui.btn_measure, ui.btn_apply, ui.reduce_chk, ui.normalize_radio):
                        self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
                        self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                ui._handle_msg(('selection', 20, [('Shared Bus', 20)], [('SFX', 20)], 20, 'object'))
                ui._set_buttons_working(False)
                self.assertEqual(str(ui.btn_measure['state']), 'normal')
                ui.has_plan = ui.has_preview = True
            ui._target_entries['Shared Bus'].set('-18')
            ui.processing_kind_var.set('music')
            self.assertFalse(ui.has_selection or ui.has_plan or ui.has_preview)
            ui._handle_msg(('selection', 20, [('Shared Bus', 20)], [('SFX', 20)], 20, 'object'))
            ui.metric_var.set('integrated')
            ui._target_entries['Shared Bus'].set('-26')
            ui.processing_kind_var.set('sound')
            ui._handle_msg(('selection', 20, [('Shared Bus', 20)], [('SFX', 20)], 20, 'object'))
            self.assertEqual(ui.metric_var.get(), 'momentary')
            self.assertEqual(ui._target_entries['Shared Bus'].get(), '-18')
            ui.processing_kind_var.set('music')
            ui._handle_msg(('selection', 20, [('Shared Bus', 20)], [('SFX', 20)], 20, 'object'))
            self.assertEqual(ui.metric_var.get(), 'integrated')
            self.assertEqual(ui._target_entries['Shared Bus'].get(), '-26')
            ui._set_buttons_working(True)
            ui.processing_kind_var.set('sound')
            self.assertEqual(ui.processing_kind_var.get(), 'music')
            self.assertEqual(str(ui.reduce_chk['state']), 'disabled')
            self.assertEqual(str(ui.normalize_radio['state']), 'disabled')
            self.assertEqual(str(ui.music_level_combo['state']), 'disabled')


if __name__ == '__main__': unittest.main()
