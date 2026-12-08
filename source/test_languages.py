"""Language filtering of routed Output, shared Make-Up Gain, and UI wiring; no GUI."""
import copy
import os
from pathlib import Path
from queue import Queue
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import app
from pipeline import Pipeline, WaapiError


class LanguageProject:
    def __init__(self, folder):
        self.folder, self.writes, self.measured = folder, [], []
        self.objects = {
            'owner': dict(id='owner', name='Segment', type='MusicSegment', Volume=1, MakeUpGain=2),
            'bus': dict(id='bus', name='Voice', type='Bus', Volume=1, BusVolume=-5, MakeUpGain=0),
        }
        for oid, kind, parent, volume, gain in [('one', 'MusicTrack', 'owner', 2, 1),
                                              ('two', 'MusicTrack', 'owner', 0, 0),
                                              ('sfx', 'Sound', None, 0, 0)]:
            self.objects[oid] = dict(id=oid, name=oid, type=kind, Volume=volume, MakeUpGain=gain,
                                    parent={'id': parent} if parent else None,
                                    OutputBus={'id': 'bus', 'name': 'Voice'})
        self.levels = {}
        for sid, owner, lang, level, gain in [('zh', 'one', 'zh-CN', -25, 0),
                                            ('en', 'one', 'en-US', -10, 3),
                                            ('en2', 'two', 'en-US', -12, 0),
                                            ('fx', 'sfx', 'SFX', -18, 0)]:
            path = folder / 'Originals' / ('SFX' if lang == 'SFX' else 'Voices')
            if lang != 'SFX':
                path /= lang
            path.mkdir(parents=True, exist_ok=True)
            wav = path / (sid + '.wav')
            wav.touch()
            self.levels[str(wav)] = level
            self.objects[sid] = dict(id=sid, name=sid, type='AudioFileSource',
                parent={'id': owner}, originalFilePath=str(wav), VolumeOffset=gain)

    def call(self, uri, args):
        if uri.endswith('.set'):
            self.writes.append(copy.deepcopy(args))
            for obj in args['objects']:
                assert set(obj) == {'object', '@MakeUpGain'}
                self.objects[obj['object']]['MakeUpGain'] = obj['@MakeUpGain']
            return {}
        ids = args['from']['id']
        children = (args.get('transform') or [{}])[0].get('select') == ['children']
        rows = ([o for o in self.objects.values() if (o.get('parent') or {}).get('id') in ids]
                if children else [self.objects[i] for i in ids if i in self.objects])
        fields = args['options']['return']
        return {'return': [{k: copy.deepcopy(v) for k, v in row.items() if k in fields} for row in rows]}

    def pipeline(self, level='track'):
        pipe = Pipeline(log=lambda *_: None)
        pipe._call = self.call
        pipe.sounds = [self.objects[i] for i in ['one', 'two', 'sfx']]
        pipe.music_write_level = level
        def scope():
            owners = ({i: self.objects['owner'] for i in ['one', 'two']} if level != 'track' else {})
            return pipe.sounds, owners, []
        pipe._music_write_scope = scope
        pipe.undo_file = str(self.folder / 'undo.json')
        def measure(wav, *_):
            self.measured.append(wav)
            return dict(max_m=self.levels[wav], integrated=self.levels[wav], peak=-12,
                        padded=False, dur=4, pad_bias=0, error=None)
        pipe._measure_one = measure
        pipe.collect_routing()
        return pipe


class LanguageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = LanguageProject(Path(self.tmp.name))
        self.env = patch.dict(os.environ, {'X3_WAAPI_STATE_DIR': str(Path(self.tmp.name) / 'records')})
        self.env.start()
        self.addCleanup(self.env.stop)

    def plan(self, pipe, languages=None, metric='integrated', peak_guard=False):
        pipe.measure(languages=languages, metric=metric)
        return pipe.make_plan({'Voice': -24}, peak_guard=peak_guard, reduce_only=True)

    def test_language_inventory_and_default_all(self):
        pipe = self.project.pipeline()
        self.assertEqual(dict(pipe.available_languages()), {'zh-CN': 1, 'en-US': 2, 'SFX': 1})
        for metric in ['momentary', 'integrated']:
            row = next(r for r in self.plan(pipe, metric=metric) if r['id'] == 'one')
            self.assertEqual(row['lang'], 'en-US')
            self.assertEqual(row['current_output_lufs'], -5)
            self.assertEqual(row['new_makeup_gain'], -18)
            self.assertEqual(row['output_lufs'], -24)

    def test_selected_language_changes_output_and_keeps_full_sources(self):
        for metric in ['momentary', 'integrated']:
            pipe = self.project.pipeline()
            before = copy.deepcopy(pipe.rows[0]['sources'])
            rows = self.plan(pipe, ['zh-CN'], metric)
            self.assertEqual([r['id'] for r in rows], ['one'])
            row = rows[0]
            self.assertEqual((row['lang'], row['current_output_lufs'], row['new_makeup_gain']), ('zh-CN', -23, 0))
            self.assertEqual(row['sources'], before)
            self.assertEqual(row['measured_source_count'], 1)
            self.assertTrue(all('zh-CN' in wav for wav in self.project.measured[-1:]))
            self.assertEqual({name for name, why in pipe.skipped if '所选语言' in why}, {'two', 'sfx'})
            self.project.measured.clear()

    def test_sfx_unknown_and_no_matching_language(self):
        pipe = self.project.pipeline()
        self.assertEqual([r['id'] for r in self.plan(pipe, ['SFX'])], ['sfx'])
        self.assertEqual(self.plan(pipe, ['ja-JP']), [])
        self.assertTrue(all('没有所选语言' in why for _, why in pipe.skipped))
        source = self.project.objects['fx']
        unknown = Path(self.tmp.name) / 'unknown.wav'
        unknown.touch()
        source['originalFilePath'] = str(unknown)
        self.project.levels[str(unknown)] = -18
        pipe.collect_routing()
        self.assertIn('未识别语言', dict(pipe.available_languages()))
        self.assertEqual([r['id'] for r in self.plan(pipe, ['未识别语言'])], ['sfx'])

    def test_makeup_only_and_exact_undo(self):
        pipe = self.project.pipeline()
        self.plan(pipe, ['zh-CN'])
        before = copy.deepcopy(self.project.objects)
        self.assertEqual(pipe.apply(), (1, []))
        self.assertEqual({i for i in before if before[i] != self.project.objects[i]}, {'one'})
        self.assertEqual(pipe.revert(), 1)
        self.assertEqual(self.project.objects, before)

    def test_shared_music_levels_ignore_unmatched_members_but_validate_all(self):
        for level in ['segment', 'container']:
            pipe = self.project.pipeline(level)
            row = self.plan(pipe, ['zh-CN'])[0]
            self.assertEqual((row['id'], row['member_count'], row['measured_member_count']), ('owner', 2, 1))
            self.assertEqual({r['id'] for r in row['scope_snapshot']}, {'one', 'two'})
            self.assertEqual(row['new_makeup_gain'], 1)
            before = copy.deepcopy(self.project.objects)
            self.assertEqual(pipe.apply(), (1, []))
            self.assertEqual({i for i in before if before[i] != self.project.objects[i]}, {'owner'})
            pipe.revert()
            self.assertEqual(self.plan(pipe, ['ja-JP']), [])

    def test_selected_missing_source_blocks_owner_unselected_missing_does_not(self):
        pipe = self.project.pipeline('segment')
        Path(self.project.objects['en2']['originalFilePath']).unlink()
        self.assertTrue(self.plan(pipe, ['zh-CN']))
        Path(self.project.objects['zh']['originalFilePath']).unlink()
        self.assertEqual(self.plan(pipe, ['zh-CN']), [])
        self.assertIn('跳过整个', pipe.skipped[0][1])

    def test_stale_full_source_scope_and_filter_block_writes(self):
        for level in ['track', 'segment', 'container']:
            for change in ['unselected_source', 'language_filter']:
                pipe = self.project.pipeline(level)
                self.plan(pipe, ['zh-CN'])
                if change == 'unselected_source':
                    self.project.objects['en']['VolumeOffset'] += 1
                else:
                    pipe.measurement_languages = ('en-US',)
                with self.assertRaises(WaapiError):
                    pipe.apply()
                self.assertEqual(self.project.writes, [])
        pipe = self.project.pipeline('segment')
        self.plan(pipe, ['zh-CN'])
        self.project.objects['two']['Volume'] += 1
        with self.assertRaises(WaapiError):
            pipe.apply()

    def test_ui_read_and_measure_pass_language_filter(self):
        pipe = self.project.pipeline()
        def read_music():
            pipe.sounds = [s for s in pipe.sounds if s['type'] == 'MusicTrack']
            pipe.selection_processing_kind = 'music'
            return pipe.sounds
        pipe.read_selection = read_music
        value = lambda x: SimpleNamespace(get=lambda: x)
        ui = SimpleNamespace(working=False, has_selection=True, pipe=pipe, q=Queue(), log=lambda *_: None,
            processing_kind_var=value('music'), mode_var=value('object'),
            music_level_var=value('track'), pad_var=value(False), guard_var=value(False),
            metric_var=value('integrated'), reduce_var=value(True), lang_vars={
                'zh-CN': value(True), 'en-US': value(False), 'SFX': value(False)},
            _invalidate_preview=lambda *_: None, _set_buttons_working=lambda *_: None,
            _status=lambda *_: None, _collect_targets=lambda: {'Voice': -24})
        ui._checked_langs = lambda: app.App._checked_langs(ui)
        class ImmediateThread:
            def __init__(self, target, **_): self.target = target
            def start(self): self.target()
        with patch.object(app, 'threading', SimpleNamespace(Thread=ImmediateThread)):
            app.App.on_read(ui)
            item = ui.q.get_nowait()
            self.assertEqual(item[0], 'selection')
            self.assertEqual(dict(item[3]), {'zh-CN': 1, 'en-US': 2})
            ui.has_selection = True  # The UI marks it ready after receiving the selection result.
            app.App.on_measure(ui)
        self.assertEqual(pipe.measurement_languages, ('zh-CN',))
        self.assertEqual([r['id'] for r in pipe.plan], ['one'])
        self.assertEqual(pipe.plan[0]['current_output_lufs'], -23)
        ui.lang_vars = {'zh-CN': value(False), 'en-US': value(False)}
        self.assertEqual(ui._checked_langs(), [])  # Cleared selection must not process all languages.


@unittest.skipUnless(os.environ.get('WWISE_UI_LAYOUT_TESTS') == '1', 'Tk checks run on isolated CI only')
class LanguageLayoutTests(unittest.TestCase):
    def test_language_section_stays_visible_reflows_and_invalidates_preview(self):
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        with patch.object(app, 'BASE', temporary.name):
            ui = app.App(root, check_updates=False)
        ui.processing_kind_var.set('sound')
        ui.pipe = SimpleNamespace(client=object(), plan=[], unchanged=[], skipped=[],
                                 has_undo=lambda: False, undo_info=lambda: None)
        ui._handle_msg(('selection', 3, [('Voice', 3)], [], 0, 'object'))
        self.assertEqual(ui.language_group.winfo_manager(), 'pack')
        languages = [('Chinese(Simplified)', 10), ('Spanish(Latin America)', 8), ('SFX', 2)]
        ui._handle_msg(('selection', 3, [('Voice', 3)], languages, 20, 'object'))
        self.assertEqual(list(ui.lang_vars), [name for name, _ in languages])
        self.assertEqual({name: var.get() for name, var in ui.lang_vars.items()},
                         {name: name == 'SFX' for name, _ in languages})
        self.assertEqual(ui._checked_langs(), ['SFX'])
        for geometry in ['1040x680', '1280x820', '1600x940']:
            root.geometry(geometry)
            root.deiconify()
            root.update()
            self.assertTrue(ui.language_group.winfo_ismapped())
            self.assertLess(ui.language_group.winfo_y(), ui.target_separator.winfo_y())
            for button in ui._lang_buttons:
                self.assertLessEqual(button.winfo_x() + button.winfo_width(), ui.frm_langs.winfo_width())
            self.assertLessEqual(ui._lang_note.winfo_width(), ui.frm_langs.winfo_width())
        ui.has_plan = ui.has_preview = True
        ui.lang_vars['Chinese(Simplified)'].set(True)
        ui.lang_vars['SFX'].set(False)
        self.assertFalse(ui.has_plan)
        self.assertFalse(ui.has_preview)
        self.assertEqual(ui._checked_langs(), ['Chinese(Simplified)'])
        ui._handle_msg(('selection', 3, [('Voice', 3)], languages, 20, 'object'))
        self.assertEqual(ui._checked_langs(), ['Chinese(Simplified)'])
        ui._set_buttons_working(True)
        self.assertTrue(all(str(button['state']) == 'disabled' for button in ui._lang_buttons))


if __name__ == '__main__':
    unittest.main()
