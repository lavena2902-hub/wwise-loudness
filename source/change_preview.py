"""Bounded, scrollable write previews. Never block Tk with a nested messagebox."""
import sys
import tkinter as tk
from tkinter import ttk


def fit_window(size, minimum, bounds, anchor):
    """Keep the client and its title bar inside the available desktop work area."""
    left, top, right, bottom = bounds
    available_width = max(1, right - left - 32)
    available_height = max(1, bottom - top - 64)
    width = min(size[0], available_width)
    height = min(size[1], available_height)
    min_size = (min(minimum[0], width), min(minimum[1], height))
    x = max(left + 16, min(anchor[0], right - width - 16))
    y = max(top + 16, min(anchor[1], bottom - height - 48))
    return (width, height, x, y), min_size


def work_area(parent):
    """Read the monitor containing this app when the user opens its dialog."""
    if sys.platform == 'win32':
        try:
            import ctypes
            from ctypes import wintypes
            class MonitorInfo(ctypes.Structure):
                _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT),
                            ('rcWork', wintypes.RECT), ('dwFlags', wintypes.DWORD)]
            user32 = ctypes.windll.user32
            user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
            user32.MonitorFromWindow.restype = wintypes.HANDLE
            user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MonitorInfo)]
            info = MonitorInfo(cbSize=ctypes.sizeof(MonitorInfo))
            monitor = user32.MonitorFromWindow(parent.winfo_id(), 2)
            if user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                rect = info.rcWork
                return rect.left, rect.top, rect.right, rect.bottom
        except (AttributeError, OSError):
            pass
    return 0, 0, parent.winfo_screenwidth(), parent.winfo_screenheight()


def preview_rows(entries, skipped):
    for entry in entries:
        name = entry.get('name', '')
        path = entry.get('path', name)
        prop = {'MakeUpGain': 'Make-Up Gain', 'Volume': 'Voice Volume',
                'Probability': 'Probability'}.get(entry.get('prop'), entry.get('prop', ''))
        yield (name.rsplit('\\', 1)[-1], prop, '%g' % entry['old'],
               '%g' % entry['new'], '待写入', path)
    for name, reason in skipped:
        yield (str(name).rsplit('\\', 1)[-1], '', '', '', str(reason), str(name))


class ChangePreviewDialog:
    def __init__(self, parent, title, entries, skipped, on_accept, on_close,
                 confirm_label='确认归零'):
        self.on_accept, self.on_close = on_accept, on_close
        self.closed = False
        window = self.window = tk.Toplevel(parent)
        window.withdraw()
        window.title(title)
        window.transient(parent)
        window.resizable(True, True)
        geometry, minimum = fit_window((780, 460), (420, 280), work_area(parent),
                                       (parent.winfo_rootx() + 40, parent.winfo_rooty() + 60))
        window.geometry('%dx%d+%d+%d' % geometry)
        window.minsize(*minimum)
        window.protocol('WM_DELETE_WINDOW', self.close)
        window.bind('<Escape>', lambda event: self.close())

        panel = ttk.Frame(window, padding=16)
        panel.pack(fill='both', expand=True)
        # Reserve actions first: more rows never increase the window or hide them.
        footer = self.footer = ttk.Frame(panel)
        footer.pack(side='bottom', fill='x', pady=(12, 0))
        self.confirm_button = None
        if entries:
            self.confirm_button = ttk.Button(footer, text=confirm_label,
                                            style='Primary.TButton', command=self.accept)
            self.confirm_button.pack(side='right')
        self.cancel_button = ttk.Button(footer, text='取消' if entries else '关闭', command=self.close)
        self.cancel_button.pack(side='right', padx=(0, 8) if entries else 0)
        self.cancel_button.bind('<Return>', lambda event: self.close())
        if self.confirm_button is not None:
            self.confirm_button.bind('<Return>', lambda event: self.accept())
        summary = ('%d 个对象 · %d 项属性待写入 · %d 项跳过' %
                   (len({e['id'] for e in entries}), len(entries), len(skipped))
                   if entries else '选区没有需要写入的属性 · %d 项跳过' % len(skipped))
        summary_label = ttk.Label(panel, text=summary, style='Section.TLabel', wraplength=360)
        summary_label.pack(anchor='w', fill='x', pady=(0, 6))
        hint = ttk.Label(panel, text='核对列表后确认；完整名称和路径可在下方查看。',
                         style='Hint.TLabel', wraplength=360)
        hint.pack(anchor='w', fill='x', pady=(0, 12))
        for label in (summary_label, hint):
            label.bind('<Configure>', lambda event, widget=label:
                       widget.configure(wraplength=max(120, event.width)))
        self.detail = tk.StringVar(value='选择一行查看完整路径与状态。')
        ttk.Entry(panel, textvariable=self.detail, state='readonly').pack(side='bottom', fill='x', pady=(8, 0))
        table = ttk.Frame(panel)
        table.pack(fill='both', expand=True)
        table.rowconfigure(0, weight=1)
        table.columnconfigure(0, weight=1)
        self.tree = ttk.Treeview(table, columns=('name', 'prop', 'old', 'new', 'status', 'path'),
                                 show='headings', height=8, selectmode='browse')
        for column, label, width in [('name', '对象', 180), ('prop', '属性', 120),
                                     ('old', '原值', 72), ('new', '新值', 72),
                                     ('status', '状态 / 跳过原因', 190), ('path', '完整路径', 360)]:
            self.tree.heading(column, text=label)
            self.tree.column(column, width=width, minwidth=60, stretch=column in ('name', 'status', 'path'))
        self.tree.grid(row=0, column=0, sticky='nsew')
        vs = ttk.Scrollbar(table, orient='vertical', command=self.tree.yview)
        hs = ttk.Scrollbar(table, orient='horizontal', command=self.tree.xview)
        self.tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        vs.grid(row=0, column=1, sticky='ns')
        hs.grid(row=1, column=0, sticky='ew')
        for row in preview_rows(entries, skipped):
            self.tree.insert('', 'end', values=row)
        self.tree.bind('<<TreeviewSelect>>', self._select)
        window.deiconify()
        window.lift()
        self.cancel_button.focus_set()

    def _select(self, event=None):
        selected = self.tree.selection()
        if selected:
            row = self.tree.item(selected[0], 'values')
            self.detail.set('%s · %s' % (row[5], row[4]))

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.window.destroy()
        self.on_close()

    def accept(self):
        if self.closed:
            return
        self.close()
        self.on_accept()
