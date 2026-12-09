# -*- coding: utf-8 -*-
"""FORECAST > TOOL NEED (2.5.0).

A second view on the Forecast page: parts reaching the operations you pick,
day by day (the same simulation the Load view runs), and from the tool
table how many tools that means.  See wip_core.forecast_tool_need for the
arithmetic; this file is only the screen:

    ToolNeedView      the two modules (PARTS COMING, TOOLS NEEDED)
    TargetDialog      which operations of which parts are counted
    ToolTableDialog   the shared tool table (part, operation, tool, per part)
"""

import datetime
import json
import math

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QDialog, QLineEdit, QTreeWidget,
                               QTreeWidgetItem, QTableWidget, QTableWidgetItem,
                               QHeaderView, QMessageBox, QFileDialog,
                               QAbstractItemView)

from wip_core import (apply_tools, forecast_tool_need, iso_year_week, norm_text,
                      route_step, set_tool_table, this_week_days, tool_table,
                      tool_table_export, tool_table_import, tool_week_columns,
                      week_offset, is_working_day, _step_order)
from qt_widgets import (ctx, ModuleCard, DataTable, Toggle, Seg, MultiSelect, NoWheelCombo,
                        ShortDecimalSpin, label, button, hbox)

PREF_KEY = "forecast_tool"


def fmt_count(v):
    return "" if not v else "%d" % v


def fmt_need(v):
    """Tools are often a fraction per part: 2 decimals at most, no trailing
    zeros (0.25, 1.5, 3)."""
    if not v or abs(v) < 1e-9:
        return ""
    return ("%.2f" % v).rstrip("0").rstrip(".")


def real_parts(keys):
    """Part keys as the tool view uses them: a merged part (Forecast page
    with MERGED PARTS on) stands for its members - tools are per part
    number."""
    if keys is None:
        return None
    out = set()
    for k in keys:
        g = ctx.db.merge_group(k)
        if g is not None:
            out.update(g["members"])
        else:
            out.add(k)
    return out


# =====================================================================
#  which operations are counted
# =====================================================================
class TargetDialog(QDialog):
    """Parts with their route steps under them; tick the steps to count."""

    def __init__(self, parent, parts, selected, on_apply):
        super().__init__(parent)
        self.setWindowTitle("Operations to count")
        self.resize(720, 640)
        lay = QVBoxLayout(self)
        tip = label("Tick the operations whose parts you want counted.  Typing in Find "
                    "narrows the list (part, operation, description or machine group); "
                    "'Select all shown' then ticks what is left.", muted=True)
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find")
        lay.addWidget(self.find)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Part / operation", "Description", "Machine group", "Std h"])
        self.tree.setRootIsDecorated(True)
        self.tree.setUniformRowHeights(True)
        hh = self.tree.header()
        hh.setSectionResizeMode(0, QHeaderView.Interactive)
        hh.resizeSection(0, 190)
        hh.resizeSection(1, 260)
        hh.resizeSection(2, 130)
        self._quiet = False
        for pk, disp in parts:
            top = QTreeWidgetItem([disp, "", "", ""])
            top.setData(0, Qt.UserRole, None)
            top.setFlags(top.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
            for col in ctx.db.wf_traveler_for(pk) or []:
                st = route_step(col)
                it = QTreeWidgetItem([str(col.get("label") or st), col.get("desc") or "",
                                      col.get("wc_group") or "",
                                      ("%g" % col["std_hour"]) if col.get("std_hour") else ""])
                it.setData(0, Qt.UserRole, (pk, st))
                it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
                it.setCheckState(0, Qt.Checked if st in selected.get(pk, ()) else Qt.Unchecked)
                top.addChild(it)
            if top.childCount():
                self.tree.addTopLevelItem(top)
                top.setExpanded(any(top.child(i).checkState(0) == Qt.Checked
                                    for i in range(top.childCount())))
        lay.addWidget(self.tree, 1)
        self.find.textChanged.connect(self._filter)
        lay.addWidget(hbox(button("Select all shown", slot=lambda: self._all(True)),
                           button("Clear shown", slot=lambda: self._all(False)), None,
                           button("Cancel", slot=self.reject),
                           button("Apply", primary=True, slot=self._ok)))
        self.on_apply = on_apply

    def _items(self):
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            for j in range(top.childCount()):
                yield top, top.child(j)

    def _filter(self, txt):
        t = (txt or "").strip().lower()
        shown = {}
        for top, it in self._items():
            hay = " ".join([top.text(0)] + [it.text(c) for c in range(4)]).lower()
            hide = bool(t) and t not in hay
            it.setHidden(hide)
            shown[id(top)] = shown.get(id(top), False) or not hide
        for i in range(self.tree.topLevelItemCount()):
            top = self.tree.topLevelItem(i)
            top.setHidden(not shown.get(id(top), False))
            if t and shown.get(id(top)):
                top.setExpanded(True)

    def _all(self, on):
        for top, it in self._items():
            if not it.isHidden() and not top.isHidden():
                it.setCheckState(0, Qt.Checked if on else Qt.Unchecked)

    def picked(self):
        out = {}
        for _top, it in self._items():
            if it.checkState(0) == Qt.Checked:
                pk, st = it.data(0, Qt.UserRole)
                out.setdefault(pk, []).append(st)
        return out

    def _ok(self):
        self.on_apply(self.picked())
        self.accept()


# =====================================================================
#  the shared tool table
# =====================================================================
class ToolTableDialog(QDialog):
    """PART | OPERATION | TOOL | PER PART - one line per tool use."""
    COLS = ["Part", "Operation", "Tool", "Per part"]

    def __init__(self, parent, targets, on_saved):
        super().__init__(parent)
        self.setWindowTitle("Tool table (shared)")
        self.resize(820, 600)
        self.on_saved = on_saved
        self.targets = targets
        self.parts = list(ctx.db.wf_parts(False))
        self.names = dict(self.parts)
        self._routes = {}
        lay = QVBoxLayout(self)
        tip = label("How many of a tool ONE part uses on an operation - a fraction is fine "
                    "(0.25 = one tool every 4 parts).  The table is shared: everybody sees "
                    "the same one.", muted=True)
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Find")
        self.find.textChanged.connect(self._filter)
        lay.addWidget(self.find)
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.Interactive)
        hh.resizeSection(0, 190)
        hh.resizeSection(1, 220)
        hh.setSectionResizeMode(2, QHeaderView.Stretch)
        hh.resizeSection(3, 120)
        self.table.verticalHeader().setVisible(False)
        lay.addWidget(self.table, 1)
        for r in tool_table(ctx.db):
            self.add_row(r)
        ro = bool(getattr(ctx.db, "read_only", False))
        self.save_btn = button("Save", primary=True, slot=self.save)
        self.save_btn.setEnabled(not ro)
        lay.addWidget(hbox(button("Add line", slot=lambda: self.add_row()),
                           button("Add lines for my operations", slot=self.add_for_targets,
                                  tip="One empty line for each counted operation that has no "
                                      "tool yet"),
                           button("Delete selected", slot=self.delete_rows), None,
                           button("Import Excel...", slot=self.do_import),
                           button("Export / template...", slot=self.do_export)))
        foot = [None, button("Cancel", slot=self.reject), self.save_btn]
        if ro:
            foot.insert(0, label("Read-only copy: the table cannot be saved here.", muted=True))
        lay.addWidget(hbox(*foot))

    # ---- rows ----
    def steps_of(self, pk):
        if pk not in self._routes:
            self._routes[pk] = [(route_step(c), "%s   %s" % (c.get("label") or route_step(c),
                                                           c.get("desc") or ""))
                                for c in ctx.db.wf_traveler_for(pk) or []]
        return self._routes[pk]

    def add_row(self, r=None):
        r = r or {}
        i = self.table.rowCount()
        self.table.insertRow(i)
        pc = NoWheelCombo()
        pc.setEditable(False)
        pc.addItem("", "")
        for pk, disp in self.parts:
            pc.addItem(disp, pk)
        sc = NoWheelCombo()
        tool = QTableWidgetItem(r.get("tool") or "")
        per = ShortDecimalSpin()                # "0.25" and "0,25" both mean a quarter
        per.setDecimals(4)
        per.setRange(0.0, 9999.0)
        per.setMinimum(0.0)
        per.setSingleStep(0.25)
        per.setValue(float(r.get("per_part") or 1.0))
        per.wheelEvent = lambda ev: ev.ignore()
        self.table.setCellWidget(i, 0, pc)
        self.table.setCellWidget(i, 1, sc)
        self.table.setItem(i, 2, tool)
        self.table.setCellWidget(i, 3, per)

        def fill_steps(_i=None, want=None):
            pk = pc.currentData() or ""
            keep = want if want is not None else sc.currentData()
            sc.blockSignals(True)
            sc.clear()
            sc.addItem("", "")
            for st, txt in self.steps_of(pk) if pk else []:
                sc.addItem(txt, st)
            k = sc.findData(keep) if keep else -1
            if keep and k < 0:
                # a step no longer on the route: kept, marked
                sc.addItem("%s   (not on the route)" % keep, keep)
                k = sc.count() - 1
            sc.setCurrentIndex(max(0, k))
            sc.blockSignals(False)
        pk = norm_text(r.get("part") or "")
        k = pc.findData(pk) if pk else 0
        if pk and k < 0:
            pc.addItem("%s   (no route)" % pk, pk)
            k = pc.count() - 1
        pc.setCurrentIndex(max(0, k))
        fill_steps(want=r.get("step") or "")
        pc.currentIndexChanged.connect(lambda _i: fill_steps())
        return i

    def add_for_targets(self):
        # every line counts, a line with no tool yet too - or a second
        # press adds the same empty lines again
        have = {(self.table.cellWidget(i, 0).currentData() or "",
                 self.table.cellWidget(i, 1).currentData() or "")
                for i in range(self.table.rowCount())}
        n = 0
        for pk, steps in sorted(self.targets.items()):
            for st in sorted(steps, key=_step_order):
                if (pk, st) not in have:
                    self.add_row({"part": pk, "step": st, "per_part": 1.0})
                    n += 1
        if not n:
            QMessageBox.information(self, "Tool table",
                                    "Every counted operation already has a line.")

    def delete_rows(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            self.table.removeRow(r)

    def _filter(self, txt):
        t = (txt or "").strip().lower()
        for i in range(self.table.rowCount()):
            hay = " ".join([self.table.cellWidget(i, 0).currentText(),
                            self.table.cellWidget(i, 1).currentText(),
                            (self.table.item(i, 2) or QTableWidgetItem("")).text()]).lower()
            self.table.setRowHidden(i, bool(t) and t not in hay)

    def read_rows(self, strict=True):
        out, bad = [], []
        for i in range(self.table.rowCount()):
            pk = self.table.cellWidget(i, 0).currentData() or ""
            st = self.table.cellWidget(i, 1).currentData() or ""
            tool = ((self.table.item(i, 2) or QTableWidgetItem("")).text() or "").strip()
            per = self.table.cellWidget(i, 3).value()
            if not pk and not st and not tool:
                continue
            if not pk or not st or not tool or per <= 0:
                bad.append(i + 1)
                continue
            out.append({"part": pk, "step": st, "tool": tool, "per_part": per})
        if strict:
            return out, bad
        return out

    # ---- files ----
    def do_import(self):
        path, _x = QFileDialog.getOpenFileName(self, "Import tool table", "",
                                               "Excel (*.xlsx *.xlsm)")
        if not path:
            return
        try:
            rows, problems = tool_table_import(path)
        except Exception as e:
            QMessageBox.critical(self, "Import failed", str(e))
            return
        if not rows:
            QMessageBox.warning(self, "Import", "\n".join(problems[:15]) or
                                "No lines found.")
            return
        msg = "%d line(s) read.  They REPLACE the lines in this window (nothing is saved " \
              "until you press Save)." % len(rows)
        if problems:
            msg += "\n\nSkipped:\n" + "\n".join(problems[:15])
            if len(problems) > 15:
                msg += "\n... and %d more" % (len(problems) - 15)
        if QMessageBox.question(self, "Import", msg + "\n\nGo on?") != QMessageBox.Yes:
            return
        self.table.setRowCount(0)
        for r in rows:
            self.add_row(r)

    def do_export(self):
        rows, bad = self.read_rows()
        path, _x = QFileDialog.getSaveFileName(
            self, "Export tool table", "Tool_table_%s.xlsx" % datetime.date.today().isoformat(),
            "Excel (*.xlsx)")
        if not path:
            return
        try:
            tool_table_export(path, rows, self.names)
        except Exception as e:
            QMessageBox.critical(self, "Export failed", str(e))
            return
        ctx.status("Exported: " + path)

    def save(self):
        rows, bad = self.read_rows()
        if bad:
            QMessageBox.warning(self, "Tool table",
                                "Line(s) %s are not complete: each line needs a part, an "
                                "operation, a tool and a PER PART above 0."
                                % ", ".join(str(b) for b in bad[:12]))
            return
        try:
            saved = set_tool_table(ctx.db, rows)
        except Exception as e:
            QMessageBox.warning(self, "Tool table", "Could not save: %s" % e)
            return
        self.on_saved(saved)
        self.accept()


# =====================================================================
#  the view
# =====================================================================
class ToolNeedView(QWidget):
    """PARTS COMING and TOOLS NEEDED, under the Forecast page's filters."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.result = None
        self.key = None
        self.tools = None
        self.st = {"targets": {}, "groups": [], "freeze": False, "rows": "target",
                   "trows": "tool"}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(14)

        # ---- PARTS COMING ----
        self.pc = ModuleCard("Parts coming", "per day", on_export=page.do_export)
        self.pc.fold_btn.hide()
        self.ops_btn = button("Operations: none", primary=True, slot=self.pick_targets)
        self.grp_btn = button("Machine groups: ALL", slot=self.pick_groups)
        self.t_freeze = Toggle("Only past previous op", checked=False, slot=self.on_freeze)
        self.t_freeze.setToolTip(
            "Only parts past the previous operation move.\n"
            "On: a serial that has not yet finished the operation just before the part's "
            "first chosen operation stands still (it is left out).  Serials already at the "
            "chosen operation, or past it, move as usual.")
        self.rows_sel = Seg([("Part · op", "target"), ("Machine group", "group")], "target")
        self.rows_sel.changed.connect(lambda v: self.set_pref("rows", v, redraw=True))
        for w in (self.rows_sel, self.t_freeze, self.grp_btn, self.ops_btn):
            self.pc.add_extra(w)
        self.ptable = DataTable()
        self.ptable.fit_rows(18)
        self.pc.content_lay.addWidget(self.ptable)
        self.pnote = label("", muted=True)
        self.pnote.setWordWrap(True)
        self.pnote.setContentsMargins(0, 6, 0, 0)
        self.pc.content_lay.addWidget(self.pnote)
        lay.addWidget(self.pc)

        # ---- TOOLS NEEDED ----
        self.tc = ModuleCard("Tools needed", "parts × per part", on_export=page.do_export)
        self.tc.fold_btn.hide()
        self.trows_sel = Seg([("Tool", "tool"), ("Tool · part · op", "use")], "tool")
        self.trows_sel.changed.connect(lambda v: self.set_pref("trows", v, redraw=True))
        self.tc.add_extra(self.trows_sel)
        self.tc.add_extra(button("Tool table...", primary=True, slot=self.edit_tools))
        self.ttable = DataTable()
        self.ttable.fit_rows(18)
        self.tc.content_lay.addWidget(self.ttable)
        self.tnote = label("", muted=True)
        self.tnote.setWordWrap(True)
        self.tnote.setContentsMargins(0, 6, 0, 0)
        self.tc.content_lay.addWidget(self.tnote)
        lay.addWidget(self.tc)
        lay.addStretch(1)

    # ---- what this account chose last time ----
    def load_prefs(self):
        user = ctx.username()
        try:
            s = ctx.db.user_pref(user).get(PREF_KEY) if user else None
        except Exception:
            s = None
        if isinstance(s, dict):
            t = s.get("targets")
            if isinstance(t, dict):
                self.st["targets"] = {norm_text(k): [str(x) for x in v]
                                      for k, v in t.items() if isinstance(v, list) and v}
            if isinstance(s.get("groups"), list):
                self.st["groups"] = [norm_text(g) for g in s["groups"] if g]
            self.st["freeze"] = bool(s.get("freeze"))
            if s.get("rows") in ("target", "group"):
                self.st["rows"] = s["rows"]
            if s.get("trows") in ("tool", "use"):
                self.st["trows"] = s["trows"]
            if s.get("view") in ("load", "tool"):
                self.st["view"] = s["view"]
        self.t_freeze.blockSignals(True)
        self.t_freeze.setChecked(self.st["freeze"])
        self.t_freeze.blockSignals(False)
        self.rows_sel.set(self.st["rows"])
        self.trows_sel.set(self.st["trows"])
        self.paint_buttons()
        return self.st.get("view")

    def save_prefs(self):
        user = ctx.username()
        if not user or ctx.db is None:
            return
        try:
            ctx.db.set_user_pref(user, PREF_KEY, {
                "targets": {k: list(v) for k, v in self.st["targets"].items()},
                "groups": list(self.st["groups"]), "freeze": self.st["freeze"],
                "rows": self.st["rows"], "trows": self.st["trows"],
                "view": self.st.get("view", "load")})
        except Exception:
            pass

    def set_pref(self, k, v, redraw=False, recalc=False):
        self.st[k] = v
        self.save_prefs()
        if recalc:
            self.refresh()
        elif redraw:
            self.draw()

    # ---- the choices ----
    def scope_parts(self):
        """[(part key, name)] the pickers offer: the parts the filters leave
        (real part numbers, merged ones taken apart)."""
        chosen = real_parts(self.page.chosen_parts())
        return [(pk, d) for pk, d in ctx.db.wf_parts(False)
                if chosen is None or pk in chosen]

    def live_targets(self):
        """The ticked operations of the parts the filters leave."""
        ok = {pk for pk, _d in self.scope_parts()}
        return {pk: set(st) for pk, st in self.st["targets"].items() if pk in ok and st}

    def paint_buttons(self):
        n = sum(len(v) for v in self.live_targets().values()) if ctx.db is not None else 0
        hidden = sum(len(v) for v in self.st["targets"].values()) - n
        txt = "Operations: %d" % n if n else "Operations: none"
        if hidden > 0:
            txt += "  (+%d filtered out)" % hidden
        self.ops_btn.setText(txt)
        g = self.st["groups"]
        self.grp_btn.setText("Machine groups: ALL" if not g else "Machine groups: %d" % len(g))

    def pick_targets(self):
        parts = self.scope_parts()
        if not parts:
            QMessageBox.information(self, "Operations", "No parts with a route under these "
                                    "filters.")
            return

        def apply(sel):
            # ticks of parts outside the filters are kept as they were
            shown = {pk for pk, _d in parts}
            keep = {pk: v for pk, v in self.st["targets"].items() if pk not in shown}
            keep.update({pk: sorted(v, key=_step_order) for pk, v in sel.items() if v})
            self.st["targets"] = keep
            self.save_prefs()
            self.paint_buttons()
            self.refresh()
        TargetDialog(self, parts, self.st["targets"], apply).exec()

    def pick_groups(self):
        groups = set()
        for pk, _d in self.scope_parts():
            for c in ctx.db.wf_traveler_for(pk) or []:
                g = norm_text(c.get("wc_group") or "")
                if g:
                    groups.add(g)
        if not groups:
            QMessageBox.information(self, "Machine groups", "No machine groups on these routes.")
            return

        def apply(sel):
            self.st["groups"] = sorted(sel)
            self.save_prefs()
            self.paint_buttons()
            self.refresh()
        MultiSelect(self, "MACHINE GROUPS", [(g, "") for g in sorted(groups)],
                    self.st["groups"], apply).exec()

    def on_freeze(self):
        self.set_pref("freeze", self.t_freeze.isChecked(), recalc=True)

    def edit_tools(self):
        def saved(rows):
            self.tools = rows
            if self.result is not None:
                apply_tools(self.result, rows)
            self.draw()
        ToolTableDialog(self, self.live_targets(), saved).exec()

    # ---- numbers ----
    def calc_key(self):
        base = self.page.calc_key()
        return (base, json.dumps({k: sorted(v) for k, v in self.live_targets().items()},
                                 sort_keys=True),
                tuple(self.st["groups"]), self.st["freeze"])

    def refresh(self):
        if not self.page.built:
            return
        self.paint_buttons()
        targets = self.live_targets()
        if not targets:
            self.result, self.key = None, None
            self.draw()
            return
        key = self.calc_key()
        tools = tool_table(ctx.db)
        if self.key == key and self.result is not None:
            if tools != self.tools:
                self.tools = tools
                apply_tools(self.result, tools)
            self.draw()
            return
        sim, _shown = self.page.scope()
        ctx.busy(True, "Counting parts and tools...")
        try:
            today = datetime.date.today()
            n = self.page.days.value()
            self.tools = tools
            self.result = forecast_tool_need(
                ctx.db, today, today + datetime.timedelta(days=n - 1), targets,
                part_keys=real_parts(sim), exclude_sold=self.page.bar.wip.isChecked(),
                analyzer=ctx.wf_an, mode=self.page.mode.get(), source=self.page.source.get(),
                groups=self.st["groups"] or None, serial_keys=self.page.only_serials(),
                exclude_serial_keys=self.page.excluded_serials(),
                max_wait_days=self.page.bar.wait_days(), freeze=self.st["freeze"], tools=tools)
            self.key = key
            self.draw()
        finally:
            ctx.busy(False)

    # ---- tables ----
    def columns(self, days):
        """[(kind, value)] - a day, or a week total after each factory week."""
        return tool_week_columns(days, ctx.db.week_start("forecast"))

    def head(self, kind, v):
        off = week_offset(ctx.db.week_start("forecast"))
        if kind == "day":
            return "%s\nFW%d" % (v.strftime("%d.%m %a"), iso_year_week(v, off)[1])
        return "FW%d\nWEEK" % v[1]

    def series_cells(self, per_day, cols, fmt):
        out = []
        for kind, v in cols:
            if kind == "day":
                out.append(fmt(per_day.get(v, 0)))
            else:
                out.append(fmt(sum(per_day.get(d, 0) for d in v[2])))
        return out

    def shade(self, cols, first, nrows, cbg):
        week_bg = ctx.TH["sel_row"]
        off_bg = ctx.TH["head_cell"]
        for ci, (kind, v) in enumerate(cols, start=first):
            for r in range(nrows):
                if kind == "week":
                    cbg[(r, ci)] = week_bg
                elif not is_working_day(v):
                    cbg.setdefault((r, ci), off_bg)

    def draw(self):
        self.paint_buttons()
        res = self.result
        if not self.live_targets():
            self.ptable.clear()
            self.ttable.clear()
            self.pnote.setText("Pick the operations to count: OPERATIONS above.  The parts "
                               "reaching them are counted day by day with the same simulation "
                               "as the Load view (Forecast settings: how far ahead, how, "
                               "capacity).")
            self.tnote.setText("")
            return
        if res is None:
            return
        days = res["days"]
        week = this_week_days(days, ctx.db.week_start("forecast"))
        cols = self.columns(days)
        self.draw_parts(res, days, week, cols)
        self.draw_tools(res, days, week, cols)
        self.page.zoom.apply_zoom()
        ctx.status("Forecast · tool need   |   %d day(s) ahead   |   %d operation(s)   |   "
                   "%d tool(s)" % (len(days), len(res["targets"]), len(res["tools"])))

    def draw_parts(self, res, days, week, cols):
        by_group = self.st["rows"] == "group"
        rows, bolds = [], []
        if by_group:
            agg = {}
            for t in res["targets"]:
                g = t["group"] or "(no machine group)"
                a = agg.setdefault(g, {})
                for d, n in t["days"].items():
                    a[d] = a.get(d, 0) + n
            fixed = [("MACHINE GROUP", 170), ("THIS WEEK", 84), ("TOTAL", 70)]
            order = sorted(agg, key=lambda g: (-sum(agg[g].values()), g))
            for g in order:
                rows.append([g, fmt_count(sum(agg[g].get(d, 0) for d in week)),
                             fmt_count(sum(agg[g].values()))] +
                            self.series_cells(agg[g], cols, fmt_count))
                bolds.append(False)
        else:
            fixed = [("PART", 130), ("OP", 60), ("DESCRIPTION", 170), ("MACHINE GROUP", 120),
                     ("THIS WEEK", 84), ("TOTAL", 70)]
            for t in res["targets"]:
                rows.append([t["part_disp"], t["label"], t["desc"], t["group"] or "-",
                             fmt_count(sum(t["days"].get(d, 0) for d in week)),
                             fmt_count(t["total"])] +
                            self.series_cells(t["days"], cols, fmt_count))
                bolds.append(False)
        all_days = {}
        for t in res["targets"]:
            for d, n in t["days"].items():
                all_days[d] = all_days.get(d, 0) + n
        tot = ["ALL"] + [""] * (len(fixed) - 3) + [
            fmt_count(sum(all_days.get(d, 0) for d in week)),
            fmt_count(sum(all_days.values()))] + self.series_cells(all_days, cols, fmt_count)
        rows.append(tot)
        bolds.append(True)
        cbg = {}
        self.shade(cols, len(fixed), len(rows), cbg)
        self.ptable.view.horizontalHeader().setMinimumHeight(int(48 * self.ptable.zoom))
        self.ptable.set_data(fixed + [(self.head(k, v), 74 if k == "day" else 80)
                                      for k, v in cols],
                             rows, ["a" if i % 2 == 0 else "b" for i in range(len(rows))],
                             bolds, frozen=len(fixed),
                             align=["w"] * (len(fixed) - 2) + ["center"] * (2 + len(cols)),
                             cell_bg=cbg, row_sep=True)
        notes = []
        if res["freeze"]:
            notes.append("Only parts past the previous operation move: %d serial(s) of these "
                         "parts stand still, %d move." % (res["frozen"], res["moving"]))
        later = sum(t["later"] for t in res["targets"])
        if later:
            notes.append("%d more part(s) reach these operations after the last day shown "
                         "(make HOW FAR AHEAD longer to see them)." % later)
        bad = [t for t in res["targets"] if t["problem"]]
        if bad:
            notes.append("Cannot be counted: " + "; ".join(
                "%s %s (%s)" % (t["part_disp"], t["label"], t["problem"]) for t in bad[:8]) +
                (" ... and %d more" % (len(bad) - 8) if len(bad) > 8 else ""))
        if res.get("groups") and not res["targets"]:
            notes.append("None of the chosen operations runs on the machine groups picked.")
        notes.append("A part is counted on the day it goes on the machine for that operation "
                     "(%s).  A part already on the machine counts on day one."
                     % ("machine by machine" if res["mode"] == "machine" else
                        "standard times"))
        self.pnote.setText("\n".join(notes))

    def draw_tools(self, res, days, week, cols):
        if not res["tools"]:
            self.ttable.clear()
            self.tnote.setText("No tools typed for the chosen operations yet - TOOL TABLE... "
                               "above (or import one from Excel).")
            return
        by_use = self.st["trows"] == "use"
        rows, bolds, tips = [], [], {}
        if by_use:
            fixed = [("TOOL", 150), ("PART", 120), ("OP", 60), ("PER PART", 70),
                     ("THIS WEEK", 84), ("TO ORDER", 74), ("TOTAL", 70)]
            for e in res["tools"]:
                for u in e["uses"]:
                    wk = sum(u["days"].get(d, 0) for d in week)
                    rows.append([u["tool"], u["part_disp"], u["label"], fmt_need(u["per_part"]),
                                 fmt_need(wk), fmt_count(math.ceil(wk - 1e-9)),
                                 fmt_need(u["total"])] +
                                self.series_cells(u["days"], cols, fmt_need))
                    bolds.append(False)
        else:
            fixed = [("TOOL", 170), ("THIS WEEK", 84), ("TO ORDER", 74), ("TOTAL", 70)]
            for e in res["tools"]:
                wk = sum(e["days"].get(d, 0) for d in week)
                ri = len(rows)
                rows.append([e["tool"], fmt_need(wk), fmt_count(math.ceil(wk - 1e-9)),
                             fmt_need(e["total"])] +
                            self.series_cells(e["days"], cols, fmt_need))
                bolds.append(False)
                tips[(ri, 0)] = "\n".join("%s %s: %s per part × %d part(s)"
                                          % (u["part_disp"], u["label"], fmt_need(u["per_part"]),
                                             u["parts"]) for u in e["uses"])
        cbg = {}
        self.shade(cols, len(fixed), len(rows), cbg)
        self.ttable.view.horizontalHeader().setMinimumHeight(int(48 * self.ttable.zoom))
        self.ttable.set_data(fixed + [(self.head(k, v), 74 if k == "day" else 80)
                                      for k, v in cols],
                             rows, ["a" if i % 2 == 0 else "b" for i in range(len(rows))],
                             bolds, frozen=len(fixed),
                             align=["w"] * (3 if by_use else 1) +
                             ["center"] * (len(fixed) - (3 if by_use else 1) + len(cols)),
                             cell_bg=cbg, row_sep=True)
        self.ttable.cell_tip = tips
        notes = ["TO ORDER = this week's need rounded up to whole tools."]
        if res["no_tool"]:
            notes.append("No tool typed for: " + ", ".join(
                "%s %s" % (t["part_disp"], t["label"]) for t in res["no_tool"][:10]) +
                (" ... and %d more" % (len(res["no_tool"]) - 10)
                 if len(res["no_tool"]) > 10 else ""))
        self.tnote.setText("\n".join(notes))

    # ---- Excel ----
    def export(self, path):
        """Every table of the view, as numbers, plus the settings it was
        made with and the tool table itself."""
        from openpyxl import Workbook
        from openpyxl.styles import Font
        res = self.result
        days = res["days"]
        week = this_week_days(days, ctx.db.week_start("forecast"))
        cols = self.columns(days)
        heads = [(d.isoformat() if k == "day" else "FW%d TOTAL" % d[1]) for k, d in cols]

        def series(per_day):
            out = []
            for kind, v in cols:
                if kind == "day":
                    out.append(round(per_day.get(v, 0), 4))
                else:
                    out.append(round(sum(per_day.get(d, 0) for d in v[2]), 4))
            return out
        wb = Workbook()
        bold = Font(bold=True)

        def sheet(ws, head, lines):
            ws.append(head)
            for c in ws[1]:
                c.font = bold
            for ln in lines:
                ws.append(ln)
            ws.freeze_panes = ws.cell(row=2, column=1)

        ws = wb.active
        ws.title = "PARTS COMING"
        sheet(ws, ["PART", "OP", "DESCRIPTION", "MACHINE GROUP", "STD h", "THIS WEEK", "TOTAL",
                   "AFTER WINDOW", "NOTE"] + heads,
              [[t["part_disp"], t["label"], t["desc"], t["group"], t["std"],
                sum(t["days"].get(d, 0) for d in week), t["total"], t["later"], t["problem"]] +
               series(t["days"]) for t in res["targets"]])
        agg = {}
        for t in res["targets"]:
            a = agg.setdefault(t["group"] or "(no machine group)", {})
            for d, n in t["days"].items():
                a[d] = a.get(d, 0) + n
        sheet(wb.create_sheet("BY MACHINE GROUP"), ["MACHINE GROUP", "THIS WEEK", "TOTAL"] + heads,
              [[g, sum(a.get(d, 0) for d in week), sum(a.values())] + series(a)
               for g, a in sorted(agg.items())])
        sheet(wb.create_sheet("TOOLS NEEDED"), ["TOOL", "THIS WEEK", "TO ORDER", "TOTAL"] + heads,
              [[e["tool"], round(sum(e["days"].get(d, 0) for d in week), 4),
                math.ceil(sum(e["days"].get(d, 0) for d in week) - 1e-9),
                round(e["total"], 4)] + series(e["days"]) for e in res["tools"]])
        sheet(wb.create_sheet("TOOL USES"), ["TOOL", "PART", "OP", "MACHINE GROUP", "PER PART",
                                             "PARTS", "THIS WEEK", "TOTAL"] + heads,
              [[u["tool"], u["part_disp"], u["label"], u["group"], u["per_part"], u["parts"],
                round(sum(u["days"].get(d, 0) for d in week), 4), round(u["total"], 4)] +
               series(u["days"]) for e in res["tools"] for u in e["uses"]])
        names = dict(ctx.db.wf_parts(False))
        sheet(wb.create_sheet("TOOL TABLE"), ["PART", "OPERATION", "TOOL", "PER PART"],
              [[names.get(r["part"], r["part"]), r["step"], r["tool"], r["per_part"]]
               for r in (self.tools or [])])
        ws = wb.create_sheet("SETTINGS")
        p = self.page
        for k, v in (("Made", datetime.datetime.now().strftime("%Y-%m-%d %H:%M")),
                     ("Days ahead", len(days)), ("First day", days[0].isoformat()),
                     ("How", p.mode.label()), ("Capacity from", p.source.label()),
                     ("Only parts past the previous operation move",
                      "YES" if res["freeze"] else "NO"),
                     ("Serials standing still", res["frozen"] if res["freeze"] else "-"),
                     ("Machine groups", ", ".join(res["groups"]) if res["groups"] else "ALL"),
                     ("Rest of the shop uses the machines",
                      "YES" if p.t_others.isChecked() else "NO"),
                     ("Only WIP (not sold)", "YES" if p.bar.wip.isChecked() else "NO"),
                     ("Leave out parts waiting longer than (days)", p.bar.wait_days() or "-"),
                     ("This week", ", ".join(d.isoformat() for d in week) or "-")):
            ws.append([k, v])
        ws.column_dimensions["A"].width = 44
        wb.save(path)
