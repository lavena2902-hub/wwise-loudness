"""Real bundled audio measurement through fake Wwise writes; no native windows.

Set WWISE_FFMPEG_TEST to the exact ffmpeg.exe to exercise the packaged engine.
The project model and all writes are temporary; no live Wwise connection exists.
"""
import array
import copy
import math
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

from openpyxl import load_workbook
from pipeline import Pipeline, WaapiError
import test_processing
import test_language_gain


def wav_bytes(amplitude, duration=1.6):
    samples = array.array('h')
    for index in range(int(48000 * duration)):
        value = amplitude * (math.sin(2 * math.pi * 997 * index / 48000)
                             + .18 * math.sin(2 * math.pi * 3001 * index / 48000))
        samples.extend([round(value * 32767), round(value * .8 * 32767)])
    return samples.tobytes()


def replace_audio(project):
    payloads = {}
    for filename, level in project.levels.items():
        amplitude = min(.55, .23 * 10 ** ((level + 16) / 20))
        payload = payloads.setdefault(level, None)
        if payload is None:
            payload = payloads[level] = wav_bytes(amplitude)
        with wave.open(filename, 'wb') as stream:
            stream.setnchannels(2)
            stream.setsampwidth(2)
            stream.setframerate(48000)
            stream.writeframes(payload)


@unittest.skipUnless(os.environ.get('WWISE_FFMPEG_TEST'), 'Requires an explicit packaged audio engine')
class FunctionalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='wwise-functional-')
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.engine = os.environ['WWISE_FFMPEG_TEST']
        self.assertTrue(Path(self.engine).is_file())
        self.project = test_processing.Project(self.folder)
        replace_audio(self.project)
        env = patch.dict(os.environ, {'X3_WAAPI_STATE_DIR': str(self.folder / 'records'),
                                     'WWISE_AUDIO_CACHE_PATH': str(self.folder / 'measurements.sqlite3')})
        env.start()
        self.addCleanup(env.stop)

    def pipe(self, kind='sound', level='track'):
        pipe = self.project.pipeline(self.folder, kind, level)
        del pipe.__dict__['_measure_one']
        pipe.ffmpeg = self.engine
        self.addCleanup(pipe.disconnect)
        return pipe

    def verify_receipt(self, pipe, count):
        report = pipe.last_write_report
        self.assertEqual(report['status'], 'verified')
        self.assertEqual(len(report['changed_entries']), count)
        self.assertTrue(report['lookup_complete'], report['warnings'])
        book = load_workbook(report['xlsx_path'])
        try:
            self.assertEqual(book.sheetnames, ['事件名单', '修改明细'])
            self.assertEqual(len(list(book['修改明细'].iter_rows(min_row=7))), count)
        finally:
            book.close()

    def test_music_track_only_reduces_ten_and_voice_moves_both_directions(self):
        for metric in ('momentary', 'integrated'):
            for kind, count in [('music', 10), ('sound', 20)]:
                with self.subTest(metric=metric, kind=kind):
                    before = copy.deepcopy(self.project.objects)
                    pipe = self.pipe(kind)
                    pipe.measure(metric=metric)
                    plans = pipe.make_plan({'Shared Bus': -24}, peak_guard=False,
                                           reduce_only=kind == 'music')
                    self.assertEqual(len(plans), count)
                    if kind == 'music':
                        self.assertEqual(len(pipe.unchanged), 10)
                    else:
                        self.assertEqual(sum(p['new_makeup_gain'] > p['makeup_gain'] for p in plans), 10)
                    self.assertTrue(all(abs(p['output_lufs'] + 24) < .051 for p in plans))
                    self.assertEqual(pipe.apply(), (count, []))
                    self.assertTrue(all(set(w) == {'object', '@MakeUpGain'} for w in self.project.writes[-count:]))
                    self.verify_receipt(pipe, count)
                    self.assertEqual(pipe.revert(), count)
                    self.assertEqual(self.project.objects, before)

    def test_music_segment_and_container_write_exact_selected_level(self):
        for level, kind, count in [('segment', 'MusicSegment', 10),
                                   ('container', 'MusicPlaylistContainer', 1)]:
            with self.subTest(level=level):
                before = copy.deepcopy(self.project.objects)
                pipe = self.pipe('music', level)
                pipe.measure(metric='integrated')
                plans = pipe.make_plan({'Shared Bus': -24}, peak_guard=False, reduce_only=True)
                self.assertEqual(len(plans), count)
                self.assertTrue(all(self.project.objects[p['id']]['type'] == kind for p in plans))
                self.assertEqual(pipe.apply(), (count, []))
                self.verify_receipt(pipe, count)
                self.assertEqual(pipe.revert(), count)
                self.assertEqual(self.project.objects, before)

    def test_four_language_targets_real_measure_write_excel_and_exact_undo(self):
        case = test_language_gain.LanguageGainTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        replace_audio(case.project)
        self.project, self.folder = case.project, case.folder
        original_files = {path: Path(path).read_bytes() for path in self.project.levels}
        for metric in ('momentary', 'integrated'):
            with self.subTest(metric=metric):
                before = copy.deepcopy(self.project.objects)
                pipe = self.pipe()
                pipe.mode = 'perlang'
                pipe.collect_medias()
                languages = list(test_language_gain.TARGETS)
                pipe.measure(metric=metric, languages=languages)
                plans = pipe.make_plan(test_language_gain.TARGETS, peak_guard=False)
                self.assertEqual(len(plans), 80)
                self.assertTrue(all(abs(p['output_lufs'] - test_language_gain.TARGETS[p['lang']]) < .051
                                    for p in plans))
                self.assertEqual(pipe.apply(), (80, []))
                self.assertTrue(all(set(w) == {'object', '@VolumeOffset'} for w in self.project.writes[-80:]))
                self.verify_receipt(pipe, 80)
                pipe.collect_medias()
                pipe.measure(metric=metric, languages=languages)
                self.assertEqual(pipe.measurement_stats['decoded_files'], 0)
                self.assertEqual(pipe.measurement_stats['cache_hits'], 80)
                pipe.make_plan(test_language_gain.TARGETS, peak_guard=False)
                self.assertTrue(all(abs(p['current_output_lufs'] - test_language_gain.TARGETS[p['lang']]) < .051
                                    for p in pipe.unchanged))
                self.assertEqual(pipe.revert(), 80)
                self.assertEqual(self.project.objects, before)
        self.assertTrue(all(Path(path).read_bytes() == content for path, content in original_files.items()))

    def test_reset_probability_reports_and_undo(self):
        self.project.selected = ['sound0', 'sound1']
        self.project.objects['action'].update(target={'id': 'sound0'}, Probability=100)
        pipe = self.pipe()
        before = copy.deepcopy(self.project.objects)
        entries, skipped = pipe.reset_gain_plan(['MakeUpGain', 'Volume'])
        self.assertEqual(len(entries), 2)
        self.assertEqual(len(skipped), 2)
        self.assertEqual(pipe._write_verified(entries), (2, []))
        self.verify_receipt(pipe, 2)
        self.assertEqual(pipe.revert(), 2)
        self.assertEqual(self.project.objects, before)
        entries = pipe.probability_plan(35)
        self.assertEqual(len(entries), 1)
        self.assertEqual(pipe._write_verified(entries, 'Probability'), (1, []))
        self.assertEqual(self.project.objects['action']['Probability'], 35)
        self.verify_receipt(pipe, 1)
        self.assertEqual(pipe.revert(), 1)
        self.assertEqual(self.project.objects, before)

    def test_real_measure_cache_keeps_routes_fresh_and_blocks_file_drift(self):
        pipe = self.pipe()
        pipe.measure()
        pipe.make_plan({'Shared Bus': -24}, peak_guard=False)
        original = pipe.plan[0]['current_output_lufs']
        self.project.objects['bus']['BusVolume'] += 3
        pipe.collect_routing()
        pipe.measure()
        pipe.make_plan({'Shared Bus': -24}, peak_guard=False)
        self.assertEqual(pipe.measurement_stats['decoded_files'], 0)
        self.assertAlmostEqual(pipe.plan[0]['current_output_lufs'], original + 3, places=3)
        path = pipe.plan[0]['wav_path']
        with open(path, 'ab') as stream:
            stream.write(b'changed after preview')
        with self.assertRaisesRegex(WaapiError, '预览后音频文件已更改'):
            pipe.apply()
        self.assertEqual(self.project.writes, [])

    def test_short_audio_and_silence_on_packaged_engine(self):
        pipe = self.pipe()
        for name, amplitude, duration in [('short.wav', .2, .1), ('silence.wav', 0, .7)]:
            path = self.folder / name
            with wave.open(str(path), 'wb') as stream:
                stream.setnchannels(2)
                stream.setsampwidth(2)
                stream.setframerate(48000)
                stream.writeframes(wav_bytes(amplitude, duration))
            value = pipe._measure_one(str(path), pad_short=True)
            self.assertFalse(value.get('error'), value)
            if name == 'short.wav':
                self.assertTrue(value['padded'])
                self.assertIsNotNone(value['max_m'])
            else:
                self.assertIsNone(value['max_m'])
                self.assertIsNone(value['integrated'])


if __name__ == '__main__': unittest.main(verbosity=2)
