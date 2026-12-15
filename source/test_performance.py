"""Cache correctness and UI queue behavior without native windows or Wwise."""
import os
from pathlib import Path
import queue
import tempfile
import unittest
from unittest.mock import Mock, patch

import app
import audio_cache
from pipeline import Pipeline, WaapiError, _parse_m_frames, _parse_integrated, _parse_true_peak


def result(**changes):
    return dict(max_m=-18.125, integrated=-21.375, peak=-9.0, dur=2.0,
                padded=False, pad_bias=None, **changes)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.wav = self.folder / 'voice.wav'
        self.wav.write_bytes(b'audio')
        self.engine = self.folder / 'ffmpeg.exe'
        self.engine.write_bytes(b'engine')
        env = patch.dict(os.environ, {'WWISE_AUDIO_CACHE_PATH': str(self.folder / 'cache.sqlite3')})
        env.start()
        self.addCleanup(env.stop)

    def pipeline(self, count=1):
        pipe = Pipeline(log=lambda *_: None)
        pipe.ffmpeg = str(self.engine)
        pipe.mode = 'perlang'
        pipe.medias = [dict(media_id=str(i), wav_path=str(self.wav), lang='en-US')
                       for i in range(count)]
        self.addCleanup(pipe.disconnect)
        return pipe

    def test_duplicate_sources_decode_once_and_map_every_id(self):
        pipe = self.pipeline(20)
        with patch.object(Pipeline, '_measure_one', return_value=result()) as decode:
            values = pipe.measure()
        self.assertEqual(decode.call_count, 1)
        self.assertEqual(values, {str(i): -18.125 for i in range(20)})
        self.assertEqual(pipe.measurement_stats, dict(sources=20, unique_files=1,
                                                     cache_hits=0, decoded_files=1))

    def test_persistent_cache_reuses_both_metrics_across_instances(self):
        pipe = self.pipeline()
        with patch.object(Pipeline, '_measure_one', return_value=result()) as decode:
            self.assertEqual(pipe.measure(), {'0': -18.125})
            pipe.disconnect()
            other = self.pipeline()
            self.assertEqual(other.measure(metric='integrated'), {'0': -21.375})
            self.assertEqual(other.measure(), {'0': -18.125})
        self.assertEqual(decode.call_count, 1)
        self.assertEqual(other.measurement_stats['cache_hits'], 1)

    def test_file_and_engine_changes_invalidate_cache(self):
        pipe = self.pipeline()
        with patch.object(Pipeline, '_measure_one', return_value=result()) as decode:
            pipe.measure()
            self.wav.write_bytes(b'new audio')
            pipe.measure()
            self.engine.write_bytes(b'new engine')
            pipe.measure()
        self.assertEqual(decode.call_count, 3)

    def test_padding_does_not_leak_into_raw_metric_or_other_padding(self):
        raw = result()
        raw.update(max_m=None, integrated=-25.0, dur=.2)
        padded = dict(raw, max_m=-20.0, padded=True, pad_bias=-3.01,
                      _raw_measurement=dict(raw))
        pipe = self.pipeline()
        with patch.object(Pipeline, '_measure_one', side_effect=lambda *_: dict(padded)) as decode:
            self.assertEqual(pipe.measure(pad_short=True), {'0': -20.0})
            self.assertEqual(pipe.measure(pad_short=True), {'0': -20.0})
            self.assertEqual(pipe.measure(metric='integrated'), {'0': -25.0})
            self.assertEqual(pipe.measure(pad_short=False), {'0': None})
            pipe.measure(pad_short=True, pad_to=2.0)
        self.assertEqual(decode.call_count, 2)

    def test_failure_is_not_cached(self):
        pipe = self.pipeline()
        failed = dict(max_m=None, integrated=None, error='decoder unavailable')
        with patch.object(Pipeline, '_measure_one', side_effect=[failed, result()]) as decode:
            self.assertEqual(pipe.measure(), {'0': None})
            self.assertEqual(pipe.measure(), {'0': -18.125})
        self.assertEqual(decode.call_count, 2)

    def test_corrupt_and_unwritable_cache_fail_open(self):
        for filename in ['bad.sqlite3', 'directory']:
            target = self.folder / filename
            if filename == 'directory': target.mkdir()
            else: target.write_bytes(b'not a sqlite database')
            with patch.dict(os.environ, {'WWISE_AUDIO_CACHE_PATH': str(target)}), \
                 patch.object(Pipeline, '_measure_one', return_value=result()) as decode:
                self.assertEqual(self.pipeline().measure(), {'0': -18.125})
            self.assertEqual(decode.call_count, 1)

    def test_file_drift_during_measurement_blocks_results(self):
        pipe = self.pipeline()
        def changed(*_):
            self.wav.write_bytes(b'changed during decoding')
            return result()
        with patch.object(Pipeline, '_measure_one', side_effect=changed):
            with self.assertRaisesRegex(WaapiError, '测量期间'):
                pipe.measure()

    def test_file_drift_after_cached_preview_blocks_write(self):
        pipe = self.pipeline()
        with patch.object(Pipeline, '_measure_one', return_value=result()):
            pipe.measure()
        pipe.measure()
        pipe.plan = [dict(id='0')]
        pipe._apply_perlang = Mock()
        self.wav.write_bytes(b'changed after preview')
        with self.assertRaisesRegex(WaapiError, '预览后音频文件已更改'):
            pipe.apply()
        pipe._apply_perlang.assert_not_called()

    def test_no_writable_route_or_gain_is_cached(self):
        pipe = self.pipeline()
        with patch.object(Pipeline, '_measure_one', return_value=result()):
            pipe.measure()
        cache = pipe._audio_cache
        values = [row[0] for row in cache.db.execute('SELECT value FROM measurements')]
        for value in values:
            self.assertNotIn('bus_gain', value)
            self.assertNotIn('makeup_gain', value)
        key = audio_cache.MeasurementCache.key(audio_cache.fingerprint(self.wav),
                                               audio_cache.engine_identity(self.engine))
        cache.put(key, dict(max_m=float('nan'), integrated=-18))
        self.assertEqual(cache.get(key)['max_m'], -18.125)


class QueueTests(unittest.TestCase):
    def ui(self):
        ui = app.App.__new__(app.App)
        ui.q, ui.root = queue.Queue(), Mock()
        ui.events = []
        ui._append_logs = lambda values: ui.events.append(('logs', list(values)))
        ui._append_log = lambda value: ui.events.append(('error', value))
        ui._handle_msg = lambda value: ui.events.append(value)
        return ui

    def test_coalesces_progress_and_preserves_control_order(self):
        ui = self.ui()
        for value in [('log', 'first'), ('progress', 1, 3, 'measure'),
                      ('log', 'second'), ('progress', 2, 3, 'measure'),
                      ('done',), ('log', 'third')]: ui.q.put(value)
        ui._poll_queue()
        self.assertEqual(ui.events, [('logs', ['first', 'second']),
                                    ('progress', 2, 3, 'measure'), ('done',),
                                    ('logs', ['third'])])
        self.assertEqual(ui.root.after.call_args.args[0], 16)

    def test_queue_budget_yields_and_resumes(self):
        ui = self.ui()
        for i in range(1000): ui.q.put(('log', str(i)))
        with patch.object(app.time, 'perf_counter', return_value=0): ui._poll_queue()
        self.assertEqual(ui.q.qsize(), 488)
        self.assertEqual(ui.root.after.call_args.args[0], 1)
        with patch.object(app.time, 'perf_counter', return_value=0): ui._poll_queue()
        self.assertEqual(sum(len(e[1]) for e in ui.events), 1000)
        self.assertEqual(ui.root.after.call_args.args[0], 16)

    def test_message_error_does_not_break_after_chain(self):
        ui = self.ui()
        ui._handle_msg = Mock(side_effect=[RuntimeError('bad message'), None])
        ui.q.put(('control',))
        ui.q.put(('control',))
        ui._poll_queue()
        self.assertEqual(ui._handle_msg.call_count, 2)
        self.assertEqual(ui.events[0][0], 'error')
        ui.root.after.assert_called_once()

    def test_time_budget_leaves_work_for_next_poll(self):
        ui = self.ui()
        ui.q.put(('log', 'one'))
        ui.q.put(('log', 'two'))
        with patch.object(app.time, 'perf_counter', side_effect=[0, 0, .009]): ui._poll_queue()
        self.assertEqual(ui.q.qsize(), 1)
        self.assertEqual(ui.events, [('logs', ['one'])])

    def test_broken_progress_does_not_drop_completion_or_idle(self):
        ui = self.ui()
        def handle(value):
            if value[0] == 'progress': raise RuntimeError('progress widget unavailable')
            ui.events.append(value)
        ui._handle_msg = handle
        for value in [('progress', 1, 1, 'measure'), ('plan_ready', 12, 0), ('idle',)]:
            ui.q.put(value)
        ui._poll_queue()
        self.assertEqual([e for e in ui.events if e[0] != 'error'], [('plan_ready', 12, 0), ('idle',)])
        self.assertEqual(sum(e[0] == 'error' for e in ui.events), 1)
        ui.root.after.assert_called_once()

    def test_broken_log_widget_does_not_drop_controls(self):
        ui = self.ui()
        ui._append_logs = Mock(side_effect=RuntimeError('log widget unavailable'))
        for value in [('log', 'first'), ('reset_preview',), ('idle',)]: ui.q.put(value)
        ui._poll_queue()
        self.assertEqual([e for e in ui.events if e[0] != 'error'], [('reset_preview',), ('idle',)])
        self.assertEqual(ui._append_logs.call_count, 1)
        ui.root.after.assert_called_once()


class ParserTests(unittest.TestCase):
    def test_silent_nonfinite_meter_values_are_unmeasurable(self):
        output = 'lavfi.r128.M=-inf\nlavfi.r128.I=-inf\nTrue peak:\n  Peak: -inf dBFS\n'
        self.assertEqual(_parse_m_frames(output), [])
        self.assertIsNone(_parse_integrated(output))
        self.assertIsNone(_parse_true_peak(output))

    def test_finite_values_keep_precision_and_ignore_invalid_frames(self):
        output = ('lavfi.r128.M=-inf\nlavfi.r128.M=-18.123\n'
                  'lavfi.r128.I=-2.1234e1\nTrue peak:\n Peak: -3.2 dBFS\n')
        self.assertEqual(_parse_m_frames(output), [-18.123])
        self.assertEqual(_parse_integrated(output), -21.234)
        self.assertEqual(_parse_true_peak(output), -3.2)


if __name__ == '__main__': unittest.main()
