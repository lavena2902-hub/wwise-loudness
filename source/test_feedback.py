"""Feedback transport and UI state tests. No visible windows or live submissions."""
import io
import json
import queue
import unittest
import urllib.error
from unittest.mock import Mock, patch

import app
import feedback as f
import updater


class Value:
    def __init__(self, value=''):
        self.value = value
    def get(self):
        return self.value
    def set(self, value):
        self.value = value


def ui_fixture():
    ui = app.App.__new__(app.App)
    ui.root = Mock()
    ui.q = queue.Queue()
    ui.feedback_sending = ui.feedback_sent = ui.update_downloading = False
    ui.feedback_title_var = Value('音乐增益建议')
    ui.feedback_email_var = Value('')
    ui.feedback_status_var = Value()
    ui.feedback_text = Mock()
    ui.feedback_text.get.return_value = '希望能保留选择。\n复现步骤：批量读取音乐。'
    ui.feedback_title_entry = Mock()
    ui.feedback_email_entry = Mock()
    ui.btn_feedback_send = Mock()
    ui.update_info = {'version': '1.0.3'}
    return ui


class FeedbackTests(unittest.TestCase):
    def test_payload_contains_only_user_content_and_version(self):
        payload = f.compose(' 音乐建议 ', ' 第一行\n第二行 ', '1.0.3')
        self.assertEqual(set(payload), {'subject', 'message', 'app_version'})
        self.assertEqual(payload['message'], '第一行\n第二行')
        self.assertEqual(f.compose('建议', '内容', '1.0.3', 'hello@example.com')['email'], 'hello@example.com')
        self.assertIn('程序版本：v1.0.3', f.plain_text(payload))

    def test_validation_rejects_empty_invalid_and_overlong_fields(self):
        for title, content, email in [('', '内容', ''), ('标题', ' ', ''), ('标题\n注入', '内容', ''),
                ('字' * 81, '内容', ''), ('标题', '字' * 8001, ''), ('标题', '内容', 'a@b\nCC:x@y.com')]:
            with self.assertRaises(f.FeedbackError):
                f.compose(title, content, '1.0.3', email)
        for endpoint in ['', 'http://formspree.io/f/abcdefgh', 'https://evil.com/f/abcdefgh',
                         'https://formspree.io.evil.com/f/abcdefgh', 'https://formspree.io/f/abcdefgh?redirect=1']:
            with self.assertRaises(f.FeedbackError):
                f.validate_endpoint(endpoint)

    def test_submission_sends_utf8_json_and_requires_positive_acknowledgement(self):
        payload = f.compose('建议', '中文内容\n下一行', '1.0.3')
        response = io.BytesIO(b'{"ok":true}')
        response.status = 200
        opener = Mock(return_value=response)
        self.assertTrue(f.submit(payload, 'https://formspree.io/f/abcdefgh', opener)['ok'])
        request = opener.call_args.args[0]
        self.assertEqual(request.get_method(), 'POST')
        self.assertEqual(json.loads(request.data), payload)
        self.assertEqual(opener.call_args.kwargs['timeout'], 20)
        self.assertNotIn('Authorization', request.headers)
        for raw in [b'{"ok":false}', b'{"success":true}', b'[]', b'<html>captcha</html>', b'x' * 65537]:
            response = io.BytesIO(raw); response.status = 200
            with self.assertRaises(f.FeedbackError):
                f.submit(payload, 'https://formspree.io/f/abcdefgh', Mock(return_value=response))

    def test_failures_do_not_retry_or_expose_raw_server_messages(self):
        for error in [urllib.error.URLError('private URL'), TimeoutError('private URL'),
                urllib.error.HTTPError('https://private', 429, 'private error', {}, None),
                urllib.error.HTTPError('https://private', 403, 'private error', {}, None)]:
            opener = Mock(side_effect=error)
            with self.assertRaises(f.FeedbackError) as caught:
                f.submit(f.compose('标题', '内容', '1.0.3'), 'https://formspree.io/f/abcdefgh', opener)
            self.assertEqual(opener.call_count, 1)
            self.assertNotIn('private', str(caught.exception))
        self.assertIsNone(f.NoRedirect().redirect_request(None, None, 302, '', {}, 'https://other'))

    def test_ui_preserves_draft_on_failure_and_blocks_duplicate_success(self):
        ui = ui_fixture()
        original = ui._feedback_payload()
        class ImmediateThread:
            def __init__(self, target, **kwargs): self.target = target
            def start(self): self.target()
        with patch.object(f, 'ENDPOINT', 'https://formspree.io/f/abcdefgh'), \
                patch.object(app.threading, 'Thread', ImmediateThread), \
                patch.object(f, 'submit', side_effect=f.FeedbackError('网络中断')) as submit:
            ui.on_send_feedback()
            self.assertTrue(ui.feedback_sending)
            ui.on_send_feedback()
            self.assertEqual(submit.call_count, 1)
            ui._handle_msg(ui.q.get_nowait())
            self.assertFalse(ui.feedback_sending)
            self.assertEqual(ui._feedback_payload(), original)
            self.assertIn('网络中断', ui.feedback_status_var.get())
            submit.side_effect = None
            submit.return_value = {'ok': True}
            ui.on_send_feedback()
            ui._handle_msg(ui.q.get_nowait())
            self.assertTrue(ui.feedback_sent)
            self.assertIn('反馈已提交', ui.feedback_status_var.get())
            ui.on_send_feedback()
            self.assertEqual(submit.call_count, 2)
            ui._feedback_changed()
            self.assertFalse(ui.feedback_sent)
            self.assertEqual(ui._feedback_payload(), original)

    def test_ui_validates_before_sending_and_copy_never_submits(self):
        ui = ui_fixture()
        with patch.object(f, 'submit') as submit, patch.object(app.threading, 'Thread') as thread:
            ui.on_copy_feedback()
            self.assertIn('音乐增益建议', ui.root.clipboard_append.call_args.args[0])
            ui.feedback_title_var.set('')
            ui.on_send_feedback()
            self.assertIn('反馈标题', ui.feedback_status_var.get())
            self.assertFalse(ui.feedback_sending)
            thread.assert_not_called(); submit.assert_not_called()

    def test_update_ui_filters_addresses_in_notes_status_and_logs(self):
        repo = 'test-owner/test-repo'
        message = ('网络错误：https://github.com/test-owner/test-repo/releases/latest/download/update.json\n'
                   '[查看发布](https://github.com/test-owner/test-repo/releases)\n'
                   'test-owner/test-repo；api.github.com；release-assets.githubusercontent.com')
        cleaned = updater.public_message(message, repo)
        self.assertNotIn('github', cleaned.lower())
        self.assertNotIn(repo, cleaned)
        self.assertIn('查看发布', cleaned)
        ui = ui_fixture()
        ui.update_config = {'repository': repo}
        ui.update_status_text = Mock()
        ui.update_status_var = Value(message)
        ui._render_update_status()
        self.assertEqual(ui.update_status_text.insert.call_args.args[1], cleaned)
        ui.update_notes = Mock()
        ui._set_update_notes('# 更新说明\n' + message)
        rendered = ''.join(call.args[1] for call in ui.update_notes.insert.call_args_list)
        self.assertNotIn('github', rendered.lower())
        ui.update_check_running = True
        ui._append_log = Mock(); ui._update_controls = Mock()
        ui._handle_msg(('update_failed', message))
        self.assertNotIn('github', ui._append_log.call_args.args[0].lower())


if __name__ == '__main__':
    unittest.main(verbosity=2)
