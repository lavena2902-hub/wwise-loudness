"""Compact desktop menus with hover disclosure and keyboard access.

Popups never take a global grab or poll the desktop pointer. Hover preserves the
current input focus; keyboard navigation deliberately focuses the menu items.
"""
import tkinter as tk
from tkinter import ttk


class HoverMenuBar:
    OPEN_DELAY = 100
    CLOSE_DELAY = 180

    def __init__(self, parent, root, colors):
        self.root = root
        self.colors = colors
        self.frame = ttk.Frame(parent)
        self.groups = []
        self.active = None
        self._open_timer = None
        self._close_timer = None
        self._previous_focus = None
        self._keyboard = False
        root.bind('<ButtonPress-1>', self._outside_click, add='+')
        root.bind('<FocusOut>', self._focus_out, add='+')
        root.bind('<Configure>', self._root_configured, add='+')
        root.bind('<Escape>', lambda event: self.close(), add='+')
        root.bind('<F10>', self._focus_bar, add='+')

    def add_menu(self, label, mnemonic):
        index = len(self.groups)
        heading = ttk.Button(self.frame, text=label, style='MenuHeading.TButton',
                             command=lambda: self.open(index, keyboard=True))
        heading.pack(side='left', padx=(0, 2))
        popup = tk.Toplevel(self.root)
        popup.withdraw()
        popup.overrideredirect(True)
        popup.transient(self.root)
        popup.configure(background=self.colors['line'])
        panel = ttk.Frame(popup, style='Panel.TFrame', padding=(4, 4))
        panel.pack(fill='both', expand=True, padx=1, pady=1)
        self.groups.append(dict(heading=heading, popup=popup, panel=panel, items=[]))
        self._bind_hover(heading, index)
        self._bind_hover(popup, index)
        self._bind_hover(panel, index)
        for sequence in ('<Down>', '<Return>', '<space>'):
            heading.bind(sequence, lambda event, i=index: self._key_open(i))
        heading.bind('<Left>', lambda event, i=index: self._switch(i, -1))
        heading.bind('<Right>', lambda event, i=index: self._switch(i, 1))
        popup.bind('<Escape>', self._escape)
        popup.bind('<Tab>', lambda event: self._tab(1))
        popup.bind('<Shift-Tab>', lambda event: self._tab(-1))
        popup.bind('<FocusOut>', self._focus_out, add='+')
        self.root.bind('<Alt-' + mnemonic + '>', lambda event, i=index: self._key_open(i), add='+')
        return index

    def add_command(self, index, label, command, state='normal'):
        group = self.groups[index]
        item = ttk.Button(group['panel'], text=label, style='MenuItem.TButton',
                          state=state, width=22)
        item.configure(command=lambda: self.invoke(item, command))
        item.pack(fill='x')
        group['items'].append(item)
        self._bind_hover(item, index)
        item.bind('<Up>', lambda event: self._move(index, item, -1))
        item.bind('<Down>', lambda event: self._move(index, item, 1))
        item.bind('<Left>', lambda event: self._switch(index, -1))
        item.bind('<Right>', lambda event: self._switch(index, 1))
        item.bind('<Home>', lambda event: self._first(index))
        item.bind('<End>', lambda event: self._first(index, last=True))
        item.bind('<Return>', lambda event: self._key_invoke(item, command))
        return item

    def add_note(self, index, text=''):
        group = self.groups[index]
        separator = ttk.Separator(group['panel'])
        separator.pack(fill='x', padx=8, pady=4)
        self._bind_hover(separator, index)
        note = ttk.Label(group['panel'], text=text, style='PanelHint.TLabel',
                         padding=(12, 6), wraplength=280)
        note.pack(fill='x')
        self._bind_hover(note, index)
        return note

    def set_label(self, index, label):
        self.groups[index]['heading'].configure(text=label)

    def _bind_hover(self, widget, index):
        widget.bind('<Enter>', lambda event: self._enter(index), add='+')
        widget.bind('<Leave>', lambda event: self._leave(), add='+')

    def _cancel(self, name):
        timer = getattr(self, name)
        if timer is not None:
            self.root.after_cancel(timer)
            setattr(self, name, None)

    def _enter(self, index):
        self._cancel('_close_timer')
        self._cancel('_open_timer')
        if self.active == index:
            return
        if self.active is not None:
            self.open(index, keyboard=self._keyboard)
        else:
            self._open_timer = self.root.after(self.OPEN_DELAY, lambda: self.open(index))

    def _leave(self):
        self._cancel('_open_timer')
        self._cancel('_close_timer')
        self._close_timer = self.root.after(self.CLOSE_DELAY, self.close)

    def open(self, index, keyboard=False):
        self._cancel('_open_timer')
        self._cancel('_close_timer')
        if self.active is None:
            self._previous_focus = self.root.focus_get()
        elif self.active != index:
            self.groups[self.active]['popup'].withdraw()
            self.groups[self.active]['heading'].state(['!pressed'])
        self.active = index
        self._keyboard = keyboard
        group = self.groups[index]
        heading, popup = group['heading'], group['popup']
        popup.update_idletasks()
        width, height = popup.winfo_reqwidth(), popup.winfo_reqheight()
        left, top = self.root.winfo_rootx(), self.root.winfo_rooty()
        x = min(heading.winfo_rootx(), left + max(0, self.root.winfo_width() - width))
        y = min(heading.winfo_rooty() + heading.winfo_height(),
                top + max(0, self.root.winfo_height() - height))
        popup.geometry('%dx%d%+d%+d' % (width, height, max(left, x), max(top, y)))
        popup.deiconify()
        popup.lift()
        heading.state(['pressed'])
        if keyboard:
            self._first(index)
        elif self._previous_focus is not None:
            self._previous_focus.focus_set()

    def close(self, restore_focus=True):
        self._cancel('_open_timer')
        self._cancel('_close_timer')
        if self.active is not None:
            group = self.groups[self.active]
            group['popup'].withdraw()
            group['heading'].state(['!pressed'])
        self.active = None
        previous, keyboard = self._previous_focus, self._keyboard
        self._previous_focus = None
        self._keyboard = False
        if restore_focus and keyboard and previous is not None:
            try:
                if previous.winfo_exists():
                    previous.focus_set()
            except tk.TclError:
                pass

    def invoke(self, item, command):
        if item.instate(['disabled']):
            return
        self.close()
        command()

    def _key_invoke(self, item, command):
        self.invoke(item, command)
        return 'break'

    def _key_open(self, index):
        self.open(index, keyboard=True)
        return 'break'

    def _enabled(self, index):
        return [item for item in self.groups[index]['items'] if not item.instate(['disabled'])]

    def _first(self, index, last=False):
        items = self._enabled(index)
        (items[-1 if last else 0] if items else self.groups[index]['heading']).focus_set()
        return 'break'

    def _move(self, index, item, direction):
        items = self._enabled(index)
        if items:
            position = items.index(item) if item in items else -1
            items[(position + direction) % len(items)].focus_set()
        return 'break'

    def _switch(self, index, direction):
        self.open((index + direction) % len(self.groups), keyboard=True)
        return 'break'

    def _escape(self, event=None):
        self.close()
        return 'break'

    def _tab(self, direction):
        previous = self._previous_focus
        self.close()
        if previous is not None:
            next_widget = previous.tk_focusNext() if direction > 0 else previous.tk_focusPrev()
            if next_widget is not None:
                next_widget.focus_set()
        return 'break'

    def _focus_bar(self, event=None):
        if self.groups:
            self._key_open(0)
        return 'break'

    def _outside_click(self, event):
        if event.widget not in [group['heading'] for group in self.groups]:
            self.close(restore_focus=False)

    def _focus_out(self, event):
        self.root.after_idle(self._check_focus)

    def _check_focus(self):
        if self.active is None:
            return
        focus = self.root.focus_get()
        if focus is None or focus.winfo_toplevel() not in (self.root, self.groups[self.active]['popup']):
            self.close(restore_focus=False)

    def _root_configured(self, event):
        if event.widget == self.root and self.active is not None:
            self.close()
