# -*- coding: utf-8 -*-
"""
Wwise 音频与音乐响度管理器 - GUI 版。
按路由后的 Max LUFS-M / LUFS-I 预览，只写 Sound 或所选音乐层级的 Make-Up Gain。
"""
import os
import math
import queue
import re
import sys
import threading
import time
import traceback


def _fatal_error(msg):
    """崩溃保护：写 error.log 并用 Win32 弹窗提示（不依赖 tkinter）"""
    try:
        if getattr(sys, 'frozen', False):
            base = os.path.dirname(os.path.abspath(sys.executable))
        else:
            base = os.path.dirname(os.path.abspath(__file__))
        log_path = os.path.join(base, 'error.log')
        with open(log_path, 'w', encoding='utf-8') as f:
            f.write(msg)
    except Exception:
        pass
    if '--update-health-check' not in sys.argv:
        try:
            import ctypes
            ctypes.windll.user32.MessageBoxW(
                0, msg[:2000], 'Wwise 响度与增益管理器 - 启动错误', 16)
        except Exception:
            pass
    print(msg, file=sys.stderr)
    sys.exit(1)


try:
    import tkinter as tk
    from tkinter import ttk, messagebox, filedialog
except Exception as e:
    _fatal_error(
        '无法加载 tkinter（GUI 组件）。\n\n错误详情：%s\n\n'
        '这通常意味着打包产物缺少 tkinter/tcl 组件，'
        '请联系工具提供者获取修复版本。' % e)

if getattr(sys, 'frozen', False):
    BASE = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import pipeline                                    # noqa: E402
import event_report                                # noqa: E402
import updater                                     # noqa: E402
import feedback                                    # noqa: E402
import processing                                  # noqa: E402
import language_choices                            # noqa: E402
from hover_menu import HoverMenuBar                  # noqa: E402
from change_preview import ChangePreviewDialog, fit_window, work_area  # noqa: E402
from pipeline import Pipeline, WaapiError, find_ffmpeg   # noqa: E402

APP_TITLE = 'Wwise 响度与增益管理器'


class App:
    def __init__(self, root, check_updates=True):
        self.root = root
        root.title(APP_TITLE)
        root.geometry('1280x820')
        root.minsize(1040, 680)

        self.q = queue.Queue()
        self.pipe = None
        self.bus_targets = {}
        self._bus_targets_by_metric = {'momentary': {}, 'integrated': {}}
        self._active_metric = 'momentary'
        self._buses = []
        self._target_entries = {}
        self._language_target_entries = {}
        self._language_targets_by_metric = {'momentary': {}, 'integrated': {}}
        self._langs = []
        self._language_inventory_read = False
        self.processing_profiles = processing.load_profiles(BASE)
        self._active_processing_kind = ''
        self._processing_switching = False
        self.working = False
        self._pending_confirmation = None
        self.lang_vars = {}
        self.has_selection = False
        self.has_plan = False
        self.has_preview = False
        self.last_write_report = event_report.load_report(os.path.join(BASE, 'last_write_report.json'))
        self.update_info = updater.build_info()
        self.update_config_error = ''
        try:
            self.update_config = updater.read_config(BASE)
        except Exception as exc:
            self.update_config = {**self.update_info, 'auto_check': True, 'last_check': 0}
            self.update_config_error = '更新设置无法读取，已使用内置更新源。请保存更新设置。'
        self.available_release = None
        self.update_check_running = False
        self.update_downloading = False
        self.update_cancel = threading.Event()

        self._build_ui()
        self._build_update_ui()
        self._build_feedback_ui()
        self._render_write_report(self.last_write_report, select=False)
        self._poll_queue()

        ff = find_ffmpeg()
        if ff and os.path.isfile(ff):
            self._status('测量引擎就绪')
            self.log('ffmpeg: ' + ff)
        else:
            self._status('警告：未找到 ffmpeg，请将 ffmpeg.exe 放到程序目录或加入 PATH')
        if check_updates:
            self.root.after(2500, self._auto_check_update)

    # ---------------- UI ----------------

    def _build_ui(self):
        self.colors = {
            'page': '#F3F5F8', 'panel': '#FFFFFF', 'ink': '#202B3B',
            'muted': '#596779', 'line': '#D9E0E9', 'accent': '#245EC7',
            'hover': '#184CA9', 'select': '#E7EFFD', 'warning': '#8A5300',
        }
        c = self.colors
        self.root.configure(background=c['page'])
        style = ttk.Style(self.root)
        style.theme_use('clam')
        style.configure('.', font=('Microsoft YaHei UI', 10),
                        background=c['page'], foreground=c['ink'])
        style.configure('TFrame', background=c['page'])
        style.configure('Panel.TFrame', background=c['panel'])
        style.configure('TLabel', background=c['page'], foreground=c['ink'])
        style.configure('Panel.TLabel', background=c['panel'])
        style.configure('Hint.TLabel', foreground=c['muted'])
        style.configure('PanelHint.TLabel', background=c['panel'], foreground=c['muted'])
        style.configure('Title.TLabel', font=('Microsoft YaHei UI', 17, 'bold'))
        style.configure('PageTitle.TLabel', font=('Microsoft YaHei UI', 13, 'bold'))
        style.configure('Section.TLabel', font=('Microsoft YaHei UI', 11, 'bold'))
        style.configure('PanelTitle.TLabel', background=c['panel'],
                        font=('Microsoft YaHei UI', 13, 'bold'))
        style.configure('TButton', padding=(12, 8), background=c['panel'],
                        bordercolor=c['line'], lightcolor=c['panel'],
                        darkcolor=c['panel'], focusthickness=2, focuscolor=c['accent'])
        style.map('TButton', background=[('disabled', '#E9EDF2'), ('active', '#E7ECF4')],
                  foreground=[('disabled', '#738093')])
        style.configure('Primary.TButton', background=c['accent'], foreground='white',
                        bordercolor=c['accent'], lightcolor=c['accent'], darkcolor=c['accent'],
                        font=('Microsoft YaHei UI', 10, 'bold'), focuscolor='white')
        style.map('Primary.TButton', background=[('disabled', '#E0E6EF'), ('pressed', '#143E89'), ('active', c['hover'])],
                  foreground=[('disabled', '#738093'), ('!disabled', 'white')],
                  bordercolor=[('disabled', '#E0E6EF'), ('!disabled', c['accent'])])
        style.configure('TEntry', padding=(7, 6), fieldbackground=c['panel'],
                        bordercolor=c['line'], lightcolor=c['line'], darkcolor=c['line'])
        style.map('TEntry', bordercolor=[('focus', c['accent'])],
                  fieldbackground=[('disabled', '#E9EDF2')])
        style.configure('TCombobox', padding=(7, 6), fieldbackground=c['panel'],
                        bordercolor=c['line'], arrowsize=14)
        style.map('TCombobox', fieldbackground=[('disabled', '#E9EDF2'), ('readonly', c['panel'])],
                  foreground=[('disabled', '#738093')], bordercolor=[('focus', c['accent'])])
        style.configure('Panel.TCheckbutton', background=c['panel'])
        style.map('Panel.TCheckbutton', background=[('active', c['panel'])])
        style.configure('Quiet.TButton', padding=(6, 4), background=c['page'],
                        borderwidth=0, foreground=c['muted'])
        style.configure('MenuHeading.TButton', padding=(10, 5), background=c['page'],
                        borderwidth=0, foreground=c['ink'])
        style.map('MenuHeading.TButton', background=[('pressed', c['select']), ('active', '#E7ECF4')])
        style.configure('MenuItem.TButton', padding=(12, 8), anchor='w',
                        background=c['panel'], borderwidth=0, foreground=c['ink'])
        style.map('MenuItem.TButton', background=[('disabled', c['panel']), ('active', c['select'])],
                  foreground=[('disabled', '#738093')])
        for kind in ('TCheckbutton', 'TRadiobutton'):
            style.configure(kind, padding=(0, 4), focuscolor=c['accent'])
            style.map(kind, background=[('active', c['page'])],
                      foreground=[('disabled', '#738093')])
        style.configure('Treeview', background=c['panel'], fieldbackground=c['panel'],
                        foreground=c['ink'], rowheight=34, borderwidth=0,
                        font=('Microsoft YaHei UI', 9))
        style.configure('Treeview.Heading', background='#EDF1F6', foreground=c['muted'],
                        padding=(8, 9), relief='flat', font=('Microsoft YaHei UI', 9, 'bold'))
        style.map('Treeview', background=[('selected', c['select'])],
                  foreground=[('selected', '#174787')])
        style.configure('Horizontal.TProgressbar', background=c['accent'],
                        troughcolor='#E4E9F0', borderwidth=0, thickness=4)
        self._ui_inputs = []
        self._target_labels = []
        self._lang_buttons = []

        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)
        header = ttk.Frame(self.root, padding=(24, 4, 24, 12))
        header.grid(row=0, column=0, sticky='ew')
        header.columnconfigure(0, weight=1)
        self.aux_menu = HoverMenuBar(header, self.root, c)
        self.aux_menu.frame.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 10))
        self.edit_menu = self.aux_menu.add_menu('编辑', 'e')
        settings_menu = self.aux_menu.add_menu('设置', 's')
        view_menu = self.aux_menu.add_menu('查看', 'v')
        self.help_menu = self.aux_menu.add_menu('帮助', 'h')
        self.btn_reset_window = self.aux_menu.add_command(self.edit_menu, '增益归零', self._show_reset)
        self.btn_probability_window = self.aux_menu.add_command(self.edit_menu, '概率修改', self._show_probability)
        self.btn_write_events_window = self.aux_menu.add_command(self.edit_menu, '写入事件名单', self._show_write_events)
        self.btn_revert = self.aux_menu.add_command(self.edit_menu, '撤回上次写入', self.on_revert, state='disabled')
        self.undo_summary = self.aux_menu.add_note(self.edit_menu, '暂无可撤回的写入')
        self.btn_advanced = self.aux_menu.add_command(settings_menu, '高级设置', self._show_advanced)
        self.btn_log = self.aux_menu.add_command(view_menu, '操作日志', self._show_log)
        self.btn_update = self.aux_menu.add_command(self.help_menu, '检查更新', self.on_updates)
        self.btn_feedback = self.aux_menu.add_command(self.help_menu, '意见反馈', self.on_feedback)
        title = ttk.Frame(header)
        title.grid(row=1, column=0, sticky='w')
        avatar_size = max(64, round(self.root.winfo_fpixels('1i') * 2 / 3))
        # Pre-rendered assets preserve smooth DPI scaling without shipping image codecs.
        sizes = (64, 80, 96, 112, 128, 160, 192, 256, 384)
        avatar_size = min(sizes, key=lambda size: abs(size - avatar_size))
        self.avatar_image = tk.PhotoImage(file=str(updater.bundled_path('assets/avatar-%d.png' % avatar_size)), master=self.root)
        self.avatar_label = ttk.Label(title, image=self.avatar_image, padding=0)
        self.avatar_label.pack(side='left')
        identity_text = ttk.Frame(title)
        identity_text.pack(side='left', padx=(12, 0))
        ttk.Label(identity_text, text='v%s' % self.update_info['version'], style='Section.TLabel').pack(anchor='w')
        ttk.Label(identity_text, text='批量测量、核对预览，再写入工程', style='Hint.TLabel').pack(anchor='w', pady=(4, 0))
        self.window_icon = tk.PhotoImage(file=str(updater.bundled_path('assets/avatar-64.png')), master=self.root)
        self.root.iconphoto(True, self.window_icon)
        connection = ttk.Frame(header)
        connection.grid(row=1, column=1, sticky='e', padx=(16, 0))
        self.lbl_conn = ttk.Label(connection, text='未连接 Wwise', style='Hint.TLabel')
        self.lbl_conn.grid(row=1, column=0, sticky='e', pady=(4, 0))
        self.btn_connect = ttk.Button(connection, text='连接 Wwise', command=self.on_connect)
        self.btn_connect.grid(row=0, column=0)
        self.host_var = tk.StringVar(value='127.0.0.1')
        self.port_var = tk.StringVar(value='8080')
        self.workers_var = tk.StringVar(value='6')
        self.mode_var = tk.StringVar(value='object')
        self.processing_kind_var = tk.StringVar(value='')
        self.music_level_var = tk.StringVar(value='track')
        self.pad_var = tk.BooleanVar(value=True)
        self.guard_var = tk.BooleanVar(value=True)
        self.metric_var = tk.StringVar(value='momentary')
        self.reduce_var = tk.BooleanVar(value=True)

        loud_page = ttk.Frame(self.root)
        loud_page.grid(row=1, column=0, sticky='nsew', padx=20)
        self.reset_window, reset_page = self._make_edit_window('增益归零', (680, 440), (620, 380))
        self.probability_window, prob_page = self._make_edit_window('概率修改', (680, 400), (620, 360))
        self.write_events_window, self.write_events_page = self._make_edit_window(
            '写入事件名单', (1000, 620), (860, 460), padding=16, style='Panel.TFrame')
        self.settings_page = loud_page
        self.reset_page = reset_page
        self.prob_page = prob_page
        loud_page.columnconfigure(0, weight=1)
        loud_page.rowconfigure(0, weight=1)

        split = tk.PanedWindow(loud_page, orient='horizontal', sashwidth=8,
                              background=c['page'], borderwidth=0,
                              sashrelief='flat', opaqueresize=True)
        split.grid(row=0, column=0, sticky='nsew', pady=(16, 0))
        self.split = split
        left_host = ttk.Frame(split)
        split.add(left_host, minsize=300, width=340, stretch='never')
        left_host.rowconfigure(0, weight=1)
        left_host.columnconfigure(0, weight=1)
        self.settings_canvas = tk.Canvas(left_host, background=c['page'],
                                         highlightthickness=0, width=320)
        left_scroll = ttk.Scrollbar(left_host, orient='vertical', command=self.settings_canvas.yview)
        self.settings_canvas.configure(yscrollcommand=left_scroll.set)
        self.settings_canvas.grid(row=0, column=0, sticky='nsew')
        left_scroll.grid(row=0, column=1, sticky='ns')
        left = ttk.Frame(self.settings_canvas, padding=(4, 0, 16, 12))
        self.settings_content = left
        self._settings_window = self.settings_canvas.create_window((0, 0), window=left, anchor='nw')
        left.bind('<Configure>', lambda e: self.settings_canvas.configure(scrollregion=self.settings_canvas.bbox('all')))
        self.settings_canvas.bind('<Configure>', self._settings_width)
        self.root.bind('<MouseWheel>', self._scroll_settings, add='+')

        ttk.Label(left, text='处理类型', style='Section.TLabel').pack(anchor='w')
        kind_row = ttk.Frame(left)
        kind_row.pack(fill='x', pady=(8, 0))
        for value, label in processing.KINDS.items():
            radio = ttk.Radiobutton(kind_row, text=label, value=value,
                                    variable=self.processing_kind_var)
            radio.pack(side='left', padx=(0, 16))
            self._ui_inputs.append(radio)
        self.processing_hint = ttk.Label(left, text='先选择处理类型，展开对应选项。',
                                         style='Hint.TLabel', wraplength=290)
        self.processing_hint.pack(fill='x', pady=(6, 0))
        self.processing_options = ttk.Frame(left)
        self.music_options = ttk.Frame(self.processing_options)
        level_row = ttk.Frame(self.music_options)
        level_row.pack(fill='x', pady=(10, 0))
        ttk.Label(level_row, text='音乐写入层级').pack(side='left', padx=(0, 8))
        self.music_level_choice = tk.StringVar(value=pipeline.MUSIC_WRITE_LEVELS['track'])
        self.music_level_combo = ttk.Combobox(level_row, textvariable=self.music_level_choice,
            values=list(pipeline.MUSIC_WRITE_LEVELS.values()), state='readonly', width=16)
        self.music_level_combo.pack(side='right', fill='x', expand=True)
        self.music_level_combo.bind('<<ComboboxSelected>>', self._choose_music_level)
        self._ui_inputs.append(self.music_level_combo)
        self.music_level_hint = ttk.Label(self.music_options, text='只写所选层级的 Make-Up Gain。',
                                          style='Hint.TLabel', wraplength=290)
        self.music_level_hint.pack(anchor='w', fill='x', pady=(6, 10))
        self.sound_options = ttk.Frame(self.processing_options)
        ttk.Label(self.sound_options, text='增益调整方式').pack(anchor='w', pady=(8, 4))
        for label, value in [('统一调整 · Sound Make-Up Gain', 'object'),
                             ('各语言独立 · 语言 Make-Up Gain', 'perlang')]:
            radio = ttk.Radiobutton(self.sound_options, text=label, value=value,
                                    variable=self.mode_var, command=self._on_mode_change)
            radio.pack(anchor='w', pady=2)
            self._ui_inputs.append(radio)
        self.rule_options = ttk.Frame(self.processing_options)
        self.rule_options.pack(fill='x', pady=(8, 0))
        ttk.Label(self.rule_options, text='增益规则', style='Section.TLabel').pack(anchor='w')
        self.reduce_chk = ttk.Radiobutton(self.rule_options, text='仅降低超标项',
                                          value=True, variable=self.reduce_var)
        self.reduce_chk.pack(anchor='w', pady=(6, 0))
        self.normalize_radio = ttk.Radiobutton(self.rule_options, text='升降到目标响度',
                                               value=False, variable=self.reduce_var)
        self.normalize_radio.pack(anchor='w', pady=(4, 0))
        self.reduce_hint = ttk.Label(self.rule_options, style='Hint.TLabel', wraplength=290)
        self.reduce_hint.pack(fill='x', pady=(4, 0))
        self._ui_inputs.extend([self.reduce_chk, self.normalize_radio])
        ttk.Separator(left).pack(fill='x', pady=16)
        ttk.Label(left, text='选区与语言', style='Section.TLabel').pack(anchor='w', pady=(0, 8))
        self.btn_read = ttk.Button(left, text='读取 Wwise 选区', command=self.on_read, state='disabled')
        self.btn_read.pack(fill='x')
        self.lbl_sel = ttk.Label(left, text='尚未读取选区', wraplength=290, style='Hint.TLabel')
        self.lbl_sel.pack(anchor='w', fill='x', pady=(8, 12))
        self.language_group = ttk.Frame(left)
        self.language_group.pack(fill='x')
        lang_head = ttk.Frame(self.language_group)
        lang_head.pack(fill='x')
        self.language_title = ttk.Label(lang_head, text='处理语言')
        self.language_title.pack(side='left')
        self.language_caption = ttk.Label(lang_head, text='语音选基准语言', style='Hint.TLabel')
        self.language_caption.pack(side='right')
        self.frm_langs = ttk.Frame(self.language_group)
        self.frm_langs.pack(fill='x', pady=(4, 0))
        ttk.Label(self.frm_langs, text='读取选区后显示可用语言', style='Hint.TLabel').pack(anchor='w')
        self.target_separator = ttk.Separator(left)
        self.target_separator.pack(fill='x', pady=16)
        target_head = ttk.Frame(left)
        target_head.pack(fill='x')
        self.target_title = ttk.Label(target_head, text='Bus 目标响度', style='Section.TLabel')
        self.target_title.pack(side='left')
        self.target_unit = ttk.Label(target_head, text='LUFS-M', style='Hint.TLabel')
        self.target_unit.pack(side='right')
        metric_row = ttk.Frame(left)
        metric_row.pack(fill='x', pady=(6, 0))
        for label, value in [('Max LUFS-M', 'momentary'), ('综合 LUFS-I', 'integrated')]:
            radio = ttk.Radiobutton(metric_row, text=label, value=value, variable=self.metric_var)
            radio.pack(side='left', padx=(0, 12))
            self._ui_inputs.append(radio)
        self.metric_hint = ttk.Label(left, text='400ms 窗口的最大瞬时响度。',
                                     style='Hint.TLabel', wraplength=290)
        self.metric_hint.pack(anchor='w', fill='x', pady=(4, 8))
        self.frm_targets = ttk.Frame(left)
        self.frm_targets.pack(fill='x')
        ttk.Label(self.frm_targets, text='读取选区后显示 Bus 与目标输入', style='Hint.TLabel', wraplength=290).pack(anchor='w', pady=8)
        ttk.Separator(left).pack(fill='x', pady=16)
        self.btn_options = ttk.Button(left, text='展开测量选项', style='Quiet.TButton', command=self._toggle_options)
        self.btn_options.pack(anchor='w')
        self.measure_options = ttk.Frame(left)
        self.mode_summary = ttk.Label(self.measure_options, text='写入 Sound / Music Track 的 Make-Up Gain', style='Hint.TLabel', wraplength=290)
        self.mode_summary.pack(anchor='w', fill='x', pady=(8, 6))
        self.pad_chk = ttk.Checkbutton(self.measure_options, text='短文件补救（估算）', variable=self.pad_var)
        self.pad_chk.pack(anchor='w')
        self.guard_chk = ttk.Checkbutton(self.measure_options, text='限制真峰值至 0 dBTP', variable=self.guard_var)
        self.guard_chk.pack(anchor='w')
        self.guard_hint = ttk.Label(self.measure_options, style='Hint.TLabel', wraplength=290)
        self.guard_hint.pack(anchor='w', fill='x', pady=(4, 0))
        self._ui_inputs.extend([self.pad_chk, self.guard_chk])

        right = ttk.Frame(split, style='Panel.TFrame', padding=(18, 16))
        self.preview_page = right
        split.add(right, minsize=560, stretch='always')
        right.columnconfigure(0, weight=1)
        right.rowconfigure(2, weight=1)
        preview_head = ttk.Frame(right, style='Panel.TFrame')
        preview_head.grid(row=0, column=0, sticky='ew')
        ttk.Label(preview_head, text='测量与修改预览', style='PanelTitle.TLabel').pack(side='left')
        self.btn_report = ttk.Button(preview_head, text='导出 JSON 预览', command=self.on_report, state='disabled')
        self.btn_report.pack(side='right')
        self.show_measure_details = tk.BooleanVar(value=False)
        self.details_chk = ttk.Checkbutton(preview_head, text='显示测量细节', variable=self.show_measure_details,
                                           style='Panel.TCheckbutton', command=self._toggle_preview_details)
        self.details_chk.pack(side='right', padx=(0, 12))
        self.preview_hint = ttk.Label(right, text='核对路由后的 Output 响度与增益，确认后再应用。',
                                      style='PanelHint.TLabel', wraplength=520)
        self.preview_hint.bind('<Configure>', lambda event:
            self.preview_hint.configure(wraplength=max(200, event.width)))
        self.preview_hint.grid(row=1, column=0, sticky='ew', pady=(6, 14))
        tableframe = ttk.Frame(right, style='Panel.TFrame')
        tableframe.grid(row=2, column=0, sticky='nsew')
        tableframe.columnconfigure(0, weight=1)
        tableframe.rowconfigure(0, weight=1)
        columns = ('sound', 'lang', 'source', 'chain', 'current', 'target', 'gain', 'output', 'status')
        self.preview = ttk.Treeview(tableframe, columns=columns, show='headings', selectmode='browse')
        for col, label, width in zip(columns,
                ['写入对象', '语言', '源 LUFS-M', '固定链 dB', '当前 Output', '目标', '新增益 dB', '预计 Output', '状态'],
                [164, 62, 92, 80, 94, 62, 86, 94, 112]):
            self.preview.heading(col, text=label)
            self.preview.column(col, width=width, minwidth=width, stretch=(col in ('sound', 'status')),
                                anchor='w' if col in ('sound', 'lang', 'status') else 'e')
        self._toggle_preview_details()
        self.preview.grid(row=0, column=0, sticky='nsew')
        vs = ttk.Scrollbar(tableframe, orient='vertical', command=self.preview.yview)
        hs = ttk.Scrollbar(tableframe, orient='horizontal', command=self.preview.xview)
        self.preview.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        vs.grid(row=0, column=1, sticky='ns')
        hs.grid(row=1, column=0, sticky='ew')
        self.preview.tag_configure('even', background='#F7F9FC')
        self.preview.tag_configure('warning', foreground=c['warning'])
        self.preview.tag_configure('skip', foreground='#A13232')
        self.preview.tag_configure('keep', foreground=c['muted'])
        self.preview.tag_configure('stale', foreground='#657286')
        self.preview.bind('<<TreeviewSelect>>', self._preview_selection)
        self.preview_empty = ttk.Frame(tableframe, style='Panel.TFrame', padding=12)
        ttk.Label(self.preview_empty, text='从 Wwise 选区开始', style='PanelTitle.TLabel').pack()
        self.empty_copy = ttk.Label(self.preview_empty,
            text='选择音乐或音效 / 人声 → 读取选区 → 测量并预览\n结果会显示在这里，测量不会写入工程。',
            style='PanelHint.TLabel', justify='center')
        self.empty_copy.pack(pady=(10, 0))
        self.preview_empty.place(relx=.5, rely=.46, anchor='center')
        self.detail_var = tk.StringVar(value='选择结果行，查看完整对象名称和状态。')
        self.preview_detail = ttk.Entry(right, textvariable=self.detail_var, state='readonly',
                                        font=('Microsoft YaHei UI', 9))
        self.preview_detail.grid(row=3, column=0, sticky='ew', pady=(12, 0))

        ops = ttk.Frame(loud_page, padding=(4, 14, 4, 14))
        ops.grid(row=1, column=0, sticky='ew')
        ops.columnconfigure(0, weight=1)
        self.processing_summary_var = tk.StringVar(value='请选择处理类型')
        ttk.Label(ops, textvariable=self.processing_summary_var).grid(
            row=0, column=0, sticky='w', padx=(0, 16), pady=(0, 4))
        self.step_var = tk.StringVar(value='先连接 Wwise，再读取选区。')
        step_label = ttk.Label(ops, textvariable=self.step_var, style='Hint.TLabel', wraplength=580)
        step_label.grid(row=1, column=0, sticky='w', padx=(0, 16))
        step_label.bind('<Configure>', lambda e: step_label.configure(wraplength=max(200, e.width)))
        self.btn_measure = ttk.Button(ops, text='测量并预览', style='Primary.TButton', command=self.on_measure, state='disabled')
        self.btn_measure.grid(row=0, rowspan=2, column=1, padx=(0, 8))
        self.btn_apply = ttk.Button(ops, text='应用到 Wwise', command=self.on_apply, state='disabled')
        self.btn_apply.grid(row=0, rowspan=2, column=2)

        ttk.Label(reset_page, text='选中对象增益归零', style='PageTitle.TLabel').pack(anchor='w')
        self._window_hint(reset_page, '直接读取 Wwise 当前选区，仅处理选中对象本身。', pady=(6, 24))
        self.reset_makeup = tk.BooleanVar(value=True)
        self.reset_volume = tk.BooleanVar(value=True)
        for text, var in [('Make-Up Gain', self.reset_makeup), ('Voice Volume', self.reset_volume)]:
            cb = ttk.Checkbutton(reset_page, text=text, variable=var)
            cb.pack(anchor='w', pady=4)
            self._ui_inputs.append(cb)
        self.btn_reset = ttk.Button(reset_page, text='预览增益归零', command=self.on_reset, state='disabled')
        self.btn_reset.pack(anchor='w', pady=(20, 12))
        self.reset_hint = self._window_hint(reset_page, '请先连接 Wwise，再选择需要归零的对象。', pady=(0, 16))
        self._window_hint(reset_page, '预览确认后归零，并回读验证。\n支持 Sound、音乐对象、音频容器、Actor-Mixer 和 Bus；不处理源 VolumeOffset。\n归零后如需调整响度，请重新读取选区并测量。')
        ttk.Label(prob_page, text='Play Action 概率', style='PageTitle.TLabel').pack(anchor='w')
        self._window_hint(prob_page, '独立操作。只调整响度时，无需启用此功能。', pady=(6, 24))
        self.prob_enabled = tk.BooleanVar(value=False)
        self.prob_chk = ttk.Checkbutton(prob_page, text='启用概率修改', variable=self.prob_enabled,
                                        command=lambda: self._set_buttons_working(self.working))
        self.prob_chk.pack(anchor='w', pady=8)
        probrow = ttk.Frame(prob_page)
        probrow.pack(anchor='w', pady=12)
        ttk.Label(probrow, text='Probability (%)').pack(side='left', padx=(0, 12))
        self.prob_var = tk.StringVar(value='60')
        self.prob_entry = ttk.Entry(probrow, textvariable=self.prob_var, width=8, state='disabled')
        self.prob_entry.pack(side='left')
        self.btn_prob = ttk.Button(probrow, text='预览 / 写入概率', command=self.on_probability, state='disabled')
        self.btn_prob.pack(side='left', padx=12)
        self.prob_hint = self._window_hint(prob_page, '请先连接 Wwise，并在主界面读取选区。', pady=(0, 8))
        self._window_hint(prob_page, '在主界面读取选区后，查找指向 Sound、Music Track 或上级音乐容器的 Play Action。\n写入前会显示匹配路径和前后数值。', pady=12)

        receipt = self.write_events_page
        receipt.columnconfigure(0, weight=1)
        receipt.rowconfigure(4, weight=1)
        receipt_head = ttk.Frame(receipt, style='Panel.TFrame')
        receipt_head.grid(row=0, column=0, sticky='ew')
        ttk.Label(receipt_head, text='写入后的受影响 Event', style='PanelTitle.TLabel').pack(side='left')
        self.event_summary = ttk.Label(receipt, text='写入并回读后生成名单，Excel 自动保存到桌面 waapi-state。',
                                       style='PanelHint.TLabel', wraplength=930)
        self.event_summary.grid(row=2, column=0, sticky='ew', pady=(6, 10))
        self.event_summary.bind('<Configure>', lambda e: self.event_summary.configure(wraplength=max(300, e.width)))
        event_toolbar = ttk.Frame(receipt, style='Panel.TFrame')
        event_toolbar.grid(row=3, column=0, sticky='ew', pady=(0, 8))
        ttk.Label(event_toolbar, text='查找', style='Panel.TLabel').pack(side='left', padx=(0, 8))
        self.event_filter_var = tk.StringVar()
        self.event_filter = ttk.Entry(event_toolbar, textvariable=self.event_filter_var, width=28)
        self.event_filter.pack(side='left')
        self.event_filter_var.trace_add('write', lambda *_: self._filter_events())
        self.event_filter_count = ttk.Label(event_toolbar, text='0 个 Event', style='PanelHint.TLabel')
        self.event_filter_count.pack(side='left', padx=12)
        self.btn_event_export = ttk.Button(event_toolbar, text='另存 Excel', command=self.on_event_export, state='disabled')
        self.btn_event_export.pack(side='right')
        self.btn_event_copy = ttk.Button(event_toolbar, text='复制 Event 名称', command=self.on_event_copy, state='disabled')
        self.btn_event_copy.pack(side='right', padx=(0, 8))
        event_table = ttk.Frame(receipt, style='Panel.TFrame')
        event_table.grid(row=4, column=0, sticky='nsew')
        event_table.columnconfigure(0, weight=1)
        event_table.rowconfigure(0, weight=1)
        self.event_tree = ttk.Treeview(event_table, columns=('name', 'path', 'count', 'objects'), show='headings', selectmode='browse')
        for column, title, width in [('name', 'Event 名称', 200), ('path', 'Wwise 路径', 320),
                                     ('count', '改动对象数', 92), ('objects', '改动对象', 240)]:
            self.event_tree.heading(column, text=title)
            self.event_tree.column(column, width=width, minwidth=width, stretch=column in ('name', 'path'))
        self.event_tree.grid(row=0, column=0, sticky='nsew')
        event_vs = ttk.Scrollbar(event_table, orient='vertical', command=self.event_tree.yview)
        event_hs = ttk.Scrollbar(event_table, orient='horizontal', command=self.event_tree.xview)
        self.event_tree.configure(yscrollcommand=event_vs.set, xscrollcommand=event_hs.set)
        event_vs.grid(row=0, column=1, sticky='ns')
        event_hs.grid(row=1, column=0, sticky='ew')
        self.event_tree.tag_configure('even', background='#F3F5F8')
        self.event_tree.bind('<<TreeviewSelect>>', self._event_selection)
        self.event_empty = ttk.Label(event_table, text='写入并回读后，受影响的 Event 会显示在这里。',
                                      style='PanelHint.TLabel', justify='center')
        self.event_empty.place(relx=.5, rely=.5, anchor='center')
        self.event_detail_var = tk.StringVar(value='选择一行查看完整 Event 名称与路径。')
        ttk.Entry(receipt, textvariable=self.event_detail_var, state='readonly').grid(row=5, column=0, sticky='ew', pady=(8, 6))
        event_file_row = ttk.Frame(receipt, style='Panel.TFrame')
        event_file_row.grid(row=6, column=0, sticky='ew')
        ttk.Label(event_file_row, text='Excel 文件', style='PanelHint.TLabel').pack(side='left', padx=(0, 8))
        self.btn_event_open = ttk.Button(event_file_row, text='打开 Excel', command=self.on_event_open, state='disabled')
        self.btn_event_open.pack(side='right', padx=(8, 0))
        self.event_file_var = tk.StringVar(value='尚未生成 Excel')
        ttk.Entry(event_file_row, textvariable=self.event_file_var, state='readonly').pack(side='left', fill='x', expand=True)

        footer = ttk.Frame(self.root, padding=(24, 10, 24, 12))
        footer.grid(row=2, column=0, sticky='ew')
        footer.columnconfigure(0, weight=1)
        self.status_var = tk.StringVar(value='就绪')
        statusbar = ttk.Label(footer, textvariable=self.status_var, style='Hint.TLabel', wraplength=560)
        statusbar.grid(row=0, column=0, sticky='ew', padx=(0, 16))
        statusbar.bind('<Configure>', lambda e: statusbar.configure(wraplength=max(200, e.width)))
        self.lbl_progress = ttk.Label(footer, text='', style='Hint.TLabel')
        self.lbl_progress.grid(row=0, column=1, sticky='e')
        self.progress = ttk.Progressbar(self.root, mode='determinate')
        self.progress.grid(row=3, column=0, sticky='ew')
        self.log_window = tk.Toplevel(self.root)
        self.log_window.title('操作日志')
        self.log_window.geometry('800x500')
        self.log_window.minsize(560, 360)
        self.log_window.withdraw()
        self.log_window.transient(self.root)
        self.log_window.protocol('WM_DELETE_WINDOW', self.log_window.withdraw)
        self.log_window.bind('<Escape>', lambda event: self.log_window.withdraw())
        log_panel = ttk.Frame(self.log_window, padding=24)
        log_panel.pack(fill='both', expand=True)
        ttk.Label(log_panel, text='操作日志', style='PageTitle.TLabel').pack(anchor='w')
        ttk.Label(log_panel, text='记录本次运行的测量、写入和错误信息。', style='Hint.TLabel').pack(anchor='w', pady=(4, 16))
        log_actions = ttk.Frame(log_panel)
        log_actions.pack(side='bottom', fill='x', pady=(16, 0))
        ttk.Button(log_actions, text='关闭', command=self.log_window.withdraw).pack(side='right')
        ttk.Button(log_actions, text='复制日志', command=self._copy_log).pack(side='right', padx=(0, 8))
        self.logframe = ttk.Frame(log_panel, style='Panel.TFrame')
        self.logframe.pack(fill='both', expand=True)
        log_scroll = ttk.Scrollbar(self.logframe, orient='vertical')
        self.txt = tk.Text(self.logframe, height=12, wrap='word', state='disabled',
                           font=('Microsoft YaHei UI', 9), background=c['panel'], foreground=c['ink'],
                           relief='flat', padx=12, pady=8, yscrollcommand=log_scroll.set)
        log_scroll.configure(command=self.txt.yview)
        log_scroll.pack(side='right', fill='y')
        self.txt.pack(fill='both', expand=True)

        self.advanced_window = tk.Toplevel(self.root)
        self.advanced_window.title('高级设置')
        self.advanced_window.geometry('560x400')
        self.advanced_window.minsize(520, 360)
        self.advanced_window.withdraw()
        self.advanced_window.transient(self.root)
        self.advanced_window.protocol('WM_DELETE_WINDOW', self.advanced_window.withdraw)
        self.advanced_window.bind('<Escape>', lambda e: self.advanced_window.withdraw())
        advanced = ttk.Frame(self.advanced_window, padding=24)
        advanced.pack(fill='both', expand=True)
        ttk.Label(advanced, text='增益写入方式', style='Section.TLabel').pack(anchor='w', pady=(0, 8))
        self.lbl_mode_hint = ttk.Label(advanced, wraplength=480, style='Hint.TLabel')
        self.lbl_mode_hint.pack(anchor='w', pady=(8, 20))
        ttk.Label(advanced, text='WAAPI 连接与测量', style='Section.TLabel').pack(anchor='w', pady=(0, 8))
        connrow = ttk.Frame(advanced)
        connrow.pack(fill='x')
        for col, (label, var, width) in enumerate([('主机', self.host_var, 20), ('端口', self.port_var, 8), ('测量线程', self.workers_var, 8)]):
            ttk.Label(connrow, text=label, style='Hint.TLabel').grid(row=0, column=col, sticky='w', padx=(0, 12), pady=(0, 6))
            entry = ttk.Entry(connrow, textvariable=var, width=width)
            entry.grid(row=1, column=col, sticky='w', padx=(0, 12))
            self._ui_inputs.append(entry)
        ttk.Label(advanced, text='连接参数在下次连接 Wwise 时生效。', style='Hint.TLabel').pack(anchor='w', pady=(10, 0))
        ttk.Button(advanced, text='完成', command=self.advanced_window.withdraw).pack(side='bottom', anchor='e', pady=(16, 0))
        self._on_mode_change()
        for var in (self.pad_var, self.guard_var, self.reduce_var):
            var.trace_add('write', self._settings_changed)
        self.metric_var.trace_add('write', lambda *args: self._on_metric_change())
        self.music_level_var.trace_add('write', lambda *args: self._on_music_level_change())
        self.processing_kind_var.trace_add('write', lambda *args: self._on_processing_kind_change())
        self._set_buttons_working(False)

    def _choose_music_level(self, _event=None):
        for value, label in pipeline.MUSIC_WRITE_LEVELS.items():
            if label == self.music_level_choice.get():
                self.music_level_var.set(value)
                break

    def _toggle_options(self):
        if self.measure_options.winfo_manager():
            self.measure_options.pack_forget()
            self.btn_options.configure(text='展开测量选项')
        else:
            self.measure_options.pack(fill='x')
            self.btn_options.configure(text='收起测量选项')

    def _toggle_preview_details(self):
        columns = ('sound', 'lang', 'source', 'chain', 'current', 'target', 'gain', 'output', 'status')
        compact = (('sound', 'lang', 'current', 'target', 'gain', 'output', 'status') if self.mode_var.get() == 'perlang' else
                   ('sound', 'current', 'target', 'gain', 'output', 'status'))
        self.preview.configure(displaycolumns=columns if self.show_measure_details.get() else compact)
        self.preview.xview_moveto(0)

    def _show_advanced(self):
        if self.working:
            return
        self.advanced_window.deiconify()
        self.advanced_window.lift()

    def _make_edit_window(self, title, size, minimum, padding=24, style='TFrame'):
        """Keep editable content in owned, movable windows without a modal grab."""
        window = tk.Toplevel(self.root)
        window.withdraw()
        window.title(title)
        window.geometry('%dx%d' % size)
        window.minsize(*minimum)
        window.resizable(True, True)
        window.transient(self.root)
        window.configure(background=self.colors['page'])
        window.protocol('WM_DELETE_WINDOW', window.withdraw)
        window.bind('<Escape>', lambda event: window.withdraw())
        panel = ttk.Frame(window, padding=padding, style=style)
        panel.pack(fill='both', expand=True)
        window._content_panel = panel
        window._initial_size = size
        window._minimum_size = minimum
        window._shown_once = False
        return window, panel

    def _window_hint(self, parent, text, pady=0):
        label = ttk.Label(parent, text=text, style='Hint.TLabel', wraplength=560)
        label.pack(anchor='w', fill='x', pady=pady)
        label.bind('<Configure>', lambda event: label.configure(wraplength=max(200, event.width)))
        return label

    def _show_edit_window(self, window):
        if not window._shown_once:
            window.update_idletasks()
            panel = window._content_panel
            width = max(window._initial_size[0], panel.winfo_reqwidth())
            height = max(window._initial_size[1], panel.winfo_reqheight())
            geometry, minimum = fit_window((width, height), window._minimum_size,
                work_area(self.root), (self.root.winfo_rootx() + 40, self.root.winfo_rooty() + 60))
            window.minsize(*minimum)
            window.geometry('%dx%d+%d+%d' % geometry)
            window._shown_once = True
        window.deiconify()
        window.lift()

    def _show_reset(self):
        self._show_edit_window(self.reset_window)

    def _show_probability(self):
        self._show_edit_window(self.probability_window)

    def _show_write_events(self):
        self._show_edit_window(self.write_events_window)

    def _show_log(self):
        self.log_window.deiconify()
        self.log_window.lift()

    def _copy_log(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.txt.get('1.0', 'end-1c'))
        self._status('操作日志已复制')

    def _toggle_log(self):
        if self.log_window.state() != 'withdrawn':
            self.log_window.withdraw()
        else:
            self._show_log()

    def _settings_width(self, event):
        self.settings_canvas.itemconfigure(self._settings_window, width=event.width)
        width = max(240, event.width - 24)
        self.lbl_sel.configure(wraplength=width)
        if hasattr(self, 'metric_hint'):
            self.metric_hint.configure(wraplength=width)
        for name in ('music_level_hint', 'mode_summary', 'reduce_hint', 'processing_hint', 'guard_hint'):
            getattr(self, name).configure(wraplength=width)
        for label in self._target_labels:
            if label.winfo_exists():
                label.configure(wraplength=max(90, width - 132))
        self._layout_languages(width)

    def _layout_languages(self, width):
        if not self._lang_buttons:
            return
        if self.mode_var.get() == 'perlang':
            for label in getattr(self, '_language_labels', []):
                label.configure(wraplength=max(70, width - 150))
            self._lang_note.configure(wraplength=width)
            return
        widest = max(cb.winfo_reqwidth() for cb in self._lang_buttons)
        columns = 2 if 2 * (widest + 12) <= width else 1
        for i, cb in enumerate(self._lang_buttons):
            cb.grid_configure(row=i // columns, column=i % columns)
        self._lang_note.grid_configure(row=(len(self._lang_buttons) + columns - 1) // columns,
                                       columnspan=columns)
        self._lang_note.configure(wraplength=width)

    def _scroll_settings(self, event):
        widget = event.widget
        while widget is not None:
            if widget == self.settings_canvas:
                if self.settings_content.winfo_reqheight() > self.settings_canvas.winfo_height():
                    self.settings_canvas.yview_scroll(-1 if event.delta > 0 else 1, 'units')
                return 'break'
            widget = getattr(widget, 'master', None)

    def _preview_selection(self, event=None):
        selected = self.preview.selection()
        if selected:
            values = self.preview.item(selected[0], 'values')
            unit = 'LUFS-I' if self.metric_var.get() == 'integrated' else 'LUFS-M'
            self.detail_var.set('%s · %s · 源 %s %s · 固定链 %s dB · %s' %
                                (values[0], values[1], values[2], unit, values[3], values[-1]))
            self.preview_detail.xview_moveto(0)

    def _settings_changed(self, *args):
        if self._processing_switching:
            return
        self._save_processing_profile()
        self._refresh_processing_copy()
        self._invalidate_preview('设置已更改，请重新测量后应用。')

    def _invalidate_preview(self, reason):
        had_plan = self.has_plan
        self.has_plan = False
        self.has_preview = False
        if self.preview.get_children():
            self.preview_hint.configure(text=reason)
            for item in self.preview.get_children():
                tags = self.preview.item(item, 'tags')
                self.preview.item(item, tags=tuple(t for t in tags if t != 'stale') + ('stale',))
                if 'skip' not in tags and 'stale' not in tags:
                    status = self.preview.set(item, 'status')
                    self.preview.set(item, 'status', status + '；需重新测量')
            self.detail_var.set(reason)
        if had_plan:
            self._status(reason)
        self._set_buttons_working(self.working)


    def _render_preview(self):
        self.preview.delete(*self.preview.get_children())
        if not self.pipe:
            return
        def number(value):
            return '' if value is None else ('%.2f' % value if isinstance(value, (int, float)) else value)
        for i, p in enumerate(self.pipe.plan):
            note = p.get('note')
            tags = ('even',) if i % 2 == 0 else ()
            if note or p.get('padded'):
                tags += ('warning',)
            self.preview.insert('', 'end', values=(
                p.get('sound_name', p.get('name')), p.get('lang', '共用'),
                number(p.get('src_lufs', p.get('src_max_m'))),
                number(p.get('fixed_chain', round(p.get('volume', 0) + p.get('parent_chain_gain', 0) + p.get('bus_gain', 0), 3))),
                number(p.get('current_output_lufs')),
                number(p.get('target')), number(p.get('new_volume_offset', p.get('new_makeup_gain'))),
                number(p.get('output_lufs', p.get('output_max_m'))),
                (('短文件估算；' if p.get('padded') else '') + note) if note else
                '短文件估算' if p.get('padded') else
                '待写入 · 影响 %d 个音频对象' % p['member_count'] if p.get('member_count', 0) > 1 else '待写入'), tags=tags)
        kept = getattr(self.pipe, 'unchanged', [])
        kept_tags = set()
        for p in kept:
            name = p.get('sound_name', p.get('name'))
            lang = p.get('lang', '共用')
            tag = '%s[%s]' % (name, lang) if 'media_id' in p else name
            kept_tags.add((tag, p['note']))
            fixed = p.get('fixed_chain', p.get('volume', 0) + p.get('parent_chain_gain', 0) + p.get('bus_gain', 0)
                          + (p.get('makeup_gain', 0) if 'media_id' in p else p.get('source_gain', 0)))
            old = p.get('old_volume_offset', p.get('makeup_gain'))
            self.preview.insert('', 'end', values=(name, lang, number(p['src_lufs']),
                number(fixed), number(p['current_output_lufs']), number(p['target']),
                number(old), number(p['output_lufs']), p['note']), tags=('keep',))
        media_tags = {'%s[%s]' % (m['sound_name'], m['lang']): m
                      for m in getattr(self.pipe, 'medias', [])} if self.pipe.mode == 'perlang' else {}
        for name, why in self.pipe.skipped:
            if (name, why) not in kept_tags:
                source = media_tags.get(name, {})
                self.preview.insert('', 'end', values=(source.get('sound_name', name), source.get('lang', ''),
                    '', '', '', '', '', '', why), tags=('skip',))
        if self.preview.get_children():
            self.preview_empty.place_forget()
        else:
            self.preview_empty.place(relx=.5, rely=.46, anchor='center')
            self.empty_copy.configure(text='本次没有可预览的结果。请检查选区与操作日志。')
        summary = '%d 条可写入 · %d 条保持不变 · %d 条跳过 · %s / 增益 dB' % (
            len(self.pipe.plan), len(kept), len(self.pipe.skipped) - len(kept),
            'LUFS-I' if self.metric_var.get() == 'integrated' else 'LUFS-M')
        if any(len({s['lang'] for s in p.get('language_outputs', [])}) > 1 for p in self.pipe.plan):
            summary += '\n多语言按最响版本校准，其他语言可能低于目标；各语言预计 Output 见日志。'
        self.preview_hint.configure(text=summary)
        self.detail_var.set('选择一行查看完整名称。棕色文字表示估算或增益限制，详情见日志。')

    def _on_mode_change(self):
        if self._processing_switching:
            return
        if not self.processing_kind_var.get():
            self._refresh_processing_copy()
            self._toggle_preview_details()
            return
        if self.processing_kind_var.get() != 'sound':
            self.mode_var.set('object')
        self._save_processing_profile()
        self.has_selection = False
        self._langs = []
        self._language_inventory_read = False
        self.lang_vars = {}
        self._render_targets([])
        self._render_langs([])
        self._refresh_processing_copy()
        self._toggle_preview_details()
        self.lbl_sel.configure(text='增益调整方式已更改，请重新读取选区')
        self._invalidate_preview('增益调整方式已更改，请重新读取选区并测量。')

    def _refresh_processing_copy(self):
        kind = self.processing_kind_var.get()
        level = pipeline.MUSIC_WRITE_LEVELS[self.music_level_var.get()]
        scope_hint = {
            'track': 'Track 的 Make-Up Gain，影响全部音频源。',
            'segment': 'Segment 的 Make-Up Gain，全部 Track（含较安静轨道）一起变化。',
            'container': 'Playlist / Switch 的 Make-Up Gain，全部 Track（含较安静轨道）一起变化。',
        }[self.music_level_var.get()]
        self.music_level_hint.configure(text=scope_hint)
        self.music_level_choice.set(level)
        independent = kind == 'sound' and self.mode_var.get() == 'perlang'
        target = level if kind == 'music' else '各语言音频源' if independent else 'Sound'
        self.language_title.configure(text='语言与目标响度' if independent else '处理语言')
        self.language_caption.configure(text='分别调整' if independent else '语音选基准语言')
        self.target_title.configure(text='响度标准' if independent else 'Bus 目标响度')
        if independent:
            self.frm_targets.pack_forget()
        else:
            self.frm_targets.pack(fill='x', after=self.metric_hint)
        self.lbl_mode_hint.configure(text='写入 %s 的 Make-Up Gain。Output 计入源、父级和 Bus 固定增益；\n'
            '效果器、RTPC、状态和距离衰减需通过实际播放复核。' % target)
        self.mode_summary.configure(text='写入 %s 的 Make-Up Gain' % target)
        label = processing.KINDS.get(kind, '请选择处理类型')
        rule = processing.RULES[self.reduce_var.get()]
        self.processing_summary_var.set('%s · %s' % (label, rule) if kind else label)
        self.reduce_hint.configure(text='按路由后 Output 判断，未超标保持原增益。'
                                   if self.reduce_var.get() else '按路由后 Output 调整，较小声的对象也会提高增益。')
        self.guard_hint.configure(text='真峰值优先：可能达不到目标响度，预览会注明差值。'
            if self.guard_var.get() else '目标响度优先：不按 0 dBTP 降低增益，需检查最终输出峰值。')
        self.processing_hint.configure(text=(
            '只处理 Music Track，按下方所选层级写入。' if kind == 'music' else
            '分别调整语言 Make-Up Gain，共享 Sound 增益保持原值。' if independent else
            '只处理 Sound，包括音效与人声。' if kind == 'sound' else
            '先选择处理类型，展开对应选项。'))

    def _save_processing_profile(self):
        kind = self._active_processing_kind
        if not kind or self._processing_switching:
            return
        self._bus_targets_by_metric[self._active_metric].update(
            {name: var.get() for name, var in self._target_entries.items()})
        self.bus_targets = dict(self._bus_targets_by_metric[self._active_metric])
        self._language_targets_by_metric[self._active_metric].update(
            {name: var.get() for name, var in self._language_target_entries.items()})
        self.processing_profiles[kind] = {
            'reduce_only': self.reduce_var.get(), 'metric': self.metric_var.get(),
            'peak_guard': self.guard_var.get(),
            'music_write_level': self.music_level_var.get(),
            'write_mode': self.mode_var.get() if kind == 'sound' else 'object',
            'language_targets': {metric: dict(values) for metric, values in self._language_targets_by_metric.items()},
            'targets': {metric: dict(values) for metric, values in self._bus_targets_by_metric.items()}}
        try:
            processing.save_profiles(BASE, self.processing_profiles)
        except OSError as exc:
            self.log('处理偏好无法保存，本次选择仍有效：%s' % exc)

    def _on_processing_kind_change(self):
        kind = self.processing_kind_var.get()
        if kind == self._active_processing_kind:
            return
        if self.working or kind not in processing.KINDS:
            self.processing_kind_var.set(self._active_processing_kind)
            return
        self._save_processing_profile()
        self._processing_switching = True
        self._active_processing_kind = kind
        profile = self.processing_profiles[kind]
        self._bus_targets_by_metric = {metric: dict(values) for metric, values in profile['targets'].items()}
        self._language_targets_by_metric = {metric: dict(profile.get('language_targets', {}).get(metric, {}))
                                            for metric in ('momentary', 'integrated')}
        self._language_target_entries = {}
        self._langs = []
        self._language_inventory_read = False
        self.mode_var.set(profile.get('write_mode', 'object') if kind == 'sound' else 'object')
        self._active_metric = profile['metric']
        self.bus_targets = dict(self._bus_targets_by_metric[self._active_metric])
        self.music_level_var.set(profile['music_write_level'])
        self.metric_var.set(profile['metric'])
        self.guard_var.set(profile['peak_guard'])
        self.reduce_var.set(profile['reduce_only'])
        self.has_selection = False
        self._buses = []
        self._render_targets([])
        self._ui_inputs = [w for w in self._ui_inputs if w not in self._lang_buttons]
        for widget in self.frm_langs.winfo_children():
            widget.destroy()
        self.lang_vars, self._lang_buttons = {}, []
        ttk.Label(self.frm_langs, text='读取选区后显示可用语言', style='Hint.TLabel').pack(anchor='w')
        self.processing_options.pack(fill='x', after=self.processing_hint)
        if kind == 'music':
            self.sound_options.pack_forget()
            self.music_options.pack(fill='x', before=self.rule_options)
        else:
            self.music_options.pack_forget()
            self.sound_options.pack(fill='x', before=self.rule_options)
        if self.pipe:
            self.pipe.processing_kind = kind
            self.pipe.selection_processing_kind = None
            self.pipe.sounds, self.pipe.rows, self.pipe.plan, self.pipe.medias = [], [], [], []
        self._processing_switching = False
        self.lbl_sel.configure(text='已选择%s，请重新读取选区' % processing.KINDS[kind])
        self.settings_canvas.yview_moveto(0)
        self._refresh_processing_copy()
        self._toggle_preview_details()
        self._on_metric_change()
        self._save_processing_profile()
        self._invalidate_preview('处理类型已更改，请重新读取选区并测量。')

    def _on_music_level_change(self):
        if self._processing_switching:
            return
        self.has_selection = False
        self.lbl_sel.configure(text='音乐写入层级已更改，请重新读取选区')
        self._refresh_processing_copy()
        self._save_processing_profile()
        self._invalidate_preview('音乐写入层级已更改，请重新读取选区并测量。')

    def _on_metric_change(self):
        if self._processing_switching:
            return
        metric = self.metric_var.get()
        if metric != self._active_metric:
            self._bus_targets_by_metric[self._active_metric].update(
                {name: var.get() for name, var in self._target_entries.items()})
            self._language_targets_by_metric[self._active_metric].update(
                {name: var.get() for name, var in self._language_target_entries.items()})
            self._active_metric = metric
            self.bus_targets = dict(self._bus_targets_by_metric[metric])
            self._render_targets(self._buses)
            if self.mode_var.get() == 'perlang':
                self._render_langs(self._langs)
        unit = 'LUFS-I' if metric == 'integrated' else 'LUFS-M'
        self.target_unit.configure(text=unit)
        self.preview.heading('source', text='源 ' + unit)
        self.metric_hint.configure(text=(
            '整段综合响度，按完整增益与路由链计算 Output。'
            if metric == 'integrated' else '400ms 最大瞬时响度，按完整增益与路由链计算 Output。'))
        self._invalidate_preview('响度标准已更改，请重新测量后应用。')
        self._save_processing_profile()

    # ---------------- 日志 / 状态 ----------------

    def _build_update_ui(self):
        self.update_window = tk.Toplevel(self.root)
        self.update_window.title('程序更新')
        self.update_window.geometry('640x580')
        self.update_window.minsize(560, 500)
        self.update_window.withdraw()
        self.update_window.transient(self.root)
        self.update_window.protocol('WM_DELETE_WINDOW', self._close_update_window)
        self.update_window.configure(background=self.colors['page'])
        # Reserve the footer before allocating space to the resizable content.
        # Packing it last can compress the buttons below their text height.
        footer = ttk.Frame(self.update_window, padding=(24, 0, 24, 20))
        footer.pack(side='bottom', fill='x')
        ttk.Separator(footer).pack(fill='x', pady=(0, 12))
        actions = ttk.Frame(footer)
        actions.pack(fill='x')
        self.btn_update_install = ttk.Button(actions, text='下载并更新', style='Primary.TButton',
            state='disabled', command=self.on_install_update)
        self.btn_update_install.pack(side='right')
        self.btn_update_cancel = ttk.Button(actions, text='取消下载', state='disabled', command=self.update_cancel.set)
        self.btn_update_cancel.pack(side='right', padx=(0, 8))

        panel = ttk.Frame(self.update_window, padding=(24, 20, 24, 16))
        panel.pack(fill='both', expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(5, weight=1)
        header = ttk.Frame(panel)
        header.grid(row=0, column=0, sticky='ew', pady=(0, 16))
        ttk.Label(header, text='程序更新', style='PageTitle.TLabel').pack(side='left')
        ttk.Label(header, text='当前版本 v' + self.update_info['version'], style='Hint.TLabel').pack(side='right')
        settings = ttk.Frame(panel)
        settings.grid(row=1, column=0, sticky='ew')
        self.update_auto_var = tk.BooleanVar(value=self.update_config['auto_check'])
        self.update_auto_check = ttk.Checkbutton(settings, text='启动时自动检查更新', variable=self.update_auto_var)
        self.update_auto_check.pack(side='left')
        self.btn_update_check = ttk.Button(settings, text='检查更新', command=self.on_check_update)
        self.btn_update_check.pack(side='right')
        self.btn_update_save = ttk.Button(settings, text='保存更新设置', command=self.on_save_update_config)
        self.btn_update_save.pack(side='right', padx=(8, 8))
        self.update_status_var = tk.StringVar(value=self.update_config_error or '点击「检查更新」获取最新正式版本。')
        status = ttk.Frame(panel)
        status.grid(row=2, column=0, sticky='ew', pady=(16, 6))
        status.columnconfigure(0, weight=1)
        self.update_status_text = tk.Text(status, height=2, width=1, wrap='word', state='disabled',
            font=('Microsoft YaHei UI', 9), background=self.colors['page'], foreground=self.colors['muted'],
            relief='flat', highlightthickness=0, padx=0, pady=0,
            selectbackground=self.colors['select'], selectforeground=self.colors['ink'])
        self.update_status_text.grid(row=0, column=0, sticky='ew')
        self.update_status_scroll = ttk.Scrollbar(status, orient='vertical', command=self.update_status_text.yview)
        self.update_status_scroll.grid(row=0, column=1, sticky='ns', padx=(8, 0))
        def status_scroll(first, last):
            self.update_status_scroll.set(first, last)
            if float(first) <= 0 and float(last) >= 1:
                self.update_status_scroll.grid_remove()
            else:
                self.update_status_scroll.grid()
        self.update_status_text.configure(yscrollcommand=status_scroll)
        self.update_status_var.trace_add('write', self._render_update_status)
        self._render_update_status()
        self.update_progress = ttk.Progressbar(panel, mode='determinate')
        self.update_progress.grid(row=3, column=0, sticky='ew', pady=(0, 16))
        ttk.Label(panel, text='更新说明', style='Section.TLabel').grid(row=4, column=0, sticky='w', pady=(0, 8))
        notes = ttk.Frame(panel, style='Panel.TFrame')
        notes.grid(row=5, column=0, sticky='nsew')
        notes.columnconfigure(0, weight=1)
        notes.rowconfigure(0, weight=1)
        self.update_notes = tk.Text(notes, height=3, width=1, wrap='word', state='disabled',
            font=('Microsoft YaHei UI', 9), background=self.colors['panel'], foreground=self.colors['ink'],
            relief='flat', highlightthickness=0, padx=12, pady=10,
            selectbackground=self.colors['select'], selectforeground=self.colors['ink'])
        self.update_notes.grid(row=0, column=0, sticky='nsew')
        self.update_notes_scroll = ttk.Scrollbar(notes, orient='vertical', command=self.update_notes.yview)
        self.update_notes_scroll.grid(row=0, column=1, sticky='ns')
        self.update_notes.configure(yscrollcommand=self.update_notes_scroll.set)
        self.update_notes.tag_configure('heading', font=('Microsoft YaHei UI', 11, 'bold'), spacing1=8, spacing3=6)
        self.update_notes.tag_configure('version', font=('Microsoft YaHei UI', 10, 'bold'), spacing1=6, spacing3=4)
        self.update_notes.tag_configure('body', spacing3=4)
        self._set_update_notes('检查更新后，这里会显示新版说明。')
        # Fit fixed controls at the current Windows font/DPI scale.
        self.update_window.update_idletasks()
        min_width = max(560, settings.winfo_reqwidth() + 48)
        min_height = max(500, panel.winfo_reqheight() + footer.winfo_reqheight())
        self.update_window.minsize(min_width, min_height)
        self.update_window.geometry('%dx%d' % (max(640, min_width), max(580, min_height)))

    def _render_update_status(self, *_):
        self.update_status_text.configure(state='normal')
        self.update_status_text.delete('1.0', 'end')
        self.update_status_text.insert('1.0', self._public_update_message(self.update_status_var.get()))
        self.update_status_text.configure(state='disabled')
        self.update_status_text.yview_moveto(0)

    def _set_update_notes(self, notes):
        self.update_notes.configure(state='normal')
        self.update_notes.delete('1.0', 'end')
        for line in self._public_update_message(notes).splitlines():
            heading = re.match(r'^(#{1,6})\s+(.+?)\s*#*\s*$', line)
            tag = 'body'
            if heading:
                line = heading.group(2)
                tag = 'heading' if len(heading.group(1)) == 1 else 'version'
            self.update_notes.insert('end', line + '\n', tag)
        self.update_notes.configure(state='disabled')
        self.update_notes.yview_moveto(0)

    def _public_update_message(self, message):
        return updater.public_message(message, self.update_config.get('repository', ''))

    def _build_feedback_ui(self):
        self.feedback_sending = False
        self.feedback_sent = False
        self.feedback_window = tk.Toplevel(self.root)
        self.feedback_window.title('意见反馈')
        self.feedback_window.withdraw()
        self.feedback_window.transient(self.root)
        self.feedback_window.configure(background=self.colors['page'])
        self.feedback_window.protocol('WM_DELETE_WINDOW', self.feedback_window.withdraw)
        footer = ttk.Frame(self.feedback_window, padding=(24, 0, 24, 20))
        footer.pack(side='bottom', fill='x')
        ttk.Separator(footer).pack(fill='x', pady=(0, 12))
        actions = ttk.Frame(footer)
        actions.pack(fill='x')
        self.btn_feedback_send = ttk.Button(actions, text='发送反馈', style='Primary.TButton', command=self.on_send_feedback)
        self.btn_feedback_send.pack(side='right')
        self.btn_feedback_copy = ttk.Button(actions, text='复制反馈', command=self.on_copy_feedback)
        self.btn_feedback_copy.pack(side='right', padx=(0, 8))
        ttk.Button(actions, text='关闭', command=self.feedback_window.withdraw).pack(side='left')
        panel = ttk.Frame(self.feedback_window, padding=(24, 20, 24, 16))
        panel.pack(fill='both', expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(6, weight=1)
        ttk.Label(panel, text='意见反馈', style='PageTitle.TLabel').grid(row=0, column=0, sticky='w')
        hint = ttk.Label(panel, text='直接发送给开发者。仅提交填写的内容和程序版本，不上传工程或日志。',
                         style='Hint.TLabel', wraplength=512)
        hint.grid(row=1, column=0, sticky='ew', pady=(6, 16))
        ttk.Label(panel, text='反馈标题（必填，最多 80 字）').grid(row=2, column=0, sticky='w')
        self.feedback_title_var = tk.StringVar()
        self.feedback_title_entry = ttk.Entry(panel, textvariable=self.feedback_title_var)
        self.feedback_title_entry.grid(row=3, column=0, sticky='ew', pady=(6, 12))
        ttk.Label(panel, text='联系邮箱（选填，方便回复）').grid(row=4, column=0, sticky='w')
        self.feedback_email_var = tk.StringVar()
        self.feedback_email_entry = ttk.Entry(panel, textvariable=self.feedback_email_var)
        self.feedback_email_entry.grid(row=5, column=0, sticky='ew', pady=(6, 12))
        content_group = ttk.Frame(panel)
        content_group.grid(row=6, column=0, sticky='nsew')
        content_group.columnconfigure(0, weight=1)
        content_group.rowconfigure(1, weight=1)
        ttk.Label(content_group, text='反馈内容（必填）').grid(row=0, column=0, sticky='w', pady=(0, 6))
        self.feedback_text = tk.Text(content_group, height=8, width=1, wrap='word', undo=True,
            font=('Microsoft YaHei UI', 10), background=self.colors['panel'], foreground=self.colors['ink'],
            relief='flat', highlightthickness=1, highlightbackground=self.colors['line'],
            highlightcolor=self.colors['accent'], padx=12, pady=10,
            selectbackground=self.colors['select'], selectforeground=self.colors['ink'])
        self.feedback_text.grid(row=1, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(content_group, orient='vertical', command=self.feedback_text.yview)
        scroll.grid(row=1, column=1, sticky='ns')
        self.feedback_text.configure(yscrollcommand=scroll.set)
        # Tab moves to the next control; Ctrl+Tab inserts a tab in the text.
        self.feedback_text.bind('<Tab>', lambda event: (event.widget.tk_focusNext().focus_set(), 'break')[1])
        self.feedback_text.bind('<Shift-Tab>', lambda event: (event.widget.tk_focusPrev().focus_set(), 'break')[1])
        self.feedback_status_var = tk.StringVar(value='可以描述操作步骤、遇到的问题，或希望新增的功能。')
        self.feedback_status = ttk.Label(panel, textvariable=self.feedback_status_var, style='Hint.TLabel', wraplength=512)
        self.feedback_status.grid(row=7, column=0, sticky='ew', pady=(12, 0))
        panel.bind('<Configure>', lambda event: [label.configure(wraplength=max(1, event.width - 48))
                                                for label in (hint, self.feedback_status)])
        for var in (self.feedback_title_var, self.feedback_email_var):
            var.trace_add('write', self._feedback_changed)
        self.feedback_text.bind('<<Modified>>', self._feedback_text_changed)
        self.feedback_window.update_idletasks()
        min_width = max(560, actions.winfo_reqwidth() + 48)
        min_height = max(560, panel.winfo_reqheight() + footer.winfo_reqheight())
        self.feedback_window.minsize(min_width, min_height)
        self.feedback_window.geometry('%dx%d' % (max(640, min_width), max(620, min_height)))

    def on_feedback(self):
        self.feedback_window.deiconify()
        self.feedback_window.lift()
        if not self.feedback_sending:
            self.feedback_title_entry.focus_set()

    def _feedback_text_changed(self, event=None):
        if self.feedback_text.edit_modified():
            self.feedback_text.edit_modified(False)
            self._feedback_changed()

    def _feedback_changed(self, *_):
        if self.feedback_sending:
            return
        self.feedback_sent = False
        self.feedback_status_var.set('仅提交填写的内容和程序版本；反馈内容最多 %s 字。' % feedback.MAX_CONTENT_CHARS)
        self.btn_feedback_send.configure(state='normal')

    def _feedback_payload(self):
        return feedback.compose(self.feedback_title_var.get(), self.feedback_text.get('1.0', 'end-1c'),
                                self.update_info['version'], self.feedback_email_var.get())

    def _feedback_controls(self):
        for widget in (self.feedback_title_entry, self.feedback_email_entry, self.feedback_text):
            widget.configure(state='disabled' if self.feedback_sending else 'normal')
        self.btn_feedback_send.configure(text='正在发送…' if self.feedback_sending else '发送反馈',
            state='disabled' if self.feedback_sending or self.feedback_sent else 'normal')

    def on_copy_feedback(self):
        try:
            payload = self._feedback_payload()
        except feedback.FeedbackError as exc:
            self.feedback_status_var.set(str(exc))
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(feedback.plain_text(payload))
        self.feedback_status_var.set('反馈已复制。' + ('仍在等待提交结果。' if self.feedback_sending else ''))

    def on_send_feedback(self):
        if self.feedback_sending or self.feedback_sent:
            return
        if self.update_downloading:
            self.feedback_status_var.set('正在安装更新，请更新完成后再发送反馈。')
            return
        try:
            payload = self._feedback_payload()
            feedback.validate_endpoint(feedback.ENDPOINT)
        except feedback.FeedbackError as exc:
            self.feedback_status_var.set(str(exc))
            return
        self.feedback_sending = True
        self.feedback_status_var.set('正在发送反馈，请稍候…')
        self._feedback_controls()
        def worker():
            try:
                feedback.submit(payload)
                self.q.put(('feedback_sent',))
            except feedback.FeedbackError as exc:
                self.q.put(('feedback_failed', str(exc)))
            except Exception:
                self.q.put(('feedback_failed', '提交结果未确认，内容已保留，请稍后重试。'))
        threading.Thread(target=worker, daemon=True).start()

    def _close_update_window(self):
        if self.update_downloading:
            self.update_cancel.set()
        self.update_window.withdraw()

    def _update_controls(self):
        if not hasattr(self, 'update_window'):
            return
        busy = self.update_check_running or self.update_downloading or self.working
        for widget in (self.update_auto_check, self.btn_update_save, self.btn_update_check):
            widget.configure(state='disabled' if busy else 'normal')
        self.btn_update_install.configure(state='normal' if self.available_release and not busy and getattr(sys, 'frozen', False) else 'disabled')
        self.btn_update_cancel.configure(state='normal' if self.update_downloading else 'disabled')

    def on_updates(self):
        if self.working:
            return
        self.update_window.deiconify()
        self.update_window.lift()
        if not self.update_config['repository']:
            self.update_status_var.set('此版本未配置更新服务，请通过「意见反馈」联系发布者。')
        elif not self.update_check_running and not self.available_release:
            self.on_check_update()

    def on_save_update_config(self):
        if self.working or self.update_check_running or self.update_downloading:
            return
        try:
            config = {**self.update_config,
                      'auto_check': self.update_auto_var.get(), 'last_check': 0}
            updater.save_config(BASE, config)
            self.update_config = config
            self.available_release = None
            self.btn_update.configure(text='检查更新')
            self.aux_menu.set_label(self.help_menu, '帮助')
            self.update_status_var.set('更新设置已保存，点击「检查更新」获取正式版本。')
            self._update_controls()
        except Exception as exc:
            self.update_status_var.set('无法保存更新设置：' + str(exc))

    def _auto_check_update(self):
        if (self.working or not self.update_config['repository'] or not self.update_config['auto_check'] or
                time.time() - self.update_config['last_check'] < 3600):
            return
        self.on_check_update(automatic=True)

    def on_check_update(self, automatic=False):
        if self.working or self.update_check_running or self.update_downloading:
            return
        if not self.update_config['repository']:
            self.update_status_var.set('此版本未配置更新服务，请通过「意见反馈」联系发布者。')
            return
        self.update_check_running = True
        self.update_status_var.set('正在检查更新…')
        self._update_controls()
        repository = self.update_config['repository']
        def worker():
            try:
                release = updater.check_release(repository, self.update_info['version'])
                self.q.put(('update_checked', release))
            except Exception as exc:
                self.q.put(('update_failed', str(exc)))
        threading.Thread(target=worker, daemon=True).start()

    def on_install_update(self):
        if self.working or not self.available_release or not getattr(sys, 'frozen', False):
            return
        release = self.available_release
        try:
            updater.preflight_installation(BASE)
        except updater.UpdateError as exc:
            self.update_status_var.set(str(exc))
            return
        if not messagebox.askyesno('安装更新', '将下载 v%s，校验完成后关闭本工具、安装并重新启动。\n\n'
                '请先保存 Wwise 工程。撤回快照与写入历史会保留。\n确认更新？' % release['version'], parent=self.update_window):
            return
        self.update_downloading = True
        self.update_cancel.clear()
        self.update_status_var.set('正在下载更新…')
        self._set_buttons_working(True)
        def progress(done, total, message=''):
            self.q.put(('update_progress', done, total, message))
        def worker():
            try:
                stage = updater.stage_release(release, progress, self.update_cancel)
                if self.update_cancel.is_set():
                    raise updater.UpdateError('已取消安装，当前版本保持不变。')
                self.q.put(('update_progress', release['size'], release['size'], '正在启动安装组件…'))
                updater.start_installer(stage, BASE, release)
                self.q.put(('update_restart',))
            except Exception as exc:
                self.q.put(('update_failed', str(exc)))
        threading.Thread(target=worker, daemon=True).start()

    def log(self, msg):
        self.q.put(('log', msg))

    def _status(self, msg):
        self.status_var.set(msg)
        if self.working:
            self.step_var.set(msg)
        elif self.has_plan:
            self.step_var.set('核对预览结果后，点击「应用到 Wwise」。')
        elif self.has_selection:
            self.step_var.set('设置目标响度，然后点击「测量并预览」。')
        else:
            self.step_var.set('在 Wwise 中选好对象，再点击「读取选区」。' if self.pipe and self.pipe.client else '先连接 Wwise，再读取选区。')

    def _append_log(self, msg):
        self._append_logs([msg])

    def _append_logs(self, messages):
        if not messages:
            return
        self.txt.configure(state='normal')
        stamp = time.strftime('%H:%M:%S')
        self.txt.insert('end', ''.join('[%s] %s\n' % (stamp, msg) for msg in messages))
        self.txt.see('end')
        self.txt.configure(state='disabled')

    def set_progress(self, done, total, msg):
        self.q.put(('progress', done, total, msg))

    # ---------------- 队列轮询 ----------------

    def _poll_queue(self):
        """轮询工作线程消息。

        关键：单条消息处理异常**绝不能**打断 after 链，否则整个 UI
        从此永久僵死（日志仍在追加但界面再不刷新）。
        所以每条消息单独 try/except，且 self.root.after 放在 finally 里。
        """
        logs, progress = [], None
        def report_error():
            try:
                self._append_log('UI 更新异常：%s'
                                 % traceback.format_exc(limit=1).strip())
            except Exception:
                pass
        def flush():
            nonlocal progress
            # Clear pending messages before touching widgets: one damaged widget
            # must never suppress the control message already removed from q.
            pending_logs, pending_progress = list(logs), progress
            logs.clear()
            progress = None
            if pending_logs:
                try:
                    self._append_logs(pending_logs)
                except Exception:
                    report_error()
            if pending_progress is not None:
                try:
                    self._handle_msg(pending_progress)
                except Exception:
                    report_error()
        deadline = time.perf_counter() + .008
        processed = 0
        try:
            while processed < 512 and time.perf_counter() < deadline:
                try:
                    item = self.q.get_nowait()
                except queue.Empty:
                    break
                try:
                    processed += 1
                    if item[0] == 'log':
                        logs.append(item[1])
                    elif item[0] == 'progress':
                        progress = item
                    else:
                        flush()
                        self._handle_msg(item)
                except Exception:
                    # 单条消息失败只记日志，不影响后续消息与 UI 刷新
                    report_error()
        finally:
            try:
                flush()
            except Exception:
                pass
            try:
                self.root.after(1 if not self.q.empty() else 16, self._poll_queue)
            except Exception:
                pass

    def _handle_msg(self, item):
        kind = item[0]
        if kind in ('feedback_sent', 'feedback_failed'):
            self.feedback_sending = False
            self.feedback_sent = kind == 'feedback_sent'
            self.feedback_status_var.set('反馈已提交，谢谢你的反馈。' if self.feedback_sent else item[1])
            self._feedback_controls()
        elif kind == 'update_checked':
            self.update_check_running = False
            self.available_release = item[1]
            self.update_config['last_check'] = time.time()
            try:
                updater.save_config(BASE, self.update_config)
            except Exception as exc:
                self._append_log('更新检查设置未保存：' + self._public_update_message(exc))
            release = self.available_release
            self.update_status_var.set('发现新版本 v%s，可下载并更新。' % release['version'] if release else '当前 v%s 已是最新正式版本。' % self.update_info['version'])
            self._set_update_notes(release['notes'] or '发布者未提供本版本说明。' if release else '当前版本无需更新。')
            self.btn_update.configure(text='发现新版本' if release else '检查更新')
            self.aux_menu.set_label(self.help_menu, '帮助（有更新）' if release else '帮助')
            self._update_controls()
        elif kind == 'update_progress':
            self.update_progress.configure(value=100 * item[1] / item[2] if item[2] else 0)
            self.update_status_var.set(item[3] or '正在下载：%.1f / %.1f MB' % (item[1] / 1048576, item[2] / 1048576))
        elif kind == 'update_failed':
            downloading = self.update_downloading
            self.update_downloading = False
            self.update_check_running = False
            self.update_status_var.set(item[1])
            self._append_log('程序更新：' + self._public_update_message(item[1]))
            if downloading:
                self._set_buttons_working(False)
            self._update_controls()
        elif kind == 'update_restart':
            if self.pipe and self.pipe.client:
                try:
                    self.pipe.client.disconnect()
                except Exception:
                    pass
            self.root.destroy()
        elif kind == 'log':
            self._append_log(item[1])
        elif kind == 'progress':
            _, done, total, msg = item
            pct = int(done * 100 / total) if total else 0
            self.progress.configure(value=pct)
            self.lbl_progress.configure(text='%s %d/%d' % (msg, done, total))
        elif kind == 'connected':
            ver = item[1]
            self.lbl_conn.configure(text='已连接 ' + ver, foreground='#287149')
            self._status('已连接 Wwise %s，请在 Wwise 中选好对象后点「读取」' % ver)
            self.progress.configure(value=0)
        elif kind == 'selection':
            # item = ('selection', n_sound, bus_list, lang_list, n_media, mode)
            _, n_sound, buses, langs, n_media, mode = item
            self.has_selection = True
            self._language_inventory_read = True
            self.preview.delete(*self.preview.get_children())
            self.preview_empty.place(relx=.5, rely=.46, anchor='center')
            self.empty_copy.configure(text='选区已就绪。设置左侧目标后，点击「测量并预览」。')
            self.preview_hint.configure(text='选区已更新，等待测量。')
            self.detail_var.set('选择结果行，查看完整对象名称和状态。')
            self.has_plan = False
            self.has_preview = False
            if mode == 'perlang':
                self.lbl_sel.configure(
                    text='%d 个 Sound，%d 个 Bus，%d 个语言音频源'
                         % (n_sound, len(buses), n_media))
            else:
                label = processing.KINDS.get(self.processing_kind_var.get(), '音频')
                excluded = len(getattr(self.pipe, 'excluded_objects', []))
                suffix = '；排除其他类型 %d 个' % excluded if excluded else ''
                self.lbl_sel.configure(text='%s：%d 个对象，%d 个 Bus%s'
                                      % (label, n_sound, len(buses), suffix))
            self._render_targets(buses)
            self._render_langs(langs)
            self._status('请先勾选要校准的语音基准语言。' if self._checked_langs() == []
                         else '已读取选区，可测量')
            self.progress.configure(value=0)
        elif kind == 'plan_ready':
            n_plan, n_skip = item[1], item[2]
            self.has_plan = bool(n_plan)
            self.has_preview = bool(n_plan or n_skip)
            self._render_preview()
            self.tabs.select(self.settings_page)
            self._status('计划就绪：%d 条待写入，%d 条跳过' % (n_plan, n_skip))
            self.progress.configure(value=100)
        elif kind == 'applied':
            n = item[1]
            location = item[2] if len(item) > 2 else '对象属性'
            self._invalidate_preview('写入已完成。再次调整前，请重新读取选区并测量。')
            self.has_selection = False
            self.lbl_sel.configure(text='写入已完成，请重新读取选区')
            self._status('完成：%d 条 %s 已写入并回读验证。请 Ctrl+S 保存' % (n, location))
            if len(item) > 3 and item[3]:
                self._render_write_report(item[3])
            else:
                messagebox.showinfo(
                    '完成',
                    '已写入并回读验证 %d 条 %s。\n\n记得在 Wwise 中按 Ctrl+S 保存项目！' % (n, location))
        elif kind == 'write_report':
            self._render_write_report(item[1])
        elif kind == 'event_exported':
            self.event_file_var.set(item[1])
            self.last_write_report['xlsx_path'] = item[1]
            self._status('事件名单 Excel 已保存：' + item[1])
        elif kind == 'reverted':
            n = item[1]
            self._invalidate_preview('已撤回写入，请重新读取选区并测量。')
            self.has_selection = False
            self.lbl_sel.configure(text='撤回已完成，请重新读取选区')
            self._status('已撤回 %d 条。请在 Wwise 中 Ctrl+S 保存' % n)
            messagebox.showinfo(
                '撤回完成',
                '已恢复 %d 条到写入前的值。\n\n'
                '记得在 Wwise 中按 Ctrl+S 保存项目！' % n)
        elif kind == 'error':
            self._append_log('错误：' + item[1])
            if not (self.pipe and self.pipe.client):
                self.lbl_conn.configure(text='未连接 Wwise', foreground='#A13232')
            self._status('操作失败，请查看日志后重试')
            messagebox.showerror('错误', item[1])
        elif kind == 'reset_preview':
            self._confirm_reset(item[1], item[2])
        elif kind == 'prob_preview':
            self._confirm_probability(item[1])
        elif kind == 'idle':
            self._set_buttons_working(bool(getattr(self, '_pending_confirmation', None)))
            self.progress.configure(value=0)
            self.lbl_progress.configure(text='')

    # ---------------- 目标 / 语言渲染 ----------------

    def _render_targets(self, buses):
        self._buses = list(buses)
        for w in self.frm_targets.winfo_children():
            w.destroy()
        self._target_entries = {}
        self._target_labels = []
        if self.mode_var.get() == 'perlang':
            return
        if not buses:
            ttk.Label(self.frm_targets, text='未发现 Bus', style='Hint.TLabel').pack(anchor='w')
            return
        for bus_name, count in buses:
            row = ttk.Frame(self.frm_targets)
            row.pack(fill='x', pady=(4, 8))
            row.columnconfigure(0, weight=1)
            label = ttk.Label(row, text=bus_name, wraplength=max(90, self.settings_canvas.winfo_width() - 156), anchor='w')
            label.grid(row=0, column=0, sticky='ew', padx=(0, 8))
            self._target_labels.append(label)
            ttk.Label(row, text='%d 条音频' % count, style='Hint.TLabel').grid(row=1, column=0, sticky='w')
            unit = 'LUFS-I' if self.metric_var.get() == 'integrated' else 'LUFS-M'
            ttk.Label(row, text=unit, style='Hint.TLabel').grid(row=0, column=2, rowspan=2, padx=(8, 0))
            default = '-13.0' if self.metric_var.get() == 'momentary' and 'ultra' in str(bus_name).lower() else '-24.0'
            var = tk.StringVar(value=self.bus_targets.get(bus_name, default))
            entry = ttk.Entry(row, textvariable=var, width=7, justify='right')
            entry.grid(row=0, column=1, rowspan=2)
            self._ui_inputs.append(entry)
            self._target_entries[bus_name] = var
            var.trace_add('write', self._settings_changed)

    def _render_langs(self, langs):
        previous = {lg: var.get() for lg, var in self.lang_vars.items()}
        self._langs = list(langs)
        mode = self.mode_var.get()
        choices = language_choices.default_choices(langs, previous, self.processing_kind_var.get(), mode)
        self._language_target_entries = {}
        self._language_labels = []
        self._ui_inputs = [w for w in self._ui_inputs if w not in self._lang_buttons]
        for w in self.frm_langs.winfo_children():
            w.destroy()
        self.lang_vars = {}
        self._lang_buttons = []
        self.language_group.pack(fill='x', before=self.target_separator)
        if not langs:
            text = ('未找到语言源，请检查选区中的音频文件。' if self._language_inventory_read else
                    '读取选区后显示语言与目标。' if mode == 'perlang' else '读取选区后显示可用语言。')
            ttk.Label(self.frm_langs, text=text,
                      style='Hint.TLabel').pack(anchor='w')
            return
        self.frm_langs.columnconfigure(0, weight=1)
        for i, (lg, cnt) in enumerate(langs):
            var = tk.BooleanVar(value=choices[lg])
            self.lang_vars[lg] = var
            cb = ttk.Checkbutton(self.frm_langs, text='%s (%d)' % (lg, cnt), variable=var)
            if mode == 'perlang':
                row = ttk.Frame(self.frm_langs)
                row.grid(row=i, column=0, sticky='ew', pady=(4, 6))
                row.columnconfigure(1, weight=1)
                cb.destroy()
                cb = ttk.Checkbutton(row, variable=var)
                cb.grid(row=0, column=0, rowspan=2, sticky='nw', padx=(0, 4))
                label = ttk.Label(row, text=lg, wraplength=140)
                label.grid(row=0, column=1, sticky='ew', padx=(0, 4))
                self._language_labels.append(label)
                ttk.Label(row, text='%d 个音频源' % cnt, style='Hint.TLabel').grid(row=1, column=1, sticky='w')
                default = processing.default_language_target(lg)
                value = self._language_targets_by_metric[self.metric_var.get()].get(lg, default)
                target_var = tk.StringVar(value=value)
                self._language_target_entries[lg] = target_var
                entry = ttk.Entry(row, textvariable=target_var, width=7, justify='right')
                entry.grid(row=0, column=2, rowspan=2, padx=(4, 0))
                unit = 'LUFS-I' if self.metric_var.get() == 'integrated' else 'LUFS-M'
                ttk.Label(row, text=unit, style='Hint.TLabel').grid(row=0, column=3, rowspan=2, padx=(6, 0))
                self._ui_inputs.append(entry)
                target_var.trace_add('write', self._settings_changed)
            else:
                cb.grid(row=i // 2, column=i % 2, sticky='w', padx=(0, 12))
            self._lang_buttons.append(cb)
            self._ui_inputs.append(cb)
            var.trace_add('write', self._language_selection_changed)
        self._lang_note = ttk.Label(self.frm_langs,
            text=language_choices.selection_hint(choices, mode),
            style='Hint.TLabel', wraplength=290)
        self._lang_note.grid(row=len(langs), column=0, sticky='w', pady=(6, 0))
        self._layout_languages(max(240, self.settings_canvas.winfo_width() - 24))

    def _language_selection_changed(self, *args):
        if hasattr(self, '_lang_note'):
            self._lang_note.configure(text=language_choices.selection_hint(
                {lg: var.get() for lg, var in self.lang_vars.items()}, self.mode_var.get()))
        self._settings_changed()

    # ---------------- 按钮状态 ----------------

    def _set_buttons_working(self, on):
        """按当前真实状态刷新按钮可用性。

        修复：原版收尾时把所有按钮一律置 normal，导致未连接就能点「测量」、
        没有计划就能点「应用」。现在每步都根据 has_selection / has_plan /
        连接状态 / 快照存在性 精确控制。
        """
        self.working = on
        connected = bool(self.pipe and self.pipe.client)
        self._ui_inputs = [w for w in self._ui_inputs if w.winfo_exists()]
        for widget in self._ui_inputs:
            widget.configure(state='disabled' if on else 'readonly' if isinstance(widget, ttk.Combobox) else 'normal')
        if not on and self.metric_var.get() == 'integrated':
            self.pad_chk.configure(state='disabled')
        self.btn_advanced.configure(state='disabled' if on else 'normal')
        self.btn_update.configure(state='disabled' if on else 'normal')
        self._update_controls()
        self.btn_measure.configure(style='TButton' if self.has_plan else 'Primary.TButton')
        self.btn_apply.configure(style='Primary.TButton' if self.has_plan else 'TButton')
        self.prob_chk.configure(state='disabled' if on else 'normal')
        self.prob_entry.configure(state='normal' if not on and self.prob_enabled.get() else 'disabled')
        has_receipt = bool(self.last_write_report)
        self.btn_event_export.configure(state='normal' if has_receipt and not on else 'disabled')
        excel = (self.last_write_report or {}).get('xlsx_path')
        self.btn_event_open.configure(state='normal' if excel and os.path.isfile(excel) and not on else 'disabled')
        self.btn_event_copy.configure(state='normal' if self.event_tree.get_children() and not on else 'disabled')
        self.reset_hint.configure(text='正在处理，请稍候。' if on else
            '在 Wwise 中选好对象，再预览需要归零的属性。' if connected else '请先连接 Wwise，再选择需要归零的对象。')
        self.prob_hint.configure(text='正在处理，请稍候。' if on else
            '请先连接 Wwise，并在主界面读取选区。' if not connected else
            '请在主界面读取选区。' if not self.has_selection else
            '勾选启用后，输入 Probability 并查看写入预览。' if not self.prob_enabled.get() else
            '先核对匹配的 Play Action，再确认写入。')
        if on:
            for b in (self.btn_connect, self.btn_read, self.btn_measure,
                      self.btn_apply, self.btn_revert, self.btn_report, self.btn_prob, self.btn_reset):
                b.configure(state='disabled')
            return

        self.btn_reset.configure(state='normal' if connected else 'disabled')
        self.btn_connect.configure(state='normal')
        kind_ready = self.processing_kind_var.get() in processing.KINDS
        self.btn_read.configure(state='normal' if connected and kind_ready else 'disabled')
        self.btn_measure.configure(
            state='normal' if (connected and kind_ready and self.has_selection and
                              (not self.lang_vars or any(var.get() for var in self.lang_vars.values()))) else 'disabled')
        self.btn_prob.configure(state='normal' if connected and self.has_selection and self.prob_enabled.get() else 'disabled')
        plan_ok = connected and kind_ready and self.has_plan
        self.btn_apply.configure(state='normal' if plan_ok else 'disabled')
        self.btn_report.configure(state='normal' if connected and (self.has_preview or self.has_plan) else 'disabled')

        if connected and self.pipe.has_undo():
            info = self.pipe.undo_info() or {}
            self.btn_revert.configure(state='normal', text='撤回上次写入')
            self.undo_summary.configure(text='%s 条 · %s' % (info.get('count', '?'), info.get('time', '?')))
        else:
            self.btn_revert.configure(state='disabled', text='撤回上次写入')
            self.undo_summary.configure(text='暂无可撤回的写入')

    def _collect_targets(self):
        if self.mode_var.get() == 'perlang':
            targets = {}
            for language, var in self._language_target_entries.items():
                if not self.lang_vars[language].get():
                    continue
                try:
                    value = float(var.get().strip())
                    if not math.isfinite(value) or value >= 0:
                        raise ValueError()
                except ValueError:
                    raise WaapiError('语言 %s 的目标须为负数 LUFS，例如 -18' % language)
                targets[language] = value
            if not targets:
                raise WaapiError('请至少勾选一种语言并填写目标响度')
            self._language_targets_by_metric[self.metric_var.get()].update(targets)
            return targets
        targets = {}
        for bus_name, var in self._target_entries.items():
            s = var.get().strip()
            try:
                targets[bus_name] = float(s)
                if not math.isfinite(targets[bus_name]):
                    raise ValueError()
            except ValueError:
                raise WaapiError("Bus '%s' 的目标值不是数字：%s" % (bus_name, s))
        self.bus_targets = targets
        self._bus_targets_by_metric[self.metric_var.get()].update(targets)
        return targets

    def _checked_langs(self):
        picked = [lg for lg, v in self.lang_vars.items() if v.get()]
        if self.mode_var.get() == 'perlang':
            return picked
        if len(picked) == len(self.lang_vars):
            return None      # All selected (or no language inventory): no filter.
        return picked

    # ---------------- 操作 ----------------

    def on_connect(self):
        if self.working:
            return
        host = self.host_var.get().strip() or '127.0.0.1'
        try:
            port = int(self.port_var.get().strip())
            workers = int(self.workers_var.get() or 6)
            if not 1 <= port <= 65535 or not 1 <= workers <= 64:
                raise ValueError()
        except ValueError:
            messagebox.showerror('连接设置', '端口须为 1–65535，测量线程须为 1–64 的整数。')
            return
        self._invalidate_preview('连接已变更，请重新读取选区并测量。')
        self.has_selection = False
        self.lbl_sel.configure(text='尚未读取选区')
        self.lbl_conn.configure(text='正在连接…', foreground=self.colors['muted'])
        previous = self.pipe
        self.pipe = None
        self._set_buttons_working(True)
        self._status('连接中...')

        def worker():
            try:
                if previous and previous.client:
                    try:
                        previous.client.disconnect()
                    except Exception:
                        pass
                self.pipe = Pipeline(host=host, port=port,
                                     workers=workers,
                                     log=self.log, progress=self.set_progress)
                ver = self.pipe.connect()
                self.q.put(('connected', ver))
            except Exception as exc:
                self.q.put(('error', str(exc)))
            finally:
                self.q.put(('idle',))

        threading.Thread(target=worker, daemon=True).start()

    def on_read(self):
        if self.working or not self.pipe:
            return
        processing_kind = self.processing_kind_var.get()
        if processing_kind not in processing.KINDS:
            self._status('请先选择处理类型：音乐或音效 / 人声')
            return
        self._invalidate_preview('正在读取选区，原预览已失效。')
        self.has_selection = False
        self._set_buttons_working(True)
        self._status('读取选区...')
        mode = self.mode_var.get()
        music_level = self.music_level_var.get() if processing_kind == 'music' else 'track'

        def worker():
            try:
                self.pipe.mode = mode
                self.pipe.processing_kind = processing_kind
                self.pipe.music_write_level = music_level
                sounds = self.pipe.read_selection()
                if mode == 'perlang':
                    medias = self.pipe.collect_medias()
                    from collections import Counter
                    bus_cnt = Counter(m['bus_name'] for m in medias)
                    lang_cnt = Counter(m['lang'] for m in medias)
                    self.q.put(('selection', len(sounds),
                                list(bus_cnt.most_common()),
                                list(lang_cnt.most_common()),
                                len(medias), mode))
                    self.log('读取完成：%d 个 Sound / Music Track，%d 个 Bus，%d 个 media'
                             % (len(sounds), len(bus_cnt), len(medias)))
                else:
                    self.pipe.collect_routing()
                    from collections import Counter
                    bus_cnt = Counter(r['bus_name'] for r in self.pipe.rows)
                    lang_cnt = self.pipe.available_languages()
                    self.q.put(('selection', len(self.pipe.rows),
                                list(bus_cnt.most_common()), lang_cnt,
                                sum(cnt for _, cnt in lang_cnt), mode))
                    self.log('读取完成：%d 个 Sound / Music Track，%d 个 Bus'
                             % (len(self.pipe.rows), len(bus_cnt)))
            except Exception as exc:
                self.q.put(('error', str(exc)))
            finally:
                self.q.put(('idle',))

        threading.Thread(target=worker, daemon=True).start()

    def on_measure(self):
        if self.working or not self.pipe or not self.has_selection:
            return
        languages = self._checked_langs()
        if languages == []:
            self._status('请先勾选要校准的语音基准语言，再测量。')
            return
        try:
            targets = self._collect_targets()
        except WaapiError as exc:
            messagebox.showerror('错误', str(exc))
            return
        self._invalidate_preview('正在重新测量，请等待新结果。')
        self._set_buttons_working(True)
        self._status('测量响度中...')
        mode = self.mode_var.get()
        music_level = self.music_level_var.get() if self.processing_kind_var.get() == 'music' else 'track'
        pad = self.pad_var.get()
        guard = self.guard_var.get()
        metric = self.metric_var.get()
        reduce_only = self.reduce_var.get()

        def worker():
            try:
                self.pipe.mode = mode
                self.pipe.music_write_level = music_level
                if mode == 'perlang':
                    self.pipe.collect_medias(languages=languages)
                else:
                    # Only file analysis is cached; every preview uses fresh Wwise routing.
                    self.pipe.collect_routing()
                self.pipe.measure(pad_short=pad, metric=metric, languages=languages)
                self.pipe.make_plan(targets, peak_guard=guard, reduce_only=reduce_only)

                from collections import defaultdict
                by_bus = defaultdict(list)
                if mode == 'perlang':
                    for p in self.pipe.plan:
                        by_bus[p['bus_name']].append(p['new_volume_offset'])
                    for bus, vals in by_bus.items():
                        self.log('%s: %d 条，语言 Make-Up Gain %.1f~%.1f dB'
                                 % (bus, len(vals), min(vals), max(vals)))
                else:
                    for p in self.pipe.plan:
                        by_bus[p['bus_name']].append(p['new_makeup_gain'])
                    for bus, vals in by_bus.items():
                        self.log('%s: %d 条，MakeUpGain %.1f~%.1f dB'
                                 % (bus, len(vals), min(vals), max(vals)))
                if self.pipe.skipped:
                    self.log('  跳过 %d 条' % len(self.pipe.skipped))
                    for n, why in self.pipe.skipped:
                        self.log('    %s: %s' % (n, why))

                for p in self.pipe.plan:
                    if p.get('scope_note'):
                        self.log('%s：%s' % (p['name'], p['scope_note']))
                    if p.get('note'):
                        self.log('%s [%s]：%s' % (p.get('sound_name', p.get('name')), p.get('lang', 'shared'), p['note']))
                    self.log('%s [%s] %s 源=%s 固定链=%s 当前Output=%s 目标=%s 新增益=%s 预计Output=%s' % (p.get('sound_name', p.get('name')), p.get('lang', 'shared'), pipeline.LOUDNESS_METRICS[metric], p['src_lufs'], p.get('fixed_chain', ''), p['current_output_lufs'], p['target'], p.get('new_volume_offset', p.get('new_makeup_gain')), p['output_lufs']))
                    for source in p.get('language_outputs', []):
                        self.log('  [%s] 当前 Output %.3f → 预计 Output %.3f %s' %
                            (source['lang'], source['current_output_lufs'], source['output_lufs'],
                             pipeline.LOUDNESS_METRICS[metric]))
                self.q.put(('plan_ready', len(self.pipe.plan),
                            len(self.pipe.skipped)))
            except Exception as exc:
                self.q.put(('error', str(exc)))
            finally:
                self.q.put(('idle',))

        threading.Thread(target=worker, daemon=True).start()

    def on_apply(self):
        if self.working or not self.pipe or not self.has_plan or not self.pipe.plan:
            return
        n = len(self.pipe.plan)
        prop = '%s 的 Make-Up Gain' % (pipeline.MUSIC_WRITE_LEVELS[self.pipe.music_write_level]
                                      if self.pipe.processing_kind == 'music' else '各语言音频源' if self.pipe.mode == 'perlang' else 'Sound')
        rule = processing.RULES[self.pipe.reduce_only]
        language_summary = ''
        if self.pipe.mode == 'perlang':
            unit = pipeline.LOUDNESS_METRICS[self.pipe.loudness_metric]
            targets = sorted(self.pipe.language_targets.items())
            language_summary = '\n语言目标：\n' + '\n'.join('%s：%g %s' %
                (lg[:28] + '…' if len(lg) > 28 else lg, value, unit) for lg, value in targets[:4])
            if len(targets) > 4:
                language_summary += '\n另有 %d 种语言，完整目标见预览。' % (len(targets) - 4)
        if not messagebox.askyesno(
                '确认写入',
                '将向 Wwise 写入 %d 条 %s。\n处理类型：%s\n增益规则：%s%s\n\n'
                '此操作会修改当前项目（可在 Wwise 中撤销）。\n'
                '确认继续？' % (n, prop, processing.KINDS[self.pipe.processing_kind], rule, language_summary)):
            return
        self._set_buttons_working(True)
        self._status('写入中...')

        def worker():
            previous_report = self.pipe.last_write_report
            try:
                ok, mismatch = self.pipe.apply()
                for m in mismatch[:20]:
                    self.log('  不匹配 %s: actual=%s expected=%s' % m)
                self.q.put(('applied', ok, prop, self.pipe.last_write_report))
            except Exception as exc:
                if self.pipe.last_write_report is not previous_report:
                    self.q.put(('write_report', self.pipe.last_write_report))
                self.q.put(('error', str(exc)))
            finally:
                self.q.put(('idle',))

        threading.Thread(target=worker, daemon=True).start()

    def on_reset(self):
        if self.working or not self.pipe:
            return
        props = []
        if self.reset_makeup.get(): props.append('MakeUpGain')
        if self.reset_volume.get(): props.append('Volume')
        self._set_buttons_working(True)
        def worker():
            try:
                entries, skipped = self.pipe.reset_gain_plan(props)
                self.q.put(('reset_preview', entries, skipped))
            except Exception as exc:
                self.q.put(('error', str(exc)))
            finally:
                self.q.put(('idle',))
        threading.Thread(target=worker,daemon=True).start()

    def _confirm_reset(self, entries, skipped):
        lines = ['%s · %s: %s → 0' % (e['name'], 'Voice Volume' if e['prop']=='Volume' else 'Make-Up Gain', e['old']) for e in entries]
        lines += ['跳过 %s：%s' % pair for pair in skipped]
        self.log('\n'.join(lines))
        self._show_change_preview('增益归零预览', entries, skipped,
                                  lambda: self._apply_reset(entries))

    def _show_change_preview(self, title, entries, skipped, on_accept, confirm_label='确认归零'):
        self._set_buttons_working(True)
        def closed():
            self._pending_confirmation = None
            self._set_buttons_working(False)
        try:
            self._pending_confirmation = ChangePreviewDialog(self.root, title, entries, skipped,
                on_accept, closed, confirm_label=confirm_label)
        except Exception:
            closed()
            raise

    def _apply_reset(self, entries):
        self._set_buttons_working(True)
        def worker():
            previous_report = self.pipe.last_write_report
            try:
                ok, _ = self.pipe._write_verified(entries)
                self.q.put(('applied', ok, '对象增益（归零）', self.pipe.last_write_report))
            except Exception as exc:
                if self.pipe.last_write_report is not previous_report:
                    self.q.put(('write_report', self.pipe.last_write_report))
                self.q.put(('error', str(exc)))
            finally:
                self.q.put(('idle',))
        threading.Thread(target=worker,daemon=True).start()

    def on_probability(self):
        if self.working or not self.pipe or not self.prob_enabled.get():
            return
        try:
            value = float(self.prob_var.get())
        except ValueError:
            messagebox.showerror('错误', 'Probability 必须是数字')
            return
        self._set_buttons_working(True)
        def worker():
            try:
                entries = self.pipe.probability_plan(value)
                self.q.put(('prob_preview', entries))
            except Exception as exc:
                self.q.put(('error', str(exc)))
            finally:
                self.q.put(('idle',))
        threading.Thread(target=worker, daemon=True).start()

    def _confirm_probability(self, entries):
        if not self.prob_enabled.get():
            return
        preview = '\n'.join('%s: %s → %s' % (e['name'], e['old'], e['new']) for e in entries)
        self.log(preview)
        self._show_change_preview('Probability 预览', [dict(e, prop='Probability') for e in entries], [],
            lambda: self._apply_probability(entries), confirm_label='确认写入')

    def _apply_probability(self, entries):
        self._set_buttons_working(True)
        def worker():
            previous_report = self.pipe.last_write_report
            try:
                ok, _ = self.pipe._write_verified(entries, 'Probability')
                self.q.put(('applied', ok, 'Play Action 的 Probability', self.pipe.last_write_report))
            except Exception as exc:
                if self.pipe.last_write_report is not previous_report:
                    self.q.put(('write_report', self.pipe.last_write_report))
                self.q.put(('error', str(exc)))
            finally:
                self.q.put(('idle',))
        threading.Thread(target=worker, daemon=True).start()

    def on_revert(self):
        if self.working or not self.pipe:
            return
        if not self.pipe.has_undo():
            messagebox.showinfo('无可撤回', '没有可撤回的快照（尚未在本机执行过写入）')
            return
        info = self.pipe.undo_info() or {}
        prop = info.get('prop', 'MakeUpGain')
        for field, label in [('VolumeOffset', '语言 Make-Up Gain'), ('MakeUpGain', 'Make-Up Gain')]:
            prop = prop.replace(field, label)
        if not messagebox.askyesno(
                '确认撤回',
                '将把 %s 条记录的 %s\n恢复到 %s 写入前的值。\n\n'
                '（撤回后快照会被清除，不可二次撤回）\n确认继续？'
                % (info.get('count', '?'), prop, info.get('time', '?'))):
            return
        self._set_buttons_working(True)
        self._status('撤回中...')

        def worker():
            try:
                ok = self.pipe.revert()
                self.q.put(('reverted', ok))
            except Exception as exc:
                self.q.put(('error', str(exc)))
            finally:
                self.q.put(('idle',))

        threading.Thread(target=worker, daemon=True).start()

    def on_report(self):
        if not self.pipe or not (self.has_plan or self.has_preview):
            return
        path = filedialog.asksaveasfilename(
            defaultextension='.json', initialfile='loudness_report.json',
            filetypes=[('JSON', '*.json'), ('All', '*.*')])
        if not path:
            return
        try:
            self.pipe.save_report(path)
            self._status('报告已保存：' + path)
            messagebox.showinfo('已导出', '报告已保存到：\n' + path)
        except Exception as exc:
            messagebox.showerror('错误', str(exc))

    def _render_write_report(self, report, select=True):
        self.last_write_report = report
        self._event_rows = []
        if report:
            events = report.get('events', [])
            for index, event in enumerate(events):
                names = list(dict.fromkeys(e['name'] for e in event['changes']))
                values = (event['name'], event['path'], event['object_count'], '；'.join(names))
                self._event_rows.append((str(index), values, ' '.join(map(str, values)).casefold()))
            summary = '%s · %s · %d 个已确认改动对象 · %d 个 Event。请在 Wwise 中 Ctrl+S 保存。' % (
                report.get('time', ''), event_report.STATUS_LABELS.get(report.get('status'), '写入记录'),
                len({entry['id'] for entry in report.get('changed_entries', [])}), len(events))
            if not report.get('lookup_complete'):
                summary += '\nEvent 查询不完整，请查看 Excel 和操作日志。'
            elif not events:
                summary += '\n本次未找到关联 Play Event，实际改动对象仍列在 Excel「修改明细」。'
            if report.get('warnings'):
                summary += '\n' + '；'.join(report['warnings'])[:240]
            self.event_summary.configure(text=summary)
            self.event_file_var.set(report.get('xlsx_path') or 'Excel 自动保存失败，请点击「另存 Excel」。')
            self.event_detail_var.set('此名单记录本次写入时的改动。选择一行查看完整 Event 名称与路径。')
            if select:
                self._show_write_events()
        if self.event_filter_var.get():
            self.event_filter_var.set('')
        else:
            self._filter_events()
        self._set_buttons_working(self.working)

    def _filter_events(self):
        query = self.event_filter_var.get().strip().casefold()
        rows = getattr(self, '_event_rows', [])
        self.event_tree.delete(*self.event_tree.get_children())
        shown = 0
        for iid, values, search_text in rows:
            if query and query not in search_text:
                continue
            self.event_tree.insert('', 'end', iid=iid, values=values,
                                   tags=('even',) if shown % 2 == 0 else ())
            shown += 1
        self.event_filter_count.configure(text='%d / %d 个 Event' % (shown, len(rows)) if query else '%d 个 Event' % len(rows))
        if shown:
            self.event_empty.place_forget()
        else:
            self.event_empty.configure(text='没有匹配的 Event，请修改查找内容。' if query else
                '本次没有关联 Play Event，实际改动见 Excel「修改明细」。' if self.last_write_report else
                '写入并回读后，受影响的 Event 会显示在这里。')
            self.event_empty.place(relx=.5, rely=.5, anchor='center')
        self.btn_event_copy.configure(state='normal' if shown and not self.working else 'disabled')
        self.event_detail_var.set('按 Event 名称、路径或改动对象查找。选择一行可复制完整内容。')

    def _event_selection(self, _event=None):
        selected = self.event_tree.selection()
        if selected:
            values = self.event_tree.item(selected[0], 'values')
            self.event_detail_var.set('%s · %s · %s' % (values[0], values[1], values[3]))

    def on_event_copy(self):
        events = (self.last_write_report or {}).get('events', [])
        names = [events[int(iid)]['name'] for iid in self.event_tree.get_children()]
        if names:
            self.root.clipboard_clear()
            self.root.clipboard_append('\n'.join(names))
            self._status('已复制 %d 个 Event 名称' % len(names))

    def on_event_open(self):
        path = (self.last_write_report or {}).get('xlsx_path')
        if path and os.path.isfile(path):
            try:
                os.startfile(path)
            except OSError as exc:
                messagebox.showerror('无法打开 Excel', str(exc))

    def on_event_export(self):
        if self.working or not self.last_write_report:
            return
        path = filedialog.asksaveasfilename(defaultextension='.xlsx',
            initialfile='Wwise受影响事件.xlsx', filetypes=[('Excel 工作簿', '*.xlsx')])
        if not path:
            return
        report = self.last_write_report
        self._set_buttons_working(True)
        def worker():
            try:
                event_report.export_xlsx(report, path)
                self.q.put(('event_exported', path))
            except Exception as exc:
                self.q.put(('error', 'Excel 导出失败：' + str(exc)))
            finally:
                self.q.put(('idle',))
        threading.Thread(target=worker, daemon=True).start()


def main():
    health_path = sys.argv[2] if len(sys.argv) == 3 and sys.argv[1] == '--update-health-check' else None
    if not health_path and '--skip-name-migration' not in sys.argv and updater.start_name_migration():
        return
    root = tk.Tk()
    if health_path:
        root.withdraw()
    try:
        style = ttk.Style()
        if 'vista' in style.theme_names():
            style.theme_use('vista')
    except Exception:
        pass
    App(root, check_updates=not health_path)
    if health_path:
        root.update_idletasks()
        ffmpeg = find_ffmpeg()
        if not ffmpeg or not os.path.isfile(ffmpeg):
            raise RuntimeError('新版缺少测量引擎。')
        updater.write_json(health_path, {'version': updater.build_info()['version'], 'ok': True})
        root.destroy()
        return
    root.mainloop()


if __name__ == '__main__':
    try:
        main()
    except Exception:
        _fatal_error(traceback.format_exc())
