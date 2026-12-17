# -*- coding: utf-8 -*-
"""CAUSE OP ANALYSIS - the Qt page (new design).

Same as the Tk page (page_cause.py): OVERALL CAUSE OP SHARE, PER PART /
PER REJECT OP and BY REWORK WORKCENTER - each one opened from MODULES and
each can go into its own window.  (v69: the cause op trend module was
taken out at the user's request; only the overall share opens by default.)  Every table shows the
numbers themselves (parts, hours) next to the percentages.
"""

import datetime
import re
import traceback

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QWidget, QHBoxLayout, QVBoxLayout, QMessageBox, QFileDialog, QFrame,
                               QLabel, QSizePolicy)

from wip_core import (ALL, UNKNOWN, all_parts_totals, export_cause_to_excel,
                      fmt_hour, run_analysis_cached, save_prefs, unit_key)
from qt_widgets import (ctx, Splitter, ModuleCard, DataTable, FilterBar, Toggle, label, ZoomControl,
                        MetricBox, heat_color, BarList, ModuleGrid, page_layout, page_head,
                        export_button, ViewMemory, export_tables, export_view_dialog, OpList, AreaChart,
                        Seg, weekly_series, fmt_num, mix, rework_history, history_mark)
from qt_page_analysis import part_tag

OVERALL_COLS = [("CAUSE OP", 90), ("CAUSE OP DESCRIPTION", 220), ("REJECTED PARTS", 100),
                ("% OF PARTS", 100), ("RW HOUR", 90), ("% OF RW HOUR", 110)]
REJECT_COLS = [("REJECT OP", 90), ("REJECT OP DESCRIPTION", 220)] + OVERALL_COLS[2:]
CAUSE_COLS = [("PART NO", 120), ("REJECT OP", 80), ("REJECT OP DESCRIPTION", 200),
              ("CAUSE OP", 80), ("CAUSE OP DESCRIPTION", 200), ("RW HOUR", 80),
              ("% OF THIS REJECT OP", 130)]
WORKCENTER_COLS = [("WORK CENTER GROUP", 160), ("REJECTED PARTS", 100), ("% OF PARTS", 100),
                   ("RW HOUR", 90), ("% OF RW HOUR", 110)]


class Page(QWidget):
    def __init__(self):
        super().__init__()
        self.setObjectName("Page")
        self.built = False
        self._agg = {"key": None}
        self.last = {"overall": [], "reject": [], "detail": [], "workcenter": [], "filters": None}
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.refresh)

        outer = page_layout(self)
        # 2.7 (C1): the modules as a switch group in the title row
        self.t_overall = Toggle("Overall cause op share", checked=True, slot=self.rebuild_panels)
        # 2.1.3: every module open on arrival - switch off what is not wanted
        self.t_detail = Toggle("Per part / per reject op", checked=True, slot=self.rebuild_panels)
        self.t_wc = Toggle("By rework work centre", checked=True, slot=self.rebuild_panels)
        # short names in the title row (the full name is the tooltip) - the
        # long ones made the row too wide for a 1280 px window
        for t, short in ((self.t_overall, "Overall"), (self.t_detail, "Per part"),
                         (self.t_wc, "Work centre")):
            t.setToolTip(t.text().strip())
            t.setText(Toggle.PAD + short)
        mods = QFrame()
        mods.setProperty("segbox", True)
        ml = QHBoxLayout(mods)
        ml.setContentsMargins(3, 3, 3, 3)
        ml.setSpacing(2)
        for t in (self.t_overall, self.t_detail, self.t_wc):
            ml.addWidget(t)
        exp = export_button(self.do_export)
        exp.setToolTip("Full report: summary, overall, per part (list and as shown), work centres")
        page_head(outer, "Cause Op Analysis", "Where rework comes from", mods, exp)

        self.bar = FilterBar(week_start_fn=lambda: ctx.db.week_start("cause"), part_multi=True,
                             with_machines=True,
                             machine_scope_fn=lambda: self.bar.machine_scope_for("cause"))
        self.bar.remember("cause")          # 2.1.1: last filters per account
        self.bar.changed.connect(self.schedule)
        self.bar.eng_grp_changed.connect(lambda: (self.bar.cascade("cause"), self.schedule()))
        outer.addWidget(self.bar)

        # v69 (CA1): the four totals as boxes, the time frame beside them
        self.m_parts = MetricBox("REJECTED PARTS (SELECTION)")
        self.m_hours = MetricBox("RW HOUR (SELECTION)")
        self.m_all_parts = MetricBox("REJECTED PARTS (ALL)")
        self.m_all_hours = MetricBox("RW HOUR (ALL)")
        self.when_lbl = label("", muted=True)
        mrow = QHBoxLayout()
        mrow.setSpacing(10)
        for m in (self.m_parts, self.m_hours, self.m_all_parts, self.m_all_hours):
            m.setMinimumWidth(150)
            mrow.addWidget(m)
        mrow.addWidget(self.when_lbl)
        mrow.addStretch(1)
        self.zoom = ZoomControl(lambda: [self.detail_t, self.overall_t, self.wc_t])
        mrow.addWidget(self.zoom)
        outer.addLayout(mrow)


        self.grid = ModuleGrid()
        outer.addWidget(self.grid)
        self.overall = ModuleCard("Overall cause op share", "", on_export=self.export_overall_view)
        self.detail = ModuleCard("Per part / per reject op", "RW hours", on_export=self.export_detail_view)
        self.wc = ModuleCard("By rework work centre", "", on_export=self.export_wc_view)
        # 2.7 (C1): the cause ops as a list (trend line + hours) and the op
        # picked read at its right: hours, share, weekly chart, where the
        # rework was done - the same totals as before, nothing new counted
        self.overall_t = OpList()
        self.overall_t.picked.connect(self.pick_op)
        self.sel_op = None
        # 2.7.5: the same list and charts by the CAUSE op or by the REJECT op
        by = ctx.prefs.get("cause_overall_by")
        self.op_by = Seg([("Cause op", "cause"), ("Reject op", "reject")],
                         by if by in ("cause", "reject") else "cause", slot=self.switch_by)
        self.op_by.setToolTip("Cause op: the operation that caused the rework\n"
                              "Reject op: the operation the rework was booked on")
        self.overall.add_extra(self.op_by)
        self.overall_box = QWidget()
        ob = QHBoxLayout(self.overall_box)
        ob.setContentsMargins(0, 0, 0, 0)
        ob.setSpacing(22)
        lw = QWidget()
        lw.setMinimumWidth(300)
        lw.setMaximumWidth(400)
        ll = QVBoxLayout(lw)
        ll.setContentsMargins(0, 0, 0, 0)
        ll.addWidget(self.overall_t.in_scroll())
        ll.addStretch(1)
        ob.addWidget(lw, 2)
        self.op_view = self.build_op_view()
        ob.addWidget(self.op_view, 5)
        self.wc_t = BarList(bold_pct=True)
        self.detail_t = DataTable()
        self.detail_t.tiles = True
        self.detail_t.fit_rows(14)
        self.detail_t.view.horizontalHeader().setStretchLastSection(False)
        for card, t in ((self.overall, self.overall_box), (self.detail, self.detail_t),
                        (self.wc, self.wc_t)):
            card.content_lay.addWidget(t)
            card.content_lay.addStretch(1)
        # v69 (CA1): overall | per part side by side with a handle between,
        # the work centre list under them; a closed module gives its room
        # to the others
        self.rows2 = []
        # 2.7 (C1): the overall list + its chart on the first row, per part
        # and the work centres beside each other under it (one stack: the
        # grid itself lays its modules side by side)
        self.stack = QWidget()
        stl = QVBoxLayout(self.stack)
        stl.setContentsMargins(0, 0, 0, 0)
        stl.setSpacing(14)
        for cards, ks in (((self.overall,), (1,)), ((self.detail, self.wc), (3, 2))):
            sp = Splitter(Qt.Horizontal)
            sp.setChildrenCollapsible(False)
            sp.setHandleWidth(10)
            for i, (c, k) in enumerate(zip(cards, ks)):
                sp.addWidget(c)
                sp.setStretchFactor(i, k)
                c.setMinimumWidth(320)
            # 2.7: the row needs room for each of its cards (the grid only
            # knew 320 px and the two cards were drawn over each other)
            self._fit_row(sp, cards)
            stl.addWidget(sp)
            self.rows2.append((sp, cards))
        stl.addStretch(1)
        self.overall.setMinimumWidth(640)        # the list and its chart
        self.grid.add(self.stack, wide=True)
        self.stack.show()
        for t, c in ((self.t_overall, self.overall), (self.t_detail, self.detail),
                     (self.t_wc, self.wc)):
            c.setVisible(t.isChecked())
        self.show_rows()
        self.grid.relayout()
        self.flags = ((self.t_overall, self.overall), (self.t_detail, self.detail),
                      (self.t_wc, self.wc))
        # 2.7.6: the page opens as this account left it
        self.memory = ViewMemory("cause", {
            "overall": self.t_overall, "detail": self.t_detail, "wc": self.t_wc,
            "by": self.op_by, "range": self.ov_range}, restored=self.view_restored)

    def view_restored(self):
        self.sel_op = None
        for t, c in self.flags:
            c.setVisible(t.isChecked() or c.detached)
        self.show_rows()
        self.grid.relayout()
        self.schedule()

    # ---------------------------------------------------------------
    def aggregates(self, records):
        if self._agg["key"] == id(records):
            return self._agg
        overall, by_reject, by_part, by_wc = {}, {}, {}, {}
        for r in records:
            hour = r["rw_hour"]
            unit = unit_key(r)
            ck = (r["cause_op"], r["cause_op_desc"])
            e = overall.setdefault(ck, {"hour": 0.0, "units": set()})
            e["hour"] += hour
            e["units"].add(unit)
            bucket = by_part.setdefault(r["part_no"], {})
            rk = (r["reject_op"], r["reject_op_desc"])
            e = by_reject.setdefault(rk, {"hour": 0.0, "units": set()})
            e["hour"] += hour
            e["units"].add(unit)
            rej = bucket.setdefault(rk, {"causes": {}, "hour": 0.0, "units": set()})
            rej["hour"] += hour
            rej["units"].add(unit)
            c = rej["causes"].setdefault(ck, {"hour": 0.0, "units": set()})
            c["hour"] += hour
            c["units"].add(unit)
            cls = r["comp"] or UNKNOWN
            w = by_wc.setdefault(cls, {"hour": 0.0, "units": set(), "codes": set()})
            w["hour"] += hour
            w["units"].add(unit)
            if r["wc_code"]:
                w["codes"].add(r["wc_code"])
        self._agg = {"key": id(records), "overall": overall, "reject": by_reject, "breakdown": by_part,
                     "workcenter": by_wc}
        return self._agg

    @staticmethod
    def _fit_row(sp, cards):
        """2.7: a row needs room for each of its shown cards (the grid only
        knew 320 px and two cards were drawn over each other)."""
        shown = [c for c in cards if not c.isHidden()] or list(cards[:1])
        sp.setMinimumWidth(sum(max(320, c.minimumWidth()) for c in shown) + (len(shown) - 1) * 10)

    def show_rows(self):
        for sp, cards in self.rows2:
            sp.setVisible(not all(c.isHidden() for c in cards))
            self._fit_row(sp, cards)
        self.stack.setMinimumWidth(max([sp.minimumWidth() for sp, _c in self.rows2
                                        if not sp.isHidden()] or [0]))

    def rebuild_panels(self):
        for t, c in self.flags:
            c.setVisible(t.isChecked() or c.detached)
        self.show_rows()
        self.grid.relayout()
        self.refresh()

    def on_show(self):
        if not self.built:
            self.built = True
            self.bar.set_choices(self.bar.eng, ctx.db.engineers())
            self.bar.refresh_years(ctx.db.rw_years())
            self.bar.cascade("cause")
            self.bar.start_week()
            self.timer.stop()
        self.refresh(force=True)

    def reload(self):
        if self.built:
            self.bar.set_choices(self.bar.eng, ctx.db.engineers())
            self.bar.refresh_years(ctx.db.rw_years())
            self.bar.cascade("cause")

    def schedule(self):
        if self.built:
            self.timer.start(220)

    def refresh(self, force=False):
        if not self.built:
            return
        if not force and not self.isVisible() and not any(c.detached for _t, c in self.flags):
            return
        self.timer.stop()
        ctx.busy(True, "Analysing cause operations...")
        try:
            self._refresh()
        except Exception as e:
            traceback.print_exc()
            ctx.status("Cause op error: %s" % e)
        finally:
            ctx.busy(False)

    def _refresh(self):
        if ctx.db.counts()["rw"] == 0:
            for t in (self.overall_t, self.detail_t, self.wc_t):
                t.clear()
            self.sel_op, self._op_tot = None, {}
            self.paint_op()
            return
        f = self.bar.analysis_filters("cause")
        self._flt = f
        res = run_analysis_cached(ctx.db, f)
        self.when_lbl.setText(f["time_label"])
        self.m_parts.set(res["part_count"])
        self.m_hours.set(fmt_hour(res["rw_hour"]))
        a_parts, a_hours = all_parts_totals(ctx.db, f)
        self.m_all_parts.set(a_parts)
        self.m_all_hours.set(fmt_hour(a_hours))
        agg = self.aggregates(res["records"])
        totals = agg["overall"]
        gh = sum(e["hour"] for e in totals.values())
        gp = res["part_count"]

        def share_rows(tot):
            return [[ck[0], ck[1], str(len(e["units"])),
                     "%.1f%%" % ((len(e["units"]) / gp * 100.0) if gp else 0.0),
                     fmt_hour(e["hour"]), "%.1f%%" % ((e["hour"] / gh * 100.0) if gh else 0.0)]
                    for ck, e in sorted(tot.items(), key=lambda kv: -kv[1]["hour"])]
        orows = share_rows(totals)
        self.last["reject"] = share_rows(agg["reject"])
        self.overall.title_lbl.setText("Overall %s op share" % self.op_by.get())
        self.when_lbl.setText(f["time_label"])
        self.overall.set_sub("%s h" % fmt_hour(gh))
        if self.t_overall.isChecked() or self.overall.detached:
            shown = agg["reject"] if self.op_by.get() == "reject" else totals
            top = sorted(shown.items(), key=lambda kv: -kv[1]["hour"])
            self.fill_op_list(top, gh, gp, res["records"])
        wrows = []
        for desc, e in sorted(agg["workcenter"].items(), key=lambda kv: -kv[1]["hour"]):
            wrows.append([desc, str(len(e["units"])),
                          "%.1f%%" % ((len(e["units"]) / gp * 100.0) if gp else 0.0),
                          fmt_hour(e["hour"]), "%.1f%%" % ((e["hour"] / gh * 100.0) if gh else 0.0)])
        self.last["workcenter"] = wrows
        if self.t_wc.isChecked() or self.wc.detached:
            items = []
            wsorted = sorted(agg["workcenter"].items(), key=lambda kv: -kv[1]["hour"])
            wmax = wsorted[0][1]["hour"] if wsorted else 1.0
            for desc, e in wsorted:
                frac = (e["hour"] / gh) if gh else 0.0
                items.append((desc, e["hour"] / wmax if wmax else 0.0, "%s parts · %s h · %.0f%%"
                              % (len(e["units"]), fmt_hour(e["hour"]), frac * 100),
                              ", ".join(sorted(e["codes"])),
                              heat_color(e["hour"] / wmax if wmax else 0.0)))
            self.wc_t.set_items(items)
        # detail rows (the Excel sheet keeps every cause behind each tile)
        by_part = agg["breakdown"]
        rows = []
        for part_no in sorted(by_part):
            for rk in sorted(by_part[part_no], key=lambda k: -by_part[part_no][k]["hour"]):
                rej = by_part[part_no][rk]
                causes = sorted(rej["causes"].items(), key=lambda kv: -kv[1]["hour"])
                for ck, c in causes:
                    pct = (c["hour"] / rej["hour"] * 100.0) if rej["hour"] else 0.0
                    rows.append([part_no, rk[0], rk[1], ck[0], ck[1], fmt_hour(c["hour"]),
                                 "%.1f%%" % pct])
                if len(causes) > 1:
                    rows.append([part_no, rk[0], rk[1], "", "TOTAL", fmt_hour(rej["hour"]), "100.0%"])
        self.last["detail"] = rows
        if self.t_detail.isChecked() or self.detail.detached:
            # part x reject op, RW hours in each tile; hover for the causes
            cols, drows, bgs, dbg, dfg, tips, plain, n_ops = self.matrix(by_part)
            self.detail_t.set_data(cols, drows, bgs, [False] * (len(drows) - 1) + [True],
                                   frozen=1, cell_bg=dbg,
                                   cell_fg=dfg, plain_cells=plain,
                                   align=["w"] + ["center"] * (len(cols) - 1), vertical_head=False)
            self.detail_t.cell_tip = tips
            self.detail.set_sub("RW hours · reject ops across, hover a tile for its causes"
                                + "  (%d ops)" % n_ops)
        self.zoom.apply_zoom()
        self.last["overall"] = orows
        self.last["filters"] = f

    # ---------------------------------------------------------------
    # 2.7 (C1): the cause op list and the op picked
    def build_op_view(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(8)
        self.ov_code = QLabel("")
        self.ov_desc = label("", muted=True)
        self.ov_desc.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        h1 = QHBoxLayout()
        h1.setSpacing(12)
        h1.addWidget(self.ov_code)
        h1.addWidget(self.ov_desc, 1)
        v.addLayout(h1)
        self.ov_hours = QLabel("")
        self.ov_share = QLabel("")
        h2 = QHBoxLayout()
        h2.setSpacing(12)
        h2.addWidget(self.ov_hours)
        h2.addWidget(self.ov_share, 1, Qt.AlignBottom)
        v.addLayout(h2)
        self.ov_range = Seg([("4W", "4"), ("3M", "13"), ("12W", "12"), ("1Y", "52"), ("All", "all")],
                            "4", slot=self.paint_op)
        self.ov_range.setToolTip("How many weeks the chart shows, up to the week the date filter "
                                 "ends in.\nThe date filter does not cut it; its own weeks are "
                                 "shaded. Every other filter applies.")
        h3 = QHBoxLayout()
        h3.setSpacing(12)
        h3.addWidget(self.ov_range)
        h3.addWidget(label("RW hours per week · the filtered weeks are shaded", muted=True))
        h3.addStretch(1)
        v.addLayout(h3)
        self.ov_chart = AreaChart(250)
        v.addWidget(self.ov_chart)
        self.ov_stats = {}
        st = QFrame()
        st.setObjectName("OvStats")
        sl = QHBoxLayout(st)
        sl.setContentsMargins(0, 10, 0, 10)
        for k in ("Parts", "Entries", "Avg per entry", "Share"):
            box = QVBoxLayout()
            box.setSpacing(2)
            cap = label(k, muted=True)
            val = QLabel("")
            box.addWidget(cap)
            box.addWidget(val)
            sl.addLayout(box, 1)
            self.ov_stats[k] = val
        self.ov_stats_frame = st
        v.addWidget(st)
        self.ov_where_lbl = QLabel("WHERE THE REWORK WAS DONE")
        v.addWidget(self.ov_where_lbl)
        self.ov_where = BarList(bold_pct=True)
        v.addWidget(self.ov_where)
        v.addStretch(1)
        self.paint_op_view()
        return w

    def paint_op_view(self):
        th = ctx.TH
        self.ov_code.setStyleSheet("font-size: 22pt; font-weight: 700; color: %s;" % th["text"])
        self.ov_desc.setStyleSheet("font-size: 14pt; color: %s;" % th["muted"])
        self.ov_hours.setStyleSheet("font-size: 28pt; font-weight: 700; color: %s;" % th["text"])
        self.ov_share.setStyleSheet("font-size: 12pt; font-weight: 600; color: %s; padding-bottom: 6px;"
                                    % th["danger"])
        for val in self.ov_stats.values():
            val.setStyleSheet("font-size: 12pt; font-weight: 600; color: %s;" % th["text"])
        self.ov_stats_frame.setStyleSheet(
            "QFrame#OvStats { border: none; border-top: 1px solid %s; border-bottom: 1px solid %s; }"
            % (th["border"], th["border"]))
        self.ov_where_lbl.setStyleSheet("color: %s; font-size: 8.5pt; font-weight: 600; "
                                        "letter-spacing: .5px; padding-top: 6px;" % th["muted"])

    def op_of(self, r):
        """The operation a record is listed under: cause or reject."""
        k = self.op_by.get()
        return r[k + "_op"], r[k + "_op_desc"]

    def switch_by(self):
        ctx.prefs["cause_overall_by"] = self.op_by.get()
        try:
            save_prefs(ctx.prefs)
        except Exception:
            pass
        self.sel_op = None                 # the other list starts at its biggest
        self.refresh(force=True)

    def fill_op_list(self, top, gh, gp, records):
        """top: [(ck, {hour, units})] biggest first - every one of them
        (2.7.6: it was the 12 biggest and an 'Other' line)."""
        by_ck, past = {}, {}
        for r in records:
            by_ck.setdefault(self.op_of(r), []).append(r)
        # 2.7.1: the trend lines run over 12 weeks whatever the date filter
        hist = rework_history(self.bar, self._flt, 12)
        for r in hist["records"]:
            past.setdefault(self.op_of(r), []).append(r)
        self._end_wk = hist["end"]
        self._op_recs, self._op_tot, self._gh, self._gp = by_ck, dict(top), gh, gp
        top_h = top[0][1]["hour"] if top else 1.0
        items = []
        for ck, e in top:
            frac = (e["hour"] / gh) if gh else 0.0
            trend = [v for _l, v in weekly_series(past.get(ck, []), 12, end=self._end_wk)]
            items.append((ck, "op %s" % ck[0], str(ck[1] or ""), "%s h" % fmt_hour(e["hour"]),
                          heat_color(e["hour"] / top_h if top_h else 0.0), trend,
                          "%s h · %.0f%% of rework · %s parts (%.1f%% of parts)"
                          % (fmt_hour(e["hour"]), frac * 100, len(e["units"]),
                             (len(e["units"]) / gp * 100.0) if gp else 0.0)))
        self.overall_t.set_items(items, self.sel_op)
        self.sel_op = self.overall_t.sel
        self.paint_op()

    def pick_op(self, ck):
        self.sel_op = ck
        self.paint_op()

    def paint_op(self):
        ck = self.sel_op
        e = getattr(self, "_op_tot", {}).get(ck) if ck is not None else None
        if e is None:
            self.ov_code.setText("")
            self.ov_code.setMinimumWidth(0)
            self.ov_desc.setText("No rework in this selection")
            self.ov_hours.setText("")
            self.ov_share.setText("")
            self.ov_chart.set_series([])
            for val in self.ov_stats.values():
                val.setText("-")
            self.ov_where.set_items([])
            return
        recs = self._op_recs.get(ck, [])
        gh = self._gh
        self.ov_code.setText("op %s" % ck[0])
        self.ov_code.ensurePolished()      # its own big font first: the number was cut off
        self.ov_code.setMinimumWidth(0)
        self.ov_code.setMinimumWidth(self.ov_code.sizeHint().width() + 4)
        self.ov_desc.setText(str(ck[1] or ""))
        self.ov_hours.setText("%s h" % fmt_hour(e["hour"]))
        share = (e["hour"] / gh * 100.0) if gh else 0.0
        self.ov_share.setText("%.0f%% of all rework" % share)
        rng = self.ov_range.get()
        n = None if rng == "all" else int(rng)
        mx = max(v["hour"] for v in self._op_tot.values())
        col = heat_color(e["hour"] / mx if mx else 0.0)
        hist = rework_history(self.bar, self._flt, n)
        series = weekly_series([r for r in hist["records"]
                                if self.op_of(r) == ck], n, end=hist["end"])
        self.ov_chart.set_series(series, color=mix(col, "#FFFFFF", 0.25),
                                 mark=history_mark(hist, len(series)))
        self.ov_stats["Parts"].setText(str(len(e["units"])))
        self.ov_stats["Entries"].setText(str(len(recs)))
        self.ov_stats["Avg per entry"].setText(("%s h" % fmt_num(e["hour"] / len(recs))) if recs else "-")
        self.ov_stats["Share"].setText("%.0f%%" % share)
        where = {}
        for r in recs:
            where[r["comp"] or UNKNOWN] = where.get(r["comp"] or UNKNOWN, 0.0) + r["rw_hour"]
        ws = sorted(where.items(), key=lambda kv: -kv[1])
        wmax = ws[0][1] if ws else 1.0
        self.ov_where.set_items([(k, h / wmax if wmax else 0.0, "%s h" % fmt_hour(h), "", col)
                                 for k, h in ws])

    def matrix(self, by_part):
        """The PER PART tiles: part x reject op, RW hours in each tile (every
        op; 2.7.6 - it was the 24 biggest), heat colours, a TOTAL row - for the screen and for
        Excel alike."""
        ops = {}
        for part_no, rejs in by_part.items():
            for rk, rej in rejs.items():
                ops[rk[0]] = ops.get(rk[0], 0.0) + rej["hour"]
        op_list = sorted(ops, key=lambda o: (len(str(o)), str(o)))
        cols = [("PART", 120)] + [(str(o), 52) for o in op_list]
        drows, dbg, dfg, tips, plain = [], {}, {}, {}, set()
        hmax = max([rej["hour"] for rejs in by_part.values() for rej in rejs.values()] or [1.0])
        for ri, part_no in enumerate(sorted(by_part)):
            line = [part_no]
            cells = {rk[0]: (rk, rej) for rk, rej in by_part[part_no].items()}
            for ci, o in enumerate(op_list, start=1):
                if o in cells:
                    rk, rej = cells[o]
                    line.append(fmt_hour(rej["hour"]))
                    dbg[(ri, ci)] = heat_color(rej["hour"] / hmax if hmax else 0)
                    dfg[(ri, ci)] = "#FFFFFF"
                    causes = sorted(rej["causes"].items(), key=lambda kv: -kv[1]["hour"])
                    tips[(ri, ci)] = "%s  ·  reject op %s %s\n" % (part_no, rk[0], rk[1]) + "\n".join(
                        "cause %s %s: %s h (%.0f%%)" % (ck[0], ck[1], fmt_hour(c["hour"]),
                                                      (c["hour"] / rej["hour"] * 100.0)
                                                      if rej["hour"] else 0.0)
                        for ck, c in causes[:30]) + (
                        "\n+ %d more (all in the Excel report)" % (len(causes) - 30)
                        if len(causes) > 30 else "")
                else:
                    line.append("")
                    plain.add((ri, ci))
            drows.append(line)
        # v69 (CA1): a TOTAL row - each reject op over all parts
        drows.append(["TOTAL"] + [fmt_hour(sum(by_part[pn][rk]["hour"] for pn in by_part
                                               for rk in by_part[pn] if rk[0] == o))
                                  for o in op_list])
        bgs = ["a"] * (len(drows) - 1) + ["sub"]
        return cols, drows, bgs, dbg, dfg, tips, plain, len(ops)

    # ---- 2.7: Excel, as shown ----
    def _note(self):
        f = self.last["filters"] or {}
        who = part_tag(f.get("part_no", ALL)) if f.get("part_no", ALL) != ALL else (
            f.get("part_group", ALL) if f.get("part_group", ALL) != ALL else f.get("engineer", ALL))
        return "%s  |  %s  |  rejected parts %s  |  RW hour %s" % (
            "All parts" if who == ALL else who, f.get("time_label") or "all time", self.m_parts.val.text(), self.m_hours.val.text())

    @staticmethod
    def _spec(title, note, cols, rows, bgs=None, bolds=None, cell_bg=None, numeric=()):
        return dict(title=title, note=note, footer="", columns=[c[0] for c in cols],
                    widths=[c[1] for c in cols], rows=rows, row_bg=bgs or [], row_bold=bolds or [],
                    groups=[], merge_cols=[], cell_span={}, cell_bg=cell_bg or {}, plain=set(),
                    numeric=list(numeric))

    def overall_spec(self, by=None):
        by = by or self.op_by.get()
        rows = self.last["reject" if by == "reject" else "overall"]
        if not rows:
            return None
        hmax = max([float(r[4]) for r in rows] or [1.0]) or 1.0
        cbg = {(i, 4): heat_color(float(r[4]) / hmax) for i, r in enumerate(rows)}
        return self._spec("CAUSE OP - OVERALL %s OP SHARE" % by.upper(), self._note(),
                          REJECT_COLS if by == "reject" else OVERALL_COLS, rows,
                          ["a" if i % 2 == 0 else "b" for i in range(len(rows))], cell_bg=cbg)

    def detail_spec(self):
        agg = self._agg
        if not agg.get("breakdown"):
            return None
        cols, drows, bgs, dbg, _fg, _tips, plain, _n = self.matrix(agg["breakdown"])
        sp = self._spec("CAUSE OP - PER PART / PER REJECT OP (RW hours, reject ops across)",
                        self._note(), cols, drows, bgs, [False] * (len(drows) - 1) + [True],
                        cell_bg=dbg, numeric=range(1, len(cols)))
        return sp

    def wc_spec(self):
        rows = self.last["workcenter"]
        if not rows:
            return None
        hmax = max([float(r[3]) for r in rows] or [1.0]) or 1.0
        cbg = {(i, 3): heat_color(float(r[3]) / hmax) for i, r in enumerate(rows)}
        return self._spec("CAUSE OP - BY REWORK WORK CENTRE", self._note(), WORKCENTER_COLS, rows,
                          ["a" if i % 2 == 0 else "b" for i in range(len(rows))], cell_bg=cbg)

    def _tag(self):
        f = self.last["filters"] or {}
        return str(part_tag(f.get("part_no", ALL)) if f.get("part_no", ALL) != ALL else (
            f.get("part_group", ALL) if f.get("part_group", ALL) != ALL else f.get("engineer", ALL)))

    def _export_one(self, name, sheet, fn):
        if not self.last["filters"]:
            QMessageBox.warning(self, "Nothing to export", "Open the page first.")
            return
        export_view_dialog(self, "Cause_Op_%s_%s" % (name, self._tag()), lambda: [(sheet, fn())])

    def export_overall_view(self):
        by = self.op_by.get()
        self._export_one("Overall_%s" % by, "OVERALL %s SHARE" % by.upper(), self.overall_spec)

    def export_detail_view(self):
        self._export_one("Per_part", "PER PART AS SHOWN", self.detail_spec)

    def export_wc_view(self):
        self._export_one("Work_centre", "BY REWORK WORKCENTER", self.wc_spec)

    def do_export(self):
        f = self.last["filters"]
        if not f:
            QMessageBox.warning(self, "Nothing to export", "Open the page first.")
            return
        tag = part_tag(f["part_no"]) if f["part_no"] != ALL else (
            f["part_group"] if f["part_group"] != ALL else f["engineer"])
        path, _x = QFileDialog.getSaveFileName(
            self, "Export", "Cause_Op_%s.xlsx" % re.sub(r"[^A-Za-z0-9]+", "_", str(tag))[:32],
            "Excel (*.xlsx)")
        if not path:
            return
        a_parts, a_hours = all_parts_totals(ctx.db, f)
        header = [("Engineer", f["engineer"]), ("Part group", f["part_group"]),
                  ("Part number", part_tag(f["part_no"])), ("Time frame", f["time_label"]),
                  ("Rejected parts (selection)", self.m_parts.val.text()),
                  ("Total RW hour (selection)", self.m_hours.val.text()),
                  ("Rejected parts (all parts)", a_parts),
                  ("Total RW hour (all parts)", fmt_hour(a_hours)),
                  ("Created", datetime.datetime.now().strftime("%d.%m.%Y %H:%M"))]
        try:
            export_cause_to_excel(path, header, [c[0] for c in OVERALL_COLS], self.last["overall"],
                                  [c[0] for c in CAUSE_COLS], self.last["detail"],
                                  [c[0] for c in WORKCENTER_COLS], self.last["workcenter"])
            # 2.7: the PER PART tiles as they are shown, after the report's sheets
            ds = self.detail_spec()
            if ds and ds.get("rows"):
                export_tables(path, [("PER PART AS SHOWN", ds)], append=True)
            # 2.7.5: the overall share by reject op as well, whichever is on screen
            rs = self.overall_spec("reject")
            if rs:
                export_tables(path, [("OVERALL REJECT SHARE", rs)], append=True)
        except Exception as e:
            QMessageBox.critical(self, "Export failed", "%s\n\n%s" % (e, traceback.format_exc()))
            return
        ctx.status("Exported: " + path)

    def refresh_theme(self):
        self.paint_op_view()
        for m in (self.m_parts, self.m_hours, self.m_all_parts, self.m_all_hours):
            m.paint()
        if self.built:
            self.refresh(force=True)
