# -*- coding: utf-8 -*-
"""RW ANALYSIS - the Qt page (new design).

Same as the Tk page (page_analysis.py), with CROSS CHART taken off at the
user's request:
  * modules PER RAW DATA / PER SERIAL / ALL PARTS REPORT, opened side by
    side; each can be opened in its own window
  * PER RAW DATA: one box per serial with a TOTAL line; right-click a
    column heading to group by it or filter on it
  * metrics: PART COUNT, TOTAL RW HOUR, FTY; rows removed at import
  * the filters are remembered between sessions
"""

import re
import traceback

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QComboBox, QMessageBox, QFileDialog, QMenu,
                               QDialog, QLabel)

from wip_core import (ALL, APP_TITLE, UNKNOWN, enrich, export_to_excel,
                      fmt_hour, iso_year_week, lookups, norm_text, parse_date,
                      run_analysis_cached, save_prefs, NO_SERIAL, serial_history, totals_by_part,
                      week_offset, allowed_part_keys, time_mode_to_date_range)
from qt_widgets import (ctx, ModuleCard, DataTable, FilterBar, Toggle, Seg, label, button, hbox,
                        MultiSelect, ZoomControl, MetricBox, autofit_columns, ModuleGrid,
                        page_layout, page_head, export_button, FlowLayout, note_ink,
                        table_spec, export_tables, export_view_dialog, plain_text,
                        Inspector, AreaChart, weekly_series, with_inspector, fmt_num,
                        rework_history, history_mark, ViewMemory)
from PySide6.QtWidgets import QFrame, QHBoxLayout

BASE_COLUMNS = [
    ("SERIAL NO", 110), ("REJECT OP", 85), ("REJECT OP DESCRIPTION", 205),
    ("CAUSE OP", 85), ("CAUSE OP DESCRIPTION", 195), ("RW HOUR", 80),
    ("WORK CENTRE", 100), ("WC DESCRIPTION", 180),
    ("RW EMPLOYEE NO", 110), ("RW EMPLOYEE NAME", 175),
    ("RW DATE", 100), ("FW WEEK", 80),
    ("CAUSE OP WORK CTR", 120), ("CAUSE OP MACHINE", 190),
    ("CAUSE OP EMPLOYEE NO", 130), ("CAUSE OP EMPLOYEE NAME", 185),
]
N_TAIL = 4
PART_COLUMN = ("PART NO", 120)
GROUP_FIELDS = {
    "PART NO": "part_no", "SERIAL NO": "serial_key", "REJECT OP": "reject_op",
    "REJECT OP DESCRIPTION": "reject_op_desc", "CAUSE OP": "cause_op",
    "CAUSE OP DESCRIPTION": "cause_op_desc", "WORK CENTRE": "wc_code",
    "WC DESCRIPTION": "wc_name", "FW WEEK": "iso_week", "CAUSE OP WORK CTR": "cause_wc",
    "CAUSE OP MACHINE": "cause_machine", "CAUSE OP EMPLOYEE NO": "cause_emp_no",
    "CAUSE OP EMPLOYEE NAME": "cause_emp_name", "RW EMPLOYEE NO": "emp_no",
    "RW EMPLOYEE NAME": "emp_name", "RW DATE": "rw_date",
}
GROUP_DEFAULT = "SERIAL NO"
# v69 (RW D1): the "Group by" bar - heading, and the columns merged into one
# box cell for that grouping (the group's value and its description)
GROUP_BAR = [("Serial no", "SERIAL NO"), ("Reject op", "REJECT OP"), ("Cause op", "CAUSE OP"),
             ("Cause op machine", "CAUSE OP MACHINE"), ("Cause op employee", "CAUSE OP EMPLOYEE NAME"),
             ("Work centre", "WORK CENTRE"), ("FW week", "FW WEEK")]
GROUP_MERGE = {"SERIAL NO": ("PART NO", "SERIAL NO"), "REJECT OP": ("REJECT OP", "REJECT OP DESCRIPTION"),
               "CAUSE OP": ("CAUSE OP", "CAUSE OP DESCRIPTION"),
               "CAUSE OP MACHINE": ("CAUSE OP WORK CTR", "CAUSE OP MACHINE"),
               "CAUSE OP EMPLOYEE NAME": ("CAUSE OP EMPLOYEE NO", "CAUSE OP EMPLOYEE NAME"),
               "WORK CENTRE": ("WORK CENTRE", "WC DESCRIPTION"), "FW WEEK": ("FW WEEK",)}
ARROW_COL = (" ", 24)
ALLPARTS_COLS = [("ENGINEER", 110), ("GROUP", 80), ("PART NO", 120),
                 ("REJECTED PARTS", 100), ("RW HOUR", 90), ("ENTRIES", 70)]


def part_tag(part_no):
    if isinstance(part_no, (list, set, tuple)):
        parts = sorted(part_no)
        if not parts:
            return ALL
        return parts[0] if len(parts) == 1 else "%d parts" % len(parts)
    return part_no


def raw_layout(show_part_first):
    if show_part_first:
        return [PART_COLUMN] + BASE_COLUMNS, 2, [0, 1]
    return BASE_COLUMNS, 1, [0]


def raw_row(rec, show_part_first):
    base = [rec["serial_no"], rec["reject_op"], rec["reject_op_desc"], rec["cause_op"],
            rec["cause_op_desc"], fmt_hour(rec["rw_hour"]), rec["wc_code"], rec["wc_name"],
            rec.get("emp_no") or UNKNOWN, rec.get("emp_name") or UNKNOWN,
            rec["rw_date"], rec["iso_week"], rec.get("cause_wc", UNKNOWN),
            rec.get("cause_machine", UNKNOWN), rec.get("cause_emp_no", UNKNOWN),
            rec.get("cause_emp_name", UNKNOWN)]
    return ([rec["part_no"]] + base) if show_part_first else base


def hour_col_index(columns):
    for i, c in enumerate(columns):
        if str(c[0]).split("\n")[0].strip() == "RW HOUR":
            return i
    return max(0, len(columns) - 5 - N_TAIL)


def blank_row(n, hour_index, text, hours):
    row = [""] * n
    row[hour_index - 1] = text
    row[hour_index] = hours
    return row


class TableDialog(QDialog):
    def __init__(self, parent, title, note, cols, rows, bgs=None, bolds=None, groups=None,
                 frozen=0, size=(1180, 440)):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.resize(*size)
        lay = QVBoxLayout(self)
        lay.addWidget(label(note, muted=True, wrap=True))
        self.table = DataTable()
        self.table.set_data(autofit_columns(cols, rows), rows, bgs, bolds, groups or [],
                            frozen=frozen)
        lay.addWidget(self.table, 1)


def show_rework_detail(serial, op, part_disp=""):
    """The rework entries of one serial at one operation (opened from a
    waterfall cell)."""
    rows = ctx.db.rework_rows_for(serial, op)
    if not rows:
        QMessageBox.information(ctx.window, "No rework record",
                                "No rework entry is stored for serial %s at operation %s."
                                % (serial, op))
        return
    index, comp, opdesc = lookups(ctx.db, ctx.db.merge_on("analysis"))
    recs = enrich(rows, index, comp, opdesc, ctx.db.cause_op_index({norm_text(serial)}))
    cols, frozen, _m = raw_layout(True)
    data = [raw_row(r, True) for r in recs]
    data.append(blank_row(len(cols), hour_col_index(cols), "TOTAL  (%d entries)" % len(recs),
                          fmt_hour(sum(r["rw_hour"] for r in recs))))
    TableDialog(ctx.window, "%s - rework %s / op %s" % (APP_TITLE, serial, op),
                "%s   serial %s   operation %s   -   %d rework entry(ies), %s hour(s) in total"
                % (part_disp or recs[0]["part_no"], serial, op, len(recs),
                   fmt_hour(sum(r["rw_hour"] for r in recs))),
                cols, data, ["a"] * len(recs) + ["sub"], [False] * len(recs) + [True],
                [(0, len(recs) - 1)] if recs else [], frozen).exec()


ctx.hooks["show_rework_detail"] = show_rework_detail


class Page(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("Page")
        self.built = False
        self.current = {"result": None, "serial": None}
        self.group_by = GROUP_DEFAULT
        self.col_filters = {}
        self.sel_reject_ops, self.sel_cause_ops = [], []
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.refresh)

        outer = page_layout(self)
        # 2.7 (C1): the modules are a switch group in the title row, beside
        # the full Excel report; every module card exports what it shows
        self.t_raw = Toggle("Per raw data", checked=True, slot=self.rebuild_panels)
        self.t_serial = Toggle("Per serial", slot=self.rebuild_panels)
        self.t_all = Toggle("All parts report", slot=self.rebuild_panels)
        mods = QFrame()
        mods.setProperty("segbox", True)
        ml = QHBoxLayout(mods)
        ml.setContentsMargins(3, 3, 3, 3)
        ml.setSpacing(2)
        for t in (self.t_raw, self.t_serial, self.t_all):
            ml.addWidget(t)
        exp = export_button(self.do_export)
        exp.setToolTip("Full report: summary, raw data, per serial and every module as shown")
        # 2.7 (C1): the detail panel at the right - the entry clicked, its
        # operation's last 12 weeks (display only, nothing is calculated anew)
        self.insp = Inspector("Click an entry in Per raw data to see it here.")
        self.insp_chart = AreaChart(190)
        self.insp_chart_lbl = self.insp.section("")
        self.insp.extra.addWidget(self.insp_chart_lbl)
        # 2.7.1: the chart does not follow the date filter (the other
        # filters hold) - one week on screen is read against those before
        self.insp_range = Seg([("4W", "4"), ("12W", "12"), ("1Y", "52")], "4",
                              slot=self.paint_chart)
        self.insp_range.setToolTip("How many weeks the chart shows, up to the week the date filter "
                                   "ends in.\nThe date filter does not cut it; its own weeks are "
                                   "shaded. Every other filter applies.")
        self.insp.extra.addWidget(self.insp_range)
        self.insp.extra.addWidget(self.insp_chart)
        self.insp_wf = button("Open in Waterfall", slot=self.open_in_waterfall)
        self.insp_wf.setToolTip("The serial's part on the Waterfall page, the serial picked")
        self.insp_wf.hide()
        self.insp.foot.addWidget(self.insp_wf, 1)
        self.insp_trav = button("Show traveler", slot=self.open_traveler)
        self.insp_trav.setToolTip("The serial's operations from top to bottom: lead time, "
                                  "who completed each one, on which machine")
        self.insp_trav.hide()
        self.insp.foot.addWidget(self.insp_trav, 1)
        self.insp_rec = None
        self.row_recs, self.row_box = {}, {}
        page_head(outer, "RW Analysis", "Rework records and per-serial history", mods,
                  self.insp.make_toggle(), exp)

        self.bar = FilterBar(week_start_fn=lambda: ctx.db.week_start("analysis"),
                             part_multi=True, with_machines=True,
                             machine_scope_fn=self.machine_scope, wip_label="By WIP part",
                             options_fold=True)
        self.bar.remember("analysis")          # 2.1.1: last filters per account
        self.bar.changed.connect(self.schedule)
        self.bar.eng_grp_changed.connect(self.cascade)
        outer.addWidget(self.bar)

        # the totals are read in the Per raw data card's head (the design)
        self.m_parts = MetricBox("PART COUNT")
        self.m_hours = MetricBox("TOTAL RW HOUR")
        self.m_fty = MetricBox("FTY")
        # 2.7 (C1): hours per reworked part - RW HOUR / PART COUNT as shown
        self.m_per = MetricBox("PER REWORKED PART")
        self.m_per.setToolTip("Total RW hour divided by the part count above")
        self.removed_btn = button("", slot=self.show_removed)
        self.removed_btn.setProperty("flat", True)
        self.removed_btn.hide()

        # wraps on a narrow window instead of pushing the page sideways
        trow_w = QWidget()
        trow = FlowLayout(trow_w, 8)
        # 2.7 (C1): the totals as the page's summary numbers
        for m in (self.m_parts, self.m_hours, self.m_fty, self.m_per):
            m.setMinimumWidth(110)
            trow.addWidget(m)
        trow.addWidget(self.removed_btn)
        self.zoom = ZoomControl(lambda: [self.raw_table, self.serial_table, self.all_table])
        trow.addWidget(self.zoom)
        outer.addWidget(trow_w)

        self.grid = ModuleGrid()
        outer.addWidget(with_inspector(self.grid, self.insp))
        # PER RAW DATA
        self.raw = ModuleCard("Per raw data", "one box per serial number", on_export=self.export_raw_view)
        self.group_lbl = label("grouped by SERIAL NO", obj="CardTitle")
        self.group_lbl.hide()
        self.colf_lbl = label("", wrap=True)
        self.open_all, self.closed, self.opened = True, set(), set()
        self.exp_btn = button("▴  Collapse all", slot=self.toggle_all)
        self.exp_btn.setProperty("primary", False)
        self.group_seg = Seg([(t, k) for t, k in GROUP_BAR], GROUP_DEFAULT)
        self.group_seg.changed.connect(lambda v: self.set_group(v))
        self.t_fit = Toggle("Fit to width", checked=bool(ctx.prefs.get("rw_fit_width")),
                            slot=self.fit_changed)
        self.t_fit.setToolTip("On: every column on screen, long texts shortened.  "
                              "Off: full texts, scroll sideways.")
        tb = QWidget()
        tbl = FlowLayout(tb, 8)
        for w in (self.exp_btn, hbox(label("Group by", muted=True), self.group_seg, spacing=8),
                  self.t_fit, label("click a heading to filter", muted=True)):
            tbl.addWidget(w)
        self.raw.content_lay.addWidget(tb)
        self.raw.content_lay.addWidget(self.colf_lbl)
        self.colf_lbl.hide()
        self.raw_table = DataTable()
        self.raw_table.on_head_menu = self.head_menu
        self.raw_table.on_head_click = self.head_click
        self.raw_table.on_cell_click = self.cell_click
        self.raw_table.fit_rows(18)
        self.raw_table.stripes = True
        self.raw_table.fit_width = bool(ctx.prefs.get("rw_fit_width"))
        self.raw_table.grid = True
        self.raw.content_lay.addWidget(self.raw_table, 1)
        self.grand_lbl = QLabel("")
        self.grand_lbl.setObjectName("GrandTotal")
        self.raw.content_lay.addWidget(self.grand_lbl)
        self.box_rows = {}
        # PER SERIAL
        self.ser = ModuleCard("Per serial", "full history", on_export=self.export_serial_view)
        self.serial_cb = QComboBox()
        self.serial_cb.setEditable(True)
        self.serial_cb.setMinimumWidth(200)
        self.serial_cb.lineEdit().setPlaceholderText("pick or type a serial")
        self.serial_cb.lineEdit().editingFinished.connect(self.schedule)
        self.serial_cb.activated.connect(lambda _i: self.schedule())
        self.ser.content_lay.addWidget(hbox(label("Serial", muted=True), self.serial_cb, None))
        self.serial_table = DataTable()
        self.serial_table.serial_col = 0
        self.serial_table.fit_rows(12)
        self.ser.content_lay.addWidget(self.serial_table, 1)
        # ALL PARTS
        self.allp = ModuleCard("All parts report",
                               "every part in this time frame, filters above not applied",
                               on_export=self.export_all_view)
        self.all_table = DataTable()
        self.all_table.fit_rows(16)
        self.allp.content_lay.addWidget(self.all_table, 1)
        self.grid.add(self.raw, wide=True)
        self.grid.add(self.ser)
        self.grid.add(self.allp)
        for t, c in ((self.t_raw, self.raw), (self.t_serial, self.ser), (self.t_all, self.allp)):
            c.setVisible(t.isChecked())
        self.grid.relayout()
        # 2.7.6: the page's own options, modules and heading filters
        self.memory = ViewMemory("analysis", {
            "raw": self.t_raw, "serial": self.t_serial, "all": self.t_all,
            "range": self.insp_range, "fit": self.t_fit}, {
            "group": (lambda: self.group_by, self.put_group),
            "headings": (lambda: {k: sorted(v) for k, v in self.col_filters.items()},
                         self.put_headings)}, self.view_restored)

    def put_group(self, g):
        if g in GROUP_FIELDS or g == GROUP_DEFAULT:
            self.group_by = g
            self.group_lbl.setText("grouped by %s" % g)
            if g in dict((k, 1) for _t, k in GROUP_BAR):
                self.group_seg.set(g)

    def put_headings(self, d):
        self.col_filters = {k: set(v) for k, v in (d or {}).items() if k in GROUP_FIELDS and v}

    def view_restored(self):
        self.raw_table.fit_width = self.t_fit.isChecked()
        self.paint_col_filters()
        for t, c in ((self.t_raw, self.raw), (self.t_serial, self.ser), (self.t_all, self.allp)):
            c.setVisible(t.isChecked() or c.detached)
        self.grid.relayout()
        self.schedule()

    # ---------------------------------------------------------------
    def machine_scope(self):
        f = self.current_filters(apply_machines=False)
        d1, d2 = time_mode_to_date_range(f, ctx.db.week_start("analysis"))
        return (allowed_part_keys(ctx.db, f.get("engineer"), f.get("part_group"),
                                  f.get("part_no"), f.get("merge")), d1, d2)

    def cascade(self):
        parts = ctx.db.all_parts(ctx.db.merge_on("analysis"))
        eng = self.bar.engineer()
        groups = sorted({p["part_group"] for p in parts if p["part_group"] and
                         (eng == ALL or (p["engineer"] or "").upper() == eng.upper())})
        grp = self.bar.set_choices(self.bar.grp, groups)
        pnos = sorted({p["part_no"] for p in parts
                       if (eng == ALL or (p["engineer"] or "").upper() == eng.upper())
                       and (grp == ALL or p["part_group"] == grp)})
        self.bar.parts.rebuild(pnos)
        self.schedule()

    def refresh_filter_sources(self):
        self.bar.set_choices(self.bar.eng, ctx.db.engineers())
        self.bar.refresh_years(ctx.db.rw_years())
        cur = self.serial_cb.currentText()
        self.serial_cb.blockSignals(True)
        self.serial_cb.clear()
        self.serial_cb.addItems(ctx.db.serials())
        self.serial_cb.setEditText(cur)
        self.serial_cb.blockSignals(False)
        self.cascade()

    def cascade_quiet(self):
        parts = ctx.db.all_parts(ctx.db.merge_on("analysis"))
        eng = self.bar.engineer()
        groups = sorted({p["part_group"] for p in parts if p["part_group"] and
                         (eng == ALL or (p["engineer"] or "").upper() == eng.upper())})
        self.bar.set_choices(self.bar.grp, groups)
        grp = self.bar.group()
        self.bar.parts.rebuild(sorted({p["part_no"] for p in parts
                                       if (eng == ALL or (p["engineer"] or "").upper() == eng.upper())
                                       and (grp == ALL or p["part_group"] == grp)}))

    def current_filters(self, apply_machines=True):
        b = self.bar
        f = dict(b.filters())
        f.update({"engineer": b.engineer(), "part_group": b.group(),
                  "part_no": b.parts.get_selected(),
                  "merge": ctx.db.merge_on("analysis"),
                  "wk_day": ctx.db.week_start("analysis"),
                  "reject_ops": list(self.sel_reject_ops), "cause_ops": list(self.sel_cause_ops),
                  "wip_only": bool(b.wip and b.wip.isChecked()),
                  "serials": sorted(b.get_serials()),
                  "exclude_flag_kinds": [k for k, t in b.exclude_flags.items() if t.isChecked()],
                  "only_flag_kinds": [k for k, t in b.only_flags.items() if t.isChecked()],
                  "need_cause_details": bool(self.t_raw.isChecked() or self.raw.detached)})
        m = f["time_mode"]
        yr = f.get("year") or "all years"
        f["time_label"] = {"week": "FW week %s / %s" % (f.get("week"), yr),
                           "weeks": "FW weeks %s - %s / %s" % (f.get("week_start"), f.get("week_end"), yr),
                           "month": "%s %s" % (b.month.currentText(), f.get("year") or "?"),
                           "dates": "%s ... %s" % (f.get("date_start") or "start", f.get("date_end") or "end"),
                           }.get(m, "all time")
        if apply_machines:
            d1, d2 = time_mode_to_date_range(f, ctx.db.week_start("analysis"))
            scope = allowed_part_keys(ctx.db, f.get("engineer"), f.get("part_group"),
                                      f.get("part_no"), f.get("merge"))
            from_m = b.machine_serials(d1, d2, part_keys=scope)
            if from_m is not None:
                chosen = b.get_serials()
                f["serials"] = sorted((chosen & from_m) if chosen else from_m) or NO_SERIAL
        return f

    # ---------------------------------------------------------------
    def rebuild_panels(self):
        for t, c in ((self.t_raw, self.raw), (self.t_serial, self.ser), (self.t_all, self.allp)):
            c.setVisible(t.isChecked() or c.detached)
        self.grid.relayout()
        self.refresh()

    def on_show(self):
        if not self.built:
            self.built = True
            self.bar.set_choices(self.bar.eng, ctx.db.engineers())
            self.bar.refresh_years(ctx.db.rw_years())
            self.cascade_quiet()
            # 2.7.6: the page opens as the account left it; this week and
            # the account's own engineer only the first time (it was every
            # start, v73)
            self.bar.start_week()
            self.timer.stop()
            for t, c in ((self.t_raw, self.raw), (self.t_serial, self.ser), (self.t_all, self.allp)):
                c.setVisible(t.isChecked())
            self.serial_cb.addItems(ctx.db.serials())
            self.serial_cb.setEditText("")
        self.refresh(force=True)

    def reload(self):
        if self.built:
            self.refresh_filter_sources()

    def annotations_changed(self):
        if self.built and self.isVisible():
            self.refresh()

    def notes_visibility_changed(self):
        self.annotations_changed()

    def schedule(self):
        if self.built:
            self.timer.start(220)

    # ---------------------------------------------------------------
    def regroup(self, res):
        boxes = self.apply_col_filters(res.get("groups") or [])
        if self.group_by == GROUP_DEFAULT:
            return boxes
        field = GROUP_FIELDS.get(self.group_by)
        if not field:
            return boxes
        out = {}
        for _k, recs in boxes:
            for rec in recs:
                v = rec.get(field)
                out.setdefault("" if v is None else str(v), []).append(rec)
        return sorted(out.items(), key=lambda kv: (-sum(r["rw_hour"] for r in kv[1]), kv[0]))

    def apply_col_filters(self, boxes):
        if not self.col_filters:
            return boxes
        sel = [(GROUP_FIELDS[a], v) for a, v in self.col_filters.items() if a in GROUP_FIELDS]
        out = []
        for key, recs in boxes:
            keep = [r for r in recs
                    if all(("" if r.get(f) is None else str(r.get(f))) in ok for f, ok in sel)]
            if keep:
                out.append((key, keep))
        return out

    def column_values(self, heading):
        field = GROUP_FIELDS.get(heading)
        res = self.current.get("result")
        if not field or not res:
            return {}
        count = {}
        for _k, recs in (res.get("groups") or []):
            for rec in recs:
                v = rec.get(field)
                v = "" if v is None else str(v)
                count[v] = count.get(v, 0) + 1
        return count

    def head_menu(self, ci, gpos):
        cols = self.raw_table.columns
        if ci < 0 or ci >= len(cols):
            return
        heading = str(cols[ci][0]).split("\n")[0].strip()
        m = QMenu(self)
        a = m.addAction(heading); a.setEnabled(False)
        m.addSeparator()
        if heading in GROUP_FIELDS:
            m.addAction("Group by  %s" % heading, lambda: self.set_group(heading))
            sel = self.col_filters.get(heading)
            m.addAction(("Filter  %s ...  (%d selected)" % (heading, len(sel))) if sel
                        else "Filter  %s ..." % heading, lambda: self.open_col_filter(heading))
            if sel:
                m.addAction("Clear filter on %s" % heading, lambda: self.clear_col_filter(heading))
        else:
            b = m.addAction("This column cannot group or filter"); b.setEnabled(False)
        if self.group_by != GROUP_DEFAULT or self.col_filters:
            m.addSeparator()
        if self.group_by != GROUP_DEFAULT:
            m.addAction("Grouping: back to %s (default)" % GROUP_DEFAULT,
                        lambda: self.set_group(GROUP_DEFAULT))
        if self.col_filters:
            m.addAction("Clear ALL column filters (%d)" % len(self.col_filters),
                        self.clear_all_col_filters)
        m.exec(gpos)

    def set_group(self, col):
        if self.group_by == col:
            return
        self.group_by = col
        self.memory.touch()
        self.group_lbl.setText("grouped by %s" % col)
        if hasattr(self, "group_seg") and self.group_seg.get() != col and col in dict((k, 1) for _t, k in GROUP_BAR):
            self.group_seg.blockSignals(True)
            self.group_seg.set(col)
            self.group_seg.blockSignals(False)
        self.open_all, self.closed, self.opened = True, set(), set()
        self.refresh(force=True)

    def fit_changed(self):
        """Fit to width on/off (v69): off shows every text in full and the
        table scrolls sideways with its first columns held still."""
        on = self.t_fit.isChecked()
        ctx.prefs["rw_fit_width"] = on
        save_prefs(ctx.prefs)
        self.raw_table.fit_width = on
        self.refresh(force=True)

    def toggle_all(self):
        """Expand all / collapse all (v69).  With everything closed, a click
        on one box opens just that one."""
        if self.open_all and not self.closed:
            self.open_all, self.closed, self.opened = False, set(), set()
        else:
            self.open_all, self.closed, self.opened = True, set(), set()
        self.refresh(force=True)

    def is_open(self, key):
        return (key not in self.closed) if self.open_all else (key in self.opened)

    def cell_click(self, r, c):
        rec = self.row_recs.get(r)
        if rec is not None and c != 0:
            self.inspect(rec, box=self.row_box.get(r))
        key = self.box_rows.get(r)
        if key is None:
            return
        # v71: only the arrow at the far left opens / closes a box - a click
        # on the part or serial (to read or select it) must not fold it
        if c != 0:
            return
        if self.open_all:
            self.closed.symmetric_difference_update({key})
        else:
            self.opened = set() if key in self.opened else {key}
        self.refresh(force=True)

    def head_click(self, ci):
        cols = self.raw_table.columns
        if 0 <= ci < len(cols):
            heading = str(cols[ci][0]).split("\n")[0].strip()
            if heading in GROUP_FIELDS:
                self.open_col_filter(heading)

    def open_col_filter(self, heading):
        count = self.column_values(heading)
        if not count:
            QMessageBox.information(self, "Filter", "Nothing to filter on in %s." % heading)
            return
        items = [(v, "%d row(s)" % n) for v, n in sorted(count.items(), key=lambda kv: (-kv[1], kv[0]))]

        def apply(chosen):
            if chosen and len(chosen) < len(items):
                self.col_filters[heading] = set(chosen)
            else:
                self.col_filters.pop(heading, None)
            self.paint_col_filters()
            self.refresh(force=True)
        MultiSelect(self, "Filter - %s" % heading, items,
                    sorted(self.col_filters.get(heading) or ()), apply).exec()

    def clear_col_filter(self, heading):
        self.col_filters.pop(heading, None)
        self.paint_col_filters()
        self.refresh(force=True)

    def clear_all_col_filters(self):
        self.col_filters.clear()
        self.paint_col_filters()
        self.refresh(force=True)

    def paint_col_filters(self):
        if getattr(self, "memory", None) is not None:
            self.memory.touch()
        if not self.col_filters:
            self.colf_lbl.hide()
            return
        parts = ["%s: %d" % (a, len(v)) for a, v in sorted(self.col_filters.items())]
        self.colf_lbl.setText("COLUMN FILTERS (this table only) - %s   [right-click a heading to clear]"
                              % ",  ".join(parts))
        self.colf_lbl.setStyleSheet("color: %s; font-weight: 600;" % ctx.TH["danger"])
        self.colf_lbl.show()

    def apply_page_week(self, res):
        ws = ctx.db.week_start("analysis")
        if ws == ctx.db.week_start():
            return
        off = week_offset(ws)
        for _k, recs in (res.get("groups") or []):
            for rec in recs:
                d = parse_date(rec.get("rw_date"))
                if d is not None:
                    rec["iso_year"], rec["iso_week"] = iso_year_week(d, off)

    # ---------------------------------------------------------------
    def refresh(self, force=False):
        if not self.built:
            return
        if not force and not self.isVisible() and not any(c.detached for c in (self.raw, self.ser, self.allp)):
            return
        self.timer.stop()
        ctx.busy(True, "Analysing rework data...")
        try:
            self._refresh()
        except Exception as e:
            traceback.print_exc()
            ctx.status("Analysis error: %s" % e)
        finally:
            ctx.busy(False)

    def _refresh(self):
        if ctx.db.counts()["rw"] == 0:
            for t in (self.raw_table, self.serial_table, self.all_table):
                t.clear()
            for m in (self.m_parts, self.m_hours, self.m_fty, self.m_per):
                m.set("0")
            self.inspect_none(None)
            ctx.status("No RW data loaded yet - go to DATA & SETTINGS.")
            return
        f = self.current_filters()
        res = run_analysis_cached(ctx.db, f)
        self.current["result"] = res
        self.apply_page_week(res)
        self.m_parts.set(res["part_count"])
        self.m_hours.set(fmt_hour(res["rw_hour"]))
        self.m_fty.set(("%.1f%%" % res["fty"]) if res["fty"] is not None else "-")
        self.m_per.set(("%s h" % fmt_num(res["rw_hour"] / res["part_count"]))
                       if res["part_count"] else "-")
        self.inspect_refresh(res)
        self.raw.set_sub("%s parts · %s h · FTY %s" % (res["part_count"], fmt_hour(res["rw_hour"]),
                                                      self.m_fty.val.text()))
        if self.t_all.isChecked() or self.allp.detached:
            self.refresh_all_parts(f)
        show_part_first = not isinstance(f["part_no"], str) or f["part_no"] == ALL
        columns, frozen, merge = raw_layout(show_part_first)
        if self.t_raw.isChecked() or self.raw.detached:
            self.fill_raw(res, columns, show_part_first)
        if self.t_serial.isChecked() or self.ser.detached:
            sn = self.serial_cb.currentText().strip()
            if sn:
                recs = serial_history(ctx.db, sn)
                self.current["serial"] = (sn, recs)
                # v69 (RW D1): the columns that tell one serial's story
                scols = [("REJECT OP", 70), ("REJECT OP DESCRIPTION", 160), ("CAUSE OP", 70),
                         ("CAUSE OP DESCRIPTION", 160), ("RW HOUR", 70), ("CAUSE OP MACHINE", 130),
                         ("CAUSE OP EMPLOYEE", 130), ("RW EMPLOYEE", 120), ("RW DATE", 90)]
                rows = [[r["reject_op"], r["reject_op_desc"], r["cause_op"], r["cause_op_desc"],
                         fmt_hour(r["rw_hour"]), r.get("cause_machine", UNKNOWN),
                         r.get("cause_emp_name", UNKNOWN), r.get("emp_name") or UNKNOWN, r["rw_date"]]
                        for r in recs]
                bgs, bolds = ["a"] * len(rows), [False] * len(rows)
                spans, fgs = {}, {}
                if recs:
                    rows.append(["TOTAL  ·  %d entries" % len(recs), "", "", "",
                                 "%s h" % fmt_hour(sum(r["rw_hour"] for r in recs)), "", "", "", ""])
                    bgs.append("sub")
                    bolds.append(True)
                    spans[(len(rows) - 1, 0)] = 4
                    fgs[(len(rows) - 1, 4)] = ctx.TH["accent"]
                self.serial_table.serial_col = -1
                self.serial_table.fit_width = True
                self.serial_table.grid = True
                al = ["w"] * 9
                al[4] = "e"
                self.serial_table.set_data(autofit_columns(scols, rows), rows, bgs, bolds,
                                           cell_span=spans, cell_fg=fgs, align=al)
                fk = ctx.db.flag_map().get(norm_text(sn))
                self.ser.set_sub(("full history · %s" % fk.upper()) if fk else "full history")
            else:
                self.current["serial"] = None
                self.serial_table.set_data([("SERIAL NO", 340)], [["Pick or type a serial number above"]])
        self.zoom.apply_zoom()
        who = part_tag(f["part_no"]) if f["part_no"] != ALL else (
            f["part_group"] if f["part_group"] != ALL else f["engineer"])
        msg = "%s  |  %s  |  PART COUNT %d  |  RW HOUR %s" % (who, f["time_label"], res["part_count"],
                                                             fmt_hour(res["rw_hour"]))
        if f.get("wip_only"):
            msg += "  |  BY WIP PART"
        if res["unknown_work_centers"]:
            msg += "  |  work centres missing from COMP: %s" % ", ".join(res["unknown_work_centers"][:6])
        n_removed = ctx.db.discarded_count()
        if n_removed:
            self.removed_btn.setText("Removed rows: %d" % n_removed)
            self.removed_btn.show()
            msg += "  |  %d row(s) removed at import" % n_removed
        else:
            self.removed_btn.hide()
        ctx.status(msg)

    def fill_raw(self, res, columns, show_part_first):
        """PER RAW DATA (v69, design RW D1): every column shares the width;
        one box per group with the group's columns merged into one cell, a
        TOTAL row under every open box, closed boxes show their latest entry
        with the box's total hours; GRAND TOTAL under the table."""
        cols = [ARROW_COL] + list(columns)
        names = [str(c[0]) for c in cols]
        ncol = len(cols)
        hidx = names.index("RW HOUR")
        merge_names = GROUP_MERGE.get(self.group_by, (self.group_by,))
        merge = [names.index(n) for n in merge_names if n in names]
        self._merge_cols = merge
        sidx = names.index("SERIAL NO")
        self.raw_table.serial_col = sidx
        flags = ctx.db.flag_map()
        notes = (ctx.db.user_note_colors(ctx.username(), ctx.is_admin() and ctx.show_all_notes)
                 if ctx.username() else {})
        rows, bgs, bolds, groups, spans, fgs, tips = [], [], [], [], {}, {}, {}
        self.box_rows = {}
        self.row_recs = {}
        self.row_box = {}
        n_ser, n_ent, hours = set(), 0, 0.0
        for gi, (key, recs) in enumerate(self.regroup(res)):
            key = str(key)
            recs = sorted(recs, key=lambda x: (str(x.get("rw_date") or ""), str(x.get("reject_op") or "")))
            tot_h = sum(x["rw_hour"] for x in recs)
            n_ent += len(recs)
            hours += tot_h
            for x in recs:
                n_ser.add(x.get("serial_key") or norm_text(x["serial_no"]))
            open_ = self.is_open(key)
            start = len(rows)
            shown = recs if open_ else recs[-1:]
            for x in shown:
                rk = x.get("serial_key") or norm_text(x["serial_no"])
                row = [""] + raw_row(x, show_part_first)
                self.row_recs[len(rows)] = x
                if not open_:
                    row[hidx] = "%s h" % fmt_hour(tot_h)
                    self.row_box[len(rows)] = (key, len(recs), tot_h)
                rows.append(row)
                k2 = flags.get(rk)
                bgs.append(k2 or notes.get(rk) or ("a" if gi % 2 == 0 else "b"))
                bolds.append(False)
                if k2:
                    fgs[(len(rows) - 1, sidx)] = ctx.flag_text(k2)
                elif notes.get(rk):
                    fgs[(len(rows) - 1, sidx)] = note_ink(notes[rk])
                self.box_rows[len(rows) - 1] = key
                if not open_ and len(recs) > 1:
                    tips[(len(rows) - 1, names.index("RW DATE"))] = "latest of %d entries" % len(recs)
                    tips[(len(rows) - 1, hidx)] = "total of %d entries (latest %s h)" % (
                        len(recs), fmt_hour(x["rw_hour"]))
            rows[start][0] = ("▾" if open_ else "▸")
            groups.append((start, len(rows) - 1))
            for ci in merge:
                fgs.setdefault((start, ci), ctx.TH["text"])
            if open_:
                tr = [""] * ncol
                first = 1
                if self.group_by != GROUP_DEFAULT and sidx + 1 < hidx:
                    # v70: grouped by anything but the serial - the box counts
                    # its distinct serials, under the SERIAL NO column
                    n_s = len({x.get("serial_key") or norm_text(x["serial_no"]) for x in recs})
                    tr[sidx] = "%d serial%s" % (n_s, "" if n_s == 1 else "s")
                    fgs[(len(rows), sidx)] = ctx.TH["accent"]
                    first = sidx + 1
                    tr[first] = "TOTAL  %s" % key
                else:
                    tr[first] = "TOTAL  %s  ·  %d %s" % (key, len(recs),
                                                       "entry" if len(recs) == 1 else "entries")
                tr[hidx] = "%s h" % fmt_hour(tot_h)
                rows.append(tr)
                bgs.append("sub")
                bolds.append(True)
                spans[(len(rows) - 1, first)] = hidx - first
                fgs[(len(rows) - 1, hidx)] = ctx.TH["accent"]
                self.box_rows[len(rows) - 1] = None
        self.box_rows = {r: k for r, k in self.box_rows.items() if k is not None}
        # v70: serial boxes get a firmer line between them
        self.raw_table.group_line = 2 if self.group_by == GROUP_DEFAULT else 1
        self.raw.set_sub("%d boxes · %d rows · grouped by %s" % (len(groups), n_ent, self.group_by))
        self.exp_btn.setText("▴  Collapse all" if (self.open_all and not self.closed) else "▾  Expand all")
        align = ["center"] + ["w"] * (ncol - 1)
        align[hidx] = "e"
        self.raw_table.set_data(autofit_columns(cols, rows), rows, bgs, bolds, groups,
                                merge_cols=[0] + merge,
                                frozen=0 if self.raw_table.fit_width else sidx + 1, cell_span=spans,
                                cell_fg=fgs, align=align)
        self.raw_table.cell_tip = tips
        flt = (" · filtered on %s" % ", ".join("%s (%d)" % (a, len(v)) for a, v in sorted(self.col_filters.items()))
               if self.col_filters else " · every row that passes the filters")
        self.grand_lbl.setText("<b>GRAND TOTAL</b><span style='color:%s'>%s</span>"
                               "&nbsp;&nbsp;&nbsp;&nbsp; Serials <b>%d</b> &nbsp;&nbsp; Entries <b>%d</b>"
                               " &nbsp;&nbsp; RW hour <b>%s</b>"
                               % (ctx.TH["muted"], flt, len(n_ser), n_ent, fmt_hour(hours)))

    def all_parts_data(self, f):
        rows = totals_by_part(ctx.db, f)
        data = [[r["engineer"] or UNKNOWN, r["part_group"] or UNKNOWN, r["part_no"],
                 str(r["parts"]), fmt_hour(r["hour"]), str(r["entries"])] for r in rows]
        if data:
            data.append(["", "", "TOTAL  (%d parts)" % len(rows), str(sum(r["parts"] for r in rows)),
                         fmt_hour(sum(r["hour"] for r in rows)), str(sum(r["entries"] for r in rows))])
        bgs = ["a" if i % 2 == 0 else "b" for i in range(max(0, len(data) - 1))]
        bolds = [False] * len(bgs)
        if data:
            bgs.append("sub")
            bolds.append(True)
        return data, bgs, bolds

    def refresh_all_parts(self, f):
        try:
            data, bgs, bolds = self.all_parts_data(f)
        except Exception:
            self.all_table.clear()
            return
        self.all_table.set_data(autofit_columns(ALLPARTS_COLS, data), data, bgs, bolds, frozen=3,
                                align=["w", "w", "w", "e", "e", "e"])

    # ---- 2.7: Excel, as shown ----
    def _filters_note(self):
        res = self.current.get("result")
        if not res:
            return ""
        f = res["filters"]
        who = part_tag(f["part_no"]) if f["part_no"] != ALL else (
            f["part_group"] if f["part_group"] != ALL else f["engineer"])
        bits = ["All parts" if who == ALL else "%s" % who, f.get("time_label") or "all time"]
        if f.get("wip_only"):
            bits.append("by WIP part")
        if self.col_filters:
            bits.append("column filters: " + ", ".join("%s (%d)" % (a, len(v)) for a, v in sorted(self.col_filters.items())))
        return "  |  ".join(bits)

    def _tag(self):
        res = self.current.get("result")
        if not res:
            return "ALL"
        f = res["filters"]
        return str(part_tag(f["part_no"]) if f["part_no"] != ALL else (
            f["part_group"] if f["part_group"] != ALL else f["engineer"]))

    def raw_spec(self):
        if not self.raw_table.rows:
            return None
        return table_spec(self.raw_table, "RW ANALYSIS - PER RAW DATA (grouped by %s)" % self.group_by,
                          self._filters_note(), plain_text(self.grand_lbl.text()))

    def serial_spec(self):
        sr = self.current.get("serial")
        if not sr:
            return None
        return table_spec(self.serial_table, "RW ANALYSIS - PER SERIAL %s" % sr[0], self.ser.sub_lbl.text())

    def all_spec(self):
        res = self.current.get("result")
        if not res:
            return None
        f = res["filters"]
        if self.all_table.rows and (self.t_all.isChecked() or self.allp.detached):
            return table_spec(self.all_table, "RW ANALYSIS - ALL PARTS REPORT",
                              "every part in this time frame (%s)" % (f.get("time_label") or "all time"))
        data, bgs, bolds = self.all_parts_data(f)
        if not data:
            return None
        cols = autofit_columns(ALLPARTS_COLS, data)
        return dict(title="RW ANALYSIS - ALL PARTS REPORT",
                    note="every part in this time frame (%s)" % (f.get("time_label") or "all time"),
                    footer="", columns=[c[0] for c in cols], widths=[c[1] for c in cols], rows=data,
                    row_bg=bgs, row_bold=bolds, groups=[], merge_cols=[], cell_span={}, cell_bg={},
                    plain=set())

    def export_raw_view(self):
        if not self.current.get("result"):
            QMessageBox.warning(self, "Nothing to export", "Run an analysis first.")
            return
        export_view_dialog(self, "RW_Raw_%s" % self._tag(), lambda: [("PER RAW DATA", self.raw_spec())])

    def export_serial_view(self):
        sr = self.current.get("serial")
        if not sr:
            QMessageBox.warning(self, "Nothing to export", "Pick a serial first.")
            return
        export_view_dialog(self, "RW_Serial_%s" % sr[0], lambda: [("PER SERIAL", self.serial_spec())])

    def export_all_view(self):
        if not self.current.get("result"):
            QMessageBox.warning(self, "Nothing to export", "Run an analysis first.")
            return
        export_view_dialog(self, "RW_All_parts", lambda: [("ALL PARTS REPORT", self.all_spec())])

    def show_removed(self):
        rows = ctx.db.discarded_rows()
        if not rows:
            QMessageBox.information(self, "Nothing removed", "No row was removed.")
            return
        cols = [("MATERIAL", 130), ("SERIAL NO", 110), ("OPERATION", 100), ("CAUSE OP", 100),
                ("RW HOUR", 90), ("DATE", 105), ("WORK CENTRE", 110), ("REASON", 320)]
        data = [[r["material"], r["serial_no"], r["reject_op"], r["cause_op"], fmt_hour(r["rw_hour"]),
                 r["rw_date"] or UNKNOWN, r["wc_code"], r["reason"]] for r in rows]
        TableDialog(self, "Rows removed at import",
                    "Left out of the analysis: a single rework entry cannot be this long.",
                    cols, data, ["sub"] * len(data), frozen=2, size=(1000, 460)).exec()

    def do_export(self):
        res = self.current["result"]
        if not res:
            QMessageBox.warning(self, "Nothing to export", "Run an analysis first.")
            return
        f = res["filters"]
        tag = part_tag(f["part_no"]) if f["part_no"] != ALL else (
            f["part_group"] if f["part_group"] != ALL else f["engineer"])
        p, _x = QFileDialog.getSaveFileName(
            self, "Export", "RW_Analysis_%s.xlsx" % re.sub(r"[^A-Za-z0-9]+", "_", str(tag))[:32],
            "Excel (*.xlsx)")
        if not p:
            return
        sr = self.current.get("serial")
        try:
            if not f.get("need_cause_details"):
                ctx.busy(True, "Preparing export...")
                try:
                    res = run_analysis_cached(ctx.db, dict(f, need_cause_details=True))
                finally:
                    ctx.busy(False)
            export_to_excel(res, p, serial_recs=(sr[1] if sr else None),
                            serial_no=(sr[0] if sr else None))
            # 2.7: every module as it is shown, after the report's own sheets
            extra = []
            if self.t_raw.isChecked() or self.raw.detached:
                extra.append(("RAW AS SHOWN", self.raw_spec()))
            extra.append(("ALL PARTS REPORT", self.all_spec()))
            extra = [x for x in extra if x[1] and x[1].get("rows")]
            if extra:
                export_tables(p, extra, append=True)
        except Exception as e:
            QMessageBox.critical(self, "Export failed", "%s\n\n%s" % (e, traceback.format_exc()))
            return
        ctx.status("Exported: " + p)

    # ---------------------------------------------------------------
    # 2.7 (C1): the detail panel
    def inspect_refresh(self, res):
        rec = self.insp_rec
        if rec is not None:
            same = [x for x in res["records"] if x is rec or (
                x.get("serial_key") == rec.get("serial_key") and x.get("reject_op") == rec.get("reject_op")
                and x.get("rw_date") == rec.get("rw_date") and x.get("rw_hour") == rec.get("rw_hour"))]
            if same:
                self.inspect(same[0], res)
                return
        self.inspect_none(res)

    def shown_records(self, res):
        """The entries the Per raw data table shows (column filters applied)."""
        if not self.col_filters:
            return res["records"]
        return [x for _k, recs in self.regroup(res) for x in recs]

    def paint_chart(self):
        """The weekly chart: the operation picked, else every entry - week
        by week, whatever the date filter shows (2.7.1).  Column filters
        hold too, but for the week and the date."""
        res = self.current.get("result")
        rec = self.insp_rec
        n = int(self.insp_range.get())
        if not res:
            self.insp_chart.set_series([])
            self.insp_chart_lbl.setText("")
            return
        sel = [(GROUP_FIELDS[a], v) for a, v in self.col_filters.items()
               if a in GROUP_FIELDS and a not in ("FW WEEK", "RW DATE")]
        f = dict(res["filters"], need_cause_details=any(k.startswith("cause_") and k not in
                                                        ("cause_op", "cause_op_desc") for k, _v in sel))
        hist = rework_history(self.bar, f, n)
        recs = [r for r in hist["records"]
                if all(("" if r.get(k) is None else str(r.get(k))) in ok for k, ok in sel)]
        what, col = "ALL REWORK", None
        if rec is not None:
            op = str(rec.get("reject_op") or "")
            recs = [r for r in recs if str(r.get("reject_op") or "") == op]
            what, col = "THIS OPERATION", "#FF453A"
        series = weekly_series(recs, n, end=hist["end"])
        self.insp_chart_lbl.setText("%s · RW HOURS PER WEEK" % what)
        self.insp_chart.set_series(series, color=col, mark=history_mark(hist, len(series)))

    def inspect_none(self, res):
        """Nothing picked: every entry the filters pass, week by week."""
        self.insp_rec = None
        self.insp_wf.hide()
        self.insp_trav.hide()
        if res is None:
            self.current["result"] = None
        self.paint_chart()
        recs = self.shown_records(res) if res else []
        if not recs:
            self.insp.show_empty("REWORK", "No entries")
            return
        hrs = sum(x["rw_hour"] for x in recs)
        self.insp.set_rows("ALL ENTRIES SHOWN", "%s h rework" % fmt_hour(hrs), [
            ("Entries", len(recs)),
            ("Parts", len({x.get("part_no") for x in recs}) if self.col_filters else res["part_count"]),
            ("Serials", len({x.get("serial_key") or norm_text(x["serial_no"]) for x in recs})),
            ("Time frame", self.bar.time_label(self.bar.filters())),
        ])

    def inspect(self, rec, res=None, box=None):
        res = res or self.current.get("result")
        self.insp_rec = rec
        op = str(rec.get("reject_op") or "")
        cop = str(rec.get("cause_op") or "")
        cdesc = str(rec.get("cause_op_desc") or "")
        self.insp.set_rows("SELECTED ENTRY",
                           "op %s · %s" % (op, rec.get("reject_op_desc") or ""), [
            ("Serial", rec.get("serial_no") or ""),
            ("Part", rec.get("part_no") or ""),
            ("Caused at", ("op %s · %s" % (cop, cdesc)) if cop else UNKNOWN),
            ("Work centre", " · ".join(str(v) for v in (rec.get("wc_code"), rec.get("wc_name")) if v)),
            ("RW hours", fmt_hour(rec.get("rw_hour") or 0)),
            ("RW date", rec.get("rw_date") or ""),
            ("RW employee", rec.get("emp_name") or UNKNOWN),
            ("Cause machine", rec.get("cause_machine") or UNKNOWN),
        ] + ([("Box total (closed)", "%s h · %d entries" % (fmt_hour(box[2]), box[1]))]
             if box and box[1] > 1 else []))
        self.paint_chart()
        self.insp_wf.setVisible("waterfall_show_serial" in ctx.hooks)
        self.insp_trav.show()

    def open_traveler(self):
        rec = self.insp_rec
        if rec is not None:
            from qt_page_waterfall import show_traveler
            show_traveler(rec.get("serial_no"), rec.get("part_no"))

    def open_in_waterfall(self):
        rec = self.insp_rec
        if rec is not None and "waterfall_show_serial" in ctx.hooks:
            ctx.hooks["waterfall_show_serial"](rec.get("serial_no"), rec.get("part_no"))

    def refresh_theme(self):
        self.insp.paint()
        for m in (self.m_parts, self.m_hours, self.m_fty, self.m_per):
            m.paint()
        self.paint_col_filters()
        # v71: the table's text colours belong to the theme - rebuild it
        if self.built:
            self.refresh(force=True)
