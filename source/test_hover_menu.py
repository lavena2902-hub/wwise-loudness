"""Menu behavior tests; local runs create no native window or desktop automation.

Set WWISE_UI_LAYOUT_TESTS=1 on the isolated build runner for Tk layout checks.
All actions use fake pipeline data, and no feedback or Wwise writes are sent.
"""
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from hover_menu import HoverMenuBar


class Widget:
    def __init__(self, root=None, disabled=False):
        self.root = root or self
        self.disabled = disabled
        self.visible = False
        self.pressed = False
        self.position = ''
    def instate(self, states): return self.disabled if states == ['disabled'] else False
    def state(self, states): self.pressed = states == ['pressed']
    def withdraw(self): self.visible = False
    def deiconify(self): self.visible = True
    def lift(self): pass
    def update_idletasks(self): pass
    def winfo_exists(self): return True
    def winfo_reqwidth(self): return 220
    def winfo_reqheight(self): return 140
    def winfo_rootx(self): return 20
    def winfo_rooty(self): return 30
    def winfo_width(self): return 1040
    def winfo_height(self): return 32 if self.root is not self else 680
    def winfo_toplevel(self): return self.root
    def focus_set(self): self.root.focus = self
    def geometry(self, value): self.position = value


class Root(Widget):
    def __init__(self):
        super().__init__()
        self.focus = Widget(self)
        self.time = 0
        self.sequence = 0
        self.pending = {}
    def focus_get(self): return self.focus
    def after(self, delay, callback):
        self.sequence += 1
        self.pending[self.sequence] = (self.time + delay, callback)
        return self.sequence
    def after_cancel(self, token): self.pending.pop(token, None)
    def after_idle(self, callback): return self.after(0, callback)
    def advance(self, delay):
        end = self.time + delay
        while self.pending:
            token, (due, callback) = min(self.pending.items(), key=lambda entry: entry[1][0])
            if due > end: break
            self.time = due
            self.pending.pop(token)
            callback()
        self.time = end


def menu_fixture():
    root = Root()
    menu = HoverMenuBar.__new__(HoverMenuBar)
    menu.root = root
    menu.active = menu._open_timer = menu._close_timer = menu._previous_focus = None
    menu._keyboard = False
    menu.groups = [dict(heading=Widget(root), popup=Widget(root),
                        items=[Widget(root, disabled=True), Widget(root), Widget(root)]) for _ in range(4)]
    return menu, root


class MenuBehaviorTests(unittest.TestCase):
    def test_brief_hover_cancels_without_opening_or_running_action(self):
        menu, root = menu_fixture()
        menu._enter(1)
        root.advance(50)
        menu._leave()
        root.advance(500)
        self.assertIsNone(menu.active)
        self.assertFalse(any(group['popup'].visible for group in menu.groups))

    def test_hover_crosses_into_popup_and_switches_without_stale_close(self):
        menu, root = menu_fixture()
        original = root.focus
        menu._enter(1)
        root.advance(100)
        self.assertEqual(menu.active, 1)
        self.assertIs(root.focus, original)
        menu._leave()
        root.advance(80)
        menu._enter(1)
        root.advance(250)
        self.assertEqual(menu.active, 1)
        menu._enter(3)
        self.assertEqual(menu.active, 3)
        self.assertFalse(menu.groups[1]['popup'].visible)
        menu._leave()
        root.advance(180)
        self.assertIsNone(menu.active)

    def test_disabled_actions_never_run_and_selection_closes_before_action(self):
        menu, root = menu_fixture()
        menu.open(0)
        action = Mock()
        menu.invoke(menu.groups[0]['items'][0], action)
        action.assert_not_called()
        self.assertEqual(menu.active, 0)
        observed = []
        menu.invoke(menu.groups[0]['items'][1], lambda: observed.append(menu.active))
        self.assertEqual(observed, [None])

    def test_keyboard_skips_disabled_rows_wraps_and_restores_input_focus(self):
        menu, root = menu_fixture()
        original = root.focus
        self.assertEqual(menu._key_open(0), 'break')
        items = menu.groups[0]['items']
        self.assertIs(root.focus, items[1])
        menu._move(0, items[1], -1)
        self.assertIs(root.focus, items[2])
        menu._switch(0, -1)
        self.assertEqual(menu.active, 3)
        menu._escape()
        self.assertIs(root.focus, original)

    def test_outside_click_preserves_new_focus_and_resize_hides_popup(self):
        menu, root = menu_fixture()
        menu.open(2, keyboard=True)
        outside = Widget(root)
        outside.focus_set()
        menu._outside_click(SimpleNamespace(widget=outside))
        self.assertIs(root.focus, outside)
        self.assertIsNone(menu.active)
        menu.open(1)
        menu._root_configured(SimpleNamespace(widget=menu.groups[1]['popup']))
        self.assertEqual(menu.active, 1)
        menu._root_configured(SimpleNamespace(widget=root))
        self.assertIsNone(menu.active)

    def test_hover_popup_stays_within_main_window(self):
        menu, root = menu_fixture()
        menu.open(0)
        self.assertEqual(menu.groups[0]['popup'].position, '220x140+20+62')

    def test_log_open_and_copy_preserve_session_content_and_pipeline(self):
        import app
        ui = app.App.__new__(app.App)
        ui.root, ui.log_window, ui.txt, ui.pipe = Mock(), Mock(), Mock(), Mock()
        ui._status = Mock()
        ui.txt.get.return_value = '测量完成\n写入已验证'
        ui._show_log()
        ui.log_window.deiconify.assert_called_once()
        ui.txt.delete.assert_not_called()
        ui._copy_log()
        ui.root.clipboard_append.assert_called_once_with('测量完成\n写入已验证')
        self.assertEqual(ui.pipe.mock_calls, [])

    def test_edit_windows_reopen_without_resetting_content_or_user_position(self):
        import app
        ui = app.App.__new__(app.App)
        ui.pipe = Mock()
        for name, action in (('reset_window', ui._show_reset),
                             ('probability_window', ui._show_probability),
                             ('write_events_window', ui._show_write_events)):
            window = Mock()
            window._shown_once = True
            setattr(ui, name, window)
            action()
            window.withdraw()
            action()
            self.assertEqual(window.deiconify.call_count, 2)
            self.assertEqual(window.lift.call_count, 2)
            window.geometry.assert_not_called()
            window.destroy.assert_not_called()
            window.grab_set.assert_not_called()
        self.assertEqual(ui.pipe.mock_calls, [])

    def test_edit_window_uses_native_drag_resize_and_close_without_destroy(self):
        import app
        ui = app.App.__new__(app.App)
        ui.root, ui.colors = Mock(), {'page': '#F3F5F8'}
        with patch.object(app.tk, 'Toplevel') as create_window, patch.object(app.ttk, 'Frame'):
            window, _ = ui._make_edit_window('增益归零', (680, 440), (620, 380))
        window.resizable.assert_called_once_with(True, True)
        window.transient.assert_called_once_with(ui.root)
        window.protocol.assert_called_once_with('WM_DELETE_WINDOW', window.withdraw)
        window.overrideredirect.assert_not_called()
        window.grab_set.assert_not_called()
        window.destroy.assert_not_called()


@unittest.skipUnless(os.environ.get('WWISE_UI_LAYOUT_TESTS') == '1', 'Tk layout checks run on isolated CI only')
class MenuLayoutTests(unittest.TestCase):
    def test_popups_sizes_focus_log_and_action_locks(self):
        import tkinter as tk
        import app
        root = tk.Tk(); root.withdraw()
        try:
            with tempfile.TemporaryDirectory() as temporary, patch.object(app, 'BASE', temporary):
                ui = app.App(root, check_updates=False)
                root.deiconify()
                root.focus_force()
                for scaling in (1.0, 1.25, 1.5, 2.0):
                    root.tk.call('tk', 'scaling', scaling)
                    for width, height in ((1040, 680), (1280, 820), (1600, 940)):
                        root.geometry('%dx%d+20+20' % (width, height))
                        root.update()
                        self.assertTrue(ui.avatar_label.winfo_ismapped())
                        self.assertGreaterEqual(ui.avatar_image.width(), 64)
                        self.assertEqual(ui.avatar_image.width(), ui.avatar_image.height())
                        ui.preview.focus_set()
                        root.update()
                        for index, group in enumerate(ui.aux_menu.groups):
                            ui.aux_menu.open(index)
                            root.update()
                            self.assertIs(root.focus_get(), ui.preview)
                            popup = group['popup']
                            self.assertLessEqual(popup.winfo_width(), width)
                            self.assertLessEqual(popup.winfo_height(), height)
                            for item in group['items']:
                                self.assertGreaterEqual(item.winfo_height(), item.winfo_reqheight())
                                self.assertGreaterEqual(item.winfo_width(), item.winfo_reqwidth())
                                self.assertLessEqual(item.winfo_rooty() + item.winfo_height(), popup.winfo_rooty() + popup.winfo_height())
                            ui.aux_menu.close()
                        for action in (ui.btn_advanced, ui.btn_update, ui.btn_feedback, ui.btn_log, ui.btn_revert,
                                       ui.btn_reset_window, ui.btn_probability_window, ui.btn_write_events_window):
                            self.assertFalse(action.winfo_ismapped())
                        table_size = ui.preview.winfo_width(), ui.preview.winfo_height()
                        ui._show_log(); root.update()
                        self.assertEqual(table_size, (ui.preview.winfo_width(), ui.preview.winfo_height()))
                        ui.log_window.withdraw()
                self.assertEqual([item['text'] for item in ui.aux_menu.groups[ui.edit_menu]['items']],
                                 ['增益归零', '概率修改', '写入事件名单', '撤回上次写入'])
                self.assertFalse(any(isinstance(child, app.ttk.Notebook) for child in root.winfo_children()))
                ui.prob_var.set('37')
                ui.reset_volume.set(False)
                table_size = ui.preview.winfo_width(), ui.preview.winfo_height()
                for action, window, content in (
                        (ui.btn_reset_window, ui.reset_window, ui.reset_page),
                        (ui.btn_probability_window, ui.probability_window, ui.prob_page),
                        (ui.btn_write_events_window, ui.write_events_window, ui.write_events_page)):
                    self.assertEqual(window.state(), 'withdrawn')
                    action.invoke(); root.update()
                    self.assertTrue(content.winfo_ismapped())
                    self.assertEqual(window.winfo_toplevel(), content.winfo_toplevel())
                    self.assertFalse(window.overrideredirect())
                    self.assertEqual(window.resizable(), (1, 1))
                    self.assertEqual(root.grab_current(), None)
                    self.assertEqual(table_size, (ui.preview.winfo_width(), ui.preview.winfo_height()))
                    self.assertTrue(ui.btn_measure.winfo_ismapped() and ui.btn_apply.winfo_ismapped())
                    window.geometry('+100+120'); root.update()
                    user_position = window.winfo_x(), window.winfo_y()
                    window.tk.call(window.protocol('WM_DELETE_WINDOW')); root.update()
                    self.assertEqual(window.state(), 'withdrawn')
                    action.invoke(); root.update()
                    self.assertEqual(user_position, (window.winfo_x(), window.winfo_y()))
                    window.withdraw()
                self.assertEqual(ui.prob_var.get(), '37')
                self.assertFalse(ui.reset_volume.get())
                ui.pipe = SimpleNamespace(client=object(), has_undo=lambda: True,
                                          undo_info=lambda: {'count': 3, 'time': '测试'})
                ui.has_selection = ui.has_plan = ui.has_preview = True
                ui._set_buttons_working(True)
                for action in (ui.btn_advanced, ui.btn_update, ui.btn_revert):
                    self.assertEqual(str(action['state']), 'disabled')
                for action in (ui.btn_reset_window, ui.btn_probability_window, ui.btn_write_events_window):
                    self.assertEqual(str(action['state']), 'normal')
                for action in (ui.btn_reset, ui.btn_prob, ui.btn_event_export):
                    self.assertEqual(str(action['state']), 'disabled')
                self.assertEqual(str(ui.btn_log['state']), 'normal')
                ui._set_buttons_working(False)
                self.assertTrue(ui.has_plan and ui.has_preview)
                self.assertIn('3 条', ui.undo_summary['text'])
                self.assertEqual(ui.btn_log.winfo_toplevel(), ui.aux_menu.groups[2]['popup'])
                self.assertEqual(ui.txt.winfo_toplevel(), ui.log_window)
        finally:
            root.destroy()


if __name__ == '__main__':
    unittest.main(verbosity=2)
