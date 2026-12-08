"""Large write previews and cancellation; local runs use no native UI."""
import os
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import app
import change_preview as preview


class Widget:
    def __init__(self, parent=None, **options):
        self.parent, self.options, self.children = parent, options, []
        self.bindings, self.rows, self.packing, self.destroy_count = {}, {}, None, 0
        if parent is not None: parent.children.append(self)
    def pack(self, **options): self.packing = options
    def grid(self, **options): self.grid_options = options
    def configure(self, **options): self.options.update(options)
    def bind(self, name, callback): self.bindings[name] = callback
    def protocol(self, name, callback): self.bindings[name] = callback
    def destroy(self): self.destroy_count += 1
    def geometry(self, value): self.position = value
    def minsize(self, *value): self.minimum = value
    def title(self, value): self.caption = value
    def withdraw(self): pass
    def deiconify(self): pass
    def lift(self): pass
    def transient(self, parent): pass
    def resizable(self, *value): pass
    def focus_set(self): pass
    def rowconfigure(self, *args, **kwargs): pass
    def columnconfigure(self, *args, **kwargs): pass
    def heading(self, *args, **kwargs): pass
    def column(self, *args, **kwargs): pass
    def yview(self, *args): pass
    def xview(self, *args): pass
    def set(self, *args): pass
    def insert(self, *args, values): self.rows[str(len(self.rows))] = values
    def selection(self): return list(self.rows)[:1]
    def item(self, key, field): return self.rows[key]
    def winfo_rootx(self): return 1100
    def winfo_rooty(self): return 620


class Var:
    def __init__(self, value): self.value = value
    def set(self, value): self.value = value


def entries(count):
    return [dict(id=str(i), name='\\Actor-Mixer Hierarchy\\' + ('长名称' * 30) + str(i),
                 prop='MakeUpGain', old=-6.7, new=0) for i in range(count)]


class PreviewTests(unittest.TestCase):
    def dialog(self, values, skipped=()):
        root = Widget()
        accept, close = Mock(), Mock()
        with patch.object(preview.tk, 'Toplevel', Widget), patch.object(preview.tk, 'StringVar', Var), \
             patch.multiple(preview.ttk, **{name: Widget for name in ('Frame', 'Button', 'Label', 'Entry', 'Treeview', 'Scrollbar')}), \
             patch.object(preview, 'work_area', return_value=(0, 0, 1366, 728)):
            dialog = preview.ChangePreviewDialog(root, '增益归零预览', values, skipped, accept, close)
        return dialog, accept, close

    def test_small_work_areas_high_scaling_and_second_monitor(self):
        for bounds in [(0, 0, 1366, 728), (0, 0, 1024, 536), (0, 0, 640, 360),
                       (-1920, -20, 0, 1040), (1920, 0, 3200, 680)]:
            geometry, minimum = preview.fit_window((780, 460), (420, 280), bounds,
                                                   (bounds[2] - 10, bounds[3] - 10))
            width, height, x, y = geometry
            self.assertGreaterEqual(x, bounds[0])
            self.assertGreaterEqual(y, bounds[1])
            self.assertLessEqual(x + width + 16, bounds[2])
            self.assertLessEqual(y + height + 48, bounds[3])
            self.assertLessEqual(minimum[0], width)
            self.assertLessEqual(minimum[1], height)

    def test_two_thousand_rows_do_not_grow_dialog_and_footer_reserved_first(self):
        small, _, _ = self.dialog(entries(1))
        large, accept, close = self.dialog(entries(2000), [('已为零', 'MakeUpGain 已为 0')] * 1000)
        self.assertEqual(small.position if hasattr(small, 'position') else small.window.position,
                         large.window.position)
        self.assertEqual(len(large.tree.rows), 3000)
        self.assertEqual(large.tree.options['height'], 8)
        self.assertEqual(large.footer.parent.children[0], large.footer)
        self.assertEqual(large.footer.packing['side'], 'bottom')
        self.assertIn('<Escape>', large.window.bindings)
        self.assertIn('WM_DELETE_WINDOW', large.window.bindings)
        accept.assert_not_called()
        large.window.bindings['<Escape>'](None)
        accept.assert_not_called()
        close.assert_called_once()
        self.assertEqual(large.window.destroy_count, 1)

    def test_confirm_once_and_close_unlocks_without_write(self):
        for action in ['accept', 'close', 'window_close']:
            dialog, accept, close = self.dialog(entries(20))
            if action == 'window_close': dialog.window.bindings['WM_DELETE_WINDOW']()
            else: getattr(dialog, action)()
            dialog.accept()
            close.assert_called_once()
            self.assertEqual(accept.call_count, 1 if action == 'accept' else 0)

    def test_no_changes_large_skipped_list_has_close_and_full_details(self):
        dialog, accept, _ = self.dialog([], [('对象' * 80, '增益已为 0')] * 2000)
        self.assertIsNone(dialog.confirm_button)
        self.assertEqual(len(dialog.tree.rows), 2000)
        dialog._select()
        self.assertIn('增益已为 0', dialog.detail.value)
        dialog.close()
        accept.assert_not_called()

    def test_app_reset_never_sends_large_list_to_system_messagebox(self):
        ui = SimpleNamespace(log=Mock(), _show_change_preview=Mock(), _apply_reset=Mock())
        with patch.object(app.messagebox, 'askyesno', side_effect=AssertionError('unbounded messagebox')), \
             patch.object(app.messagebox, 'showinfo', side_effect=AssertionError('unbounded messagebox')):
            app.App._confirm_reset(ui, entries(2000), [('原增益为零', '跳过')] * 1000)
        ui._apply_reset.assert_not_called()
        callback = ui._show_change_preview.call_args.args[3]
        callback()
        ui._apply_reset.assert_called_once()

    def test_app_unlocks_cancel_and_constructor_failure(self):
        ui = SimpleNamespace(root=object(), _set_buttons_working=Mock())
        with patch.object(app, 'ChangePreviewDialog') as factory:
            app.App._show_change_preview(ui, '预览', entries(1), [], Mock())
            ui._set_buttons_working.assert_called_with(True)
            factory.call_args.args[5]()
            ui._set_buttons_working.assert_called_with(False)
            self.assertIsNone(ui._pending_confirmation)
        with patch.object(app, 'ChangePreviewDialog', side_effect=RuntimeError('window failed')):
            with self.assertRaises(RuntimeError):
                app.App._show_change_preview(ui, '预览', entries(1), [], Mock())
        ui._set_buttons_working.assert_called_with(False)

    def test_preview_opens_before_worker_idle_and_retains_operation_lock(self):
        ui = SimpleNamespace(_confirm_reset=Mock(), _confirm_probability=Mock(),
            _set_buttons_working=Mock(), progress=Mock(), lbl_progress=Mock(),
            _pending_confirmation=object())
        app.App._handle_msg(ui, ('reset_preview', entries(1), []))
        ui._confirm_reset.assert_called_once()
        app.App._handle_msg(ui, ('prob_preview', entries(1)))
        ui._confirm_probability.assert_called_once()
        app.App._handle_msg(ui, ('idle',))
        ui._set_buttons_working.assert_called_with(True)
        ui._pending_confirmation = None
        app.App._handle_msg(ui, ('idle',))
        ui._set_buttons_working.assert_called_with(False)


@unittest.skipUnless(os.environ.get('WWISE_UI_LAYOUT_TESTS') == '1', 'Native layout checks require isolated CI')
class LayoutTests(unittest.TestCase):
    def test_large_list_buttons_keep_their_text_at_small_sizes(self):
        import tkinter as tk
        root = tk.Tk()
        root.withdraw()
        self.addCleanup(root.destroy)
        with patch.object(app, 'BASE', os.path.dirname(__file__)):
            ui = app.App(root, check_updates=False)
        # A transient window cannot map while its owner is withdrawn on Windows.
        # Show the owner on the isolated CI desktop before checking child sizes.
        root.deiconify()
        root.update()
        for scaling in (1.0, 1.5, 2.0, 2.5):
            root.tk.call('tk', 'scaling', scaling)
            dialog = preview.ChangePreviewDialog(root, '预览', entries(2000), [], Mock(), Mock())
            for size in ('420x280', '640x360', '780x460'):
                dialog.window.geometry(size)
                root.update()
                for button in (dialog.confirm_button, dialog.cancel_button):
                    self.assertGreaterEqual(button.winfo_height(), button.winfo_reqheight())
                    self.assertGreaterEqual(button.winfo_width(), button.winfo_reqwidth())
                    self.assertLessEqual(button.winfo_rooty() + button.winfo_height(),
                                         dialog.window.winfo_rooty() + dialog.window.winfo_height())
            dialog.close()


if __name__ == '__main__': unittest.main()
