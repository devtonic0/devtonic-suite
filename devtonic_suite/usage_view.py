"""Opt-in, window-local accounting. No project, prompt or session interface."""
from datetime import date, datetime
import tkinter as tk
from tkinter import ttk

from .prices import FIELDS, find_prices, parse_rate
from .usage import PERIODS, UsageError, read_usage, usage_path
from .widgets import BG, BLUE, FIELD, GREEN, MUTED, PANEL, TEXT, WindowJob, button, checkbutton


_LABELS = ('Fresh input', 'Output', 'Cache read', 'Cache write')


def _count(value, known):
    if not known and not value:
        return '—'
    return f'{value:,}' + ('' if known else '+')


def _breakdown(stats):
    return '  ·  '.join(f'{name} {_count(value, known)}'
                       for name, value, known in zip(_LABELS, stats.buckets, stats.bucket_known))


def _name(key):
    if isinstance(key, str):
        return key
    provider, model = key
    return (provider or 'Unknown provider') + '  /  ' + (model or 'Unknown model')


def _entry(parent, width):
    return tk.Entry(parent, bg=FIELD, fg=TEXT, insertbackground=TEXT, relief='flat',
                    width=width, exportselection=False)


class UsageWindow:
    def __init__(self, parent):
        self.path = usage_path()
        self.data = None
        self.listed, self.manual = {}, {}
        self.thresholds = (None, None)
        self.route = None
        self.rows = {}
        window = self.window = tk.Toplevel(parent, bg=BG, padx=16, pady=12)
        window.title('Usage — Devtonic Suite')
        window.geometry('940x720')
        window.minsize(800, 640)
        self.job = WindowJob(window)
        self.status = tk.StringVar(window)
        self.as_of = tk.StringVar(window)
        self.summary = tk.StringVar(window)
        self.alert = tk.StringVar(window)
        self.detail = tk.StringVar(window)
        self.selected = tk.StringVar(window)
        self.by_day = tk.BooleanVar(window)
        header = tk.Frame(window, bg=BG)
        header.pack(fill='x')
        tk.Label(header, text='PROFILE USAGE', bg=BG, fg=GREEN).pack(side='left')
        self.period = ttk.Combobox(header, state='readonly', width=14,
                                   values=['Today' if n == 1 else f'Last {n} days' for n in PERIODS])
        self.period.current(1)
        self.period.pack(side='left', padx=12)
        self.period.bind('<<ComboboxSelected>>', self._render)
        self.day_button = checkbutton(header, 'By day', self.by_day, self._render)
        self.day_button.pack(side='left')
        self.load_button = button(header, 'Load usage', self.load, GREEN)
        self.load_button.pack(side='right')
        self.find_button = button(header, 'Find prices', self.find)
        self.find_button.pack(side='right', padx=8)
        location = tk.Entry(window, bg=BG, readonlybackground=BG, fg=MUTED, relief='flat', exportselection=False)
        location.insert(0, str(self.path) if self.path else 'Invalid runtime profile path')
        location.configure(state='readonly')
        location.pack(fill='x', pady=(6, 0))
        location.xview_moveto(1)
        tk.Label(window, fg=MUTED, bg=BG, text='Read only · All projects · Local session start date · '
                 'Includes auxiliary calls · No messages or logs').pack(anchor='w')
        tk.Label(window, fg=BLUE, bg=BG, textvariable=self.as_of).pack(anchor='w', pady=(6, 0))
        tk.Label(window, fg=TEXT, bg=BG, justify='left', anchor='w', textvariable=self.summary,
                 wraplength=750).pack(fill='x', pady=(4, 8))

        table = tk.Frame(window, bg=PANEL)
        table.pack(expand=True, fill='both')
        style = ttk.Style(window)
        style.configure('Usage.Treeview', background=PANEL, fieldbackground=PANEL, foreground=TEXT,
                        rowheight=26)
        style.map('Usage.Treeview', background=[('selected', BLUE)], foreground=[('selected', BG)])
        self.table = ttk.Treeview(table, show='headings', selectmode='browse', style='Usage.Treeview',
                                  columns=('name', 'tokens', 'calls', 'cost', 'equivalent'), height=4)
        for key, text, width in (('name', 'Provider / model', 225), ('tokens', 'Tokens', 105),
                                 ('calls', 'Calls', 65), ('cost', 'Cost · USD', 150),
                                 ('equivalent', 'API equivalent', 160)):
            anchor = 'w' if key == 'name' else 'e'
            self.table.heading(key, text=text, anchor=anchor)
            self.table.column(key, anchor=anchor, width=width, stretch=key == 'name')
        scroll = tk.Scrollbar(table, command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        scroll.pack(side='right', fill='y')
        self.table.pack(expand=True, fill='both')
        self.table.bind('<<TreeviewSelect>>', self._select)
        tk.Entry(window, textvariable=self.selected, state='readonly', readonlybackground=BG,
                 exportselection=False, fg=BLUE, relief='flat').pack(fill='x', pady=(5, 0))
        tk.Label(window, fg=TEXT, bg=BG, textvariable=self.detail, anchor='w', wraplength=750,
                 justify='left').pack(fill='x')
        self._rate_controls()
        self._alert_controls()
        tk.Label(window, text='Find prices downloads the public models.dev catalog. Matching stays local. '
                 '≈ includes estimates.\nUnknown costs are excluded. Subscription equivalents never count toward alerts or spend.',
                 justify='left', bg=BG, fg=MUTED).pack(anchor='w', pady=(4, 0))
        tk.Label(window, textvariable=self.status, bg=BG, fg=BLUE, wraplength=750,
                 justify='left').pack(anchor='w', pady=(4, 0))
        self.status.set('Check the profile above, then choose Load usage.' if self.path else
                        'Usage unavailable. Launch with a local, absolute HERMES_HOME.')
        self._render()
        self.load_button.focus_set()

    def _rate_controls(self):
        box = tk.Frame(self.window, bg=PANEL, padx=10, pady=7)
        box.pack(fill='x', pady=8)
        tk.Label(box, bg=PANEL, fg=MUTED, text='USD per million tokens · Blank uses listed rate · '
                 'Recorded costs win · This window only').grid(row=0, column=0, columnspan=5, sticky='w')
        self.rates, self.prices = {}, {}
        for col, (key, label) in enumerate(zip(FIELDS, _LABELS)):
            box.columnconfigure(col, weight=1)
            tk.Label(box, bg=PANEL, fg=TEXT, text=label).grid(row=1, column=col, sticky='w')
            entry = self.rates[key] = _entry(box, 9)
            entry.grid(row=2, column=col, sticky='ew', ipady=3, padx=(0, 8))
            entry.bind('<Return>', self.apply)
            self.prices[key] = tk.Label(box, bg=PANEL, fg=MUTED)
            self.prices[key].grid(row=3, column=col, sticky='w')
        self.apply_button = button(box, 'Apply rates', self.apply)
        self.apply_button.grid(row=2, column=4)

    def _alert_controls(self):
        row = tk.Frame(self.window, bg=BG)
        row.pack(fill='x')
        tk.Label(row, bg=BG, fg=MUTED, text='Daily warning $').pack(side='left')
        self.warn = _entry(row, 7)
        self.warn.pack(side='left', ipady=4, padx=(2, 8))
        tk.Label(row, bg=BG, fg=MUTED, text='Limit $').pack(side='left')
        self.limit = _entry(row, 7)
        self.limit.pack(side='left', ipady=4, padx=(2, 8))
        self.alert_button = button(row, 'Set alerts', self.set_alerts)
        self.alert_button.pack(side='left')
        tk.Label(row, bg=BG, fg=MUTED, text='Visual only · 0 or blank disables').pack(side='left', padx=8)
        tk.Label(self.window, bg=BG, fg=GREEN, textvariable=self.alert).pack(anchor='w')

    def load(self):
        if not self.path or self.job.busy == 'usage':
            return
        self.data = None
        self.status.set('Reading usage…')
        self.job.start('usage', read_usage, (self.path,), self._loaded, 'Usage unavailable.', UsageError)
        self._render()

    def _loaded(self, data, error):
        self.data = data
        self.status.set(error or 'Use Refresh after a call. A + marks an incomplete count.')
        self.load_button.configure(text='Refresh')
        self._render()

    def find(self):
        if not self.data or not self.data.groups or self.job.busy:
            return
        routes = {route for _, route, *_ in self.data.groups}
        self.status.set('Finding prices on models.dev…')
        self.job.start('prices', find_prices, (routes,), self._found,
                       'Could not load models.dev. Previous rates kept. Retry or set rates manually.')
        self.find_button.configure(state='disabled')

    def _found(self, rates, error):
        if rates:
            self.listed = rates
            self.status.set(f'models.dev · {datetime.now():%H:%M} · {len(rates)} matches · '
                            'Base prices, not historical or tiered rates.')
        else:
            self.status.set(error or 'No matches. Previous rates kept. Set rates by model below.')
        self._render()

    def apply(self, _event=None):
        if self.route and all(self.route):
            try:
                values = {key: value for key, entry in self.rates.items()
                          if (value := parse_rate(entry.get())) is not None}
            except ValueError as exc:
                self.status.set(str(exc))
            else:
                self.manual[self.route] = values
                self.status.set('Rates applied locally to unpriced usage for the selected model.')
                self._render()
        return 'break'

    def set_alerts(self):
        try:
            self.thresholds = parse_rate(self.warn.get()), parse_rate(self.limit.get())
        except ValueError as exc:
            self.status.set(str(exc))
        else:
            self.status.set('Alerts updated for this window. No calls will be stopped.')
            self._render()

    def _render(self, _event=None):
        self.load_button.configure(state='normal' if self.path and self.job.busy != 'usage' else 'disabled')
        can_find = self.data and self.data.groups and not self.job.busy
        self.find_button.configure(state='normal' if can_find else 'disabled')
        self.table.delete(*self.table.get_children())
        self.table.heading('name', text='Session start' if self.by_day.get() else 'Provider / model')
        self.rows = {}
        self.summary.set('')
        self.alert.set('')
        self.as_of.set('')
        if self.data:
            period = PERIODS[self.period.current()]
            report = self.data.report(period, self.manual, self.listed)
            self.as_of.set(f'{next(reversed(report.days))}  –  {self.data.now:%Y-%m-%d %H:%M} local')
            total = report.total
            if report.models:
                self.summary.set(f'{_count(total.tokens, total.tokens_known)} tokens  ·  '
                                 f'{_count(total.calls, total.calls_known)} calls  ·  Cost {total.cost}  ·  '
                                 f'Included API equivalent {total.api_equivalent}\n{_breakdown(total)}')
            else:
                self.summary.set('No recorded usage for this period.')
            alert = report.today.alert(*self.thresholds)
            if alert and self.data.now.date() == date.today():
                self.alert.set(f'{alert} reached · {report.today.cost} today · Visual alert only')
            rows = report.days if self.by_day.get() else report.models
            target = None
            for key, stats in rows.items():
                row = self.table.insert('', 'end', values=(_name(key), _count(stats.tokens, stats.tokens_known),
                                        _count(stats.calls, stats.calls_known), stats.cost, stats.api_equivalent))
                self.rows[row] = key, stats
                if target is None or key == self.route:
                    target = row
            if target:
                self.table.selection_set(target)
                self.table.focus(target)
                self.table.see(target)
        self._select()

    def _select(self, _event=None):
        row = next(iter(self.table.selection()), None)
        key, stats = self.rows.get(row, (None, None))
        self.selected.set(_name(key) if key else '')
        self.detail.set(_breakdown(stats) + '  ·  Aux calls ' + _count(stats.aux_calls, stats.calls_known)
                        if stats else '')
        route = key if isinstance(key, tuple) else None
        state = 'normal' if route and all(route) else 'disabled'
        self.apply_button.configure(state=state)
        for field, entry in self.rates.items():
            listed = self.listed.get(route, {}).get(field)
            self.prices[field].configure(text='Listed: —' if listed is None else f'Listed: ${listed}')
            if self.route != route:
                entry.configure(state='normal')
                entry.delete(0, 'end')
                value = self.manual.get(route, {}).get(field)
                if value is not None:
                    entry.insert(0, format(value, 'f'))
            entry.configure(state=state)
        self.route = route
