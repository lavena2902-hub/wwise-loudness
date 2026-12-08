"""Reset writes, Event Excel receipts and exact undo using a mock Wwise project."""
import copy
import unittest

from openpyxl import load_workbook
from pipeline import WaapiError
import test_processing


class ResetWriteTests(unittest.TestCase):
    setUp = test_processing.ProcessingTests.setUp

    def test_reset_selected_properties_preserves_sources_exports_excel_and_undoes(self):
        self.project.selected = ['sound0', 'track0', 'media_sound0', 'mixed']
        self.project.objects['action']['target'] = {'id': 'sound0'}
        self.project.objects['music-event'] = dict(id='music-event', name='Play Music', type='Event')
        self.project.objects['music-action'] = dict(id='music-action', name='Play', type='Action',
            ActionType=1, parent={'id': 'music-event'}, target={'id': 'container'})
        self.project.objects['sound0']['Volume'] = 3.25
        before = copy.deepcopy(self.project.objects)
        pipe = self.project.pipeline(self.folder, 'sound')
        entries, skipped = pipe.reset_gain_plan(['MakeUpGain', 'Volume'])
        self.assertEqual({(e['id'], e['prop']) for e in entries},
                         {('sound0', 'MakeUpGain'), ('sound0', 'Volume'), ('track0', 'MakeUpGain')})
        self.assertEqual(len(skipped), 3)
        self.assertEqual(self.project.writes, [])
        self.assertEqual(pipe._write_verified(entries), (3, []))
        self.assertEqual(len(self.project.writes), 2)
        for oid, obj in self.project.objects.items():
            if oid not in ('sound0', 'track0'):
                self.assertEqual(obj, before[oid])
        report = pipe.last_write_report
        self.assertEqual(report['status'], 'verified')
        self.assertEqual(len(report['changed_entries']), 3)
        self.assertEqual({event['id'] for event in report['events']}, {'event', 'music-event'})
        self.assertTrue(all(event['object_count'] == 1 for event in report['events']))
        book = load_workbook(report['xlsx_path'])
        try:
            self.assertEqual(book.sheetnames, ['事件名单', '修改明细'])
            self.assertEqual(len(list(book['修改明细'].iter_rows(min_row=7))), 3)
        finally:
            book.close()
        self.assertEqual(pipe.revert(), 3)
        self.assertEqual(self.project.objects, before)

    def test_changed_property_after_reset_preview_blocks_write(self):
        self.project.selected = ['sound0']
        pipe = self.project.pipeline(self.folder, 'sound')
        entries, _ = pipe.reset_gain_plan(['MakeUpGain'])
        self.project.objects['sound0']['MakeUpGain'] = 3
        with self.assertRaisesRegex(WaapiError, '预览后属性发生变化'):
            pipe._write_verified(entries)
        self.assertEqual(self.project.writes, [])


if __name__ == '__main__': unittest.main()
