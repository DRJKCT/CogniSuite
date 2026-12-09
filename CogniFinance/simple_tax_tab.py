# simple_tax_tab.py
# For CogniFinance -- Simple Mode's Taxes screen.
#
# Card-based version of the Pro Taxes tab (tax_tab.py), using the same engine
# (tax_parser / tax_calculator / tax_profile) and the same calculation pipeline
# (tax_data.prepare_estimate), so the numbers cannot drift between the two
# screens. This module owns only presentation.
#
# Simple Mode never decides what is stored. Every figure here comes from the
# calculator; every write (profile edit, carry-forward save) goes through the
# same TaxProfileManager calls the Pro tab uses.

import logging
import re
from datetime import date
from typing import Dict, List, Optional

from PyQt6.QtCore import Qt, QLocale, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget, QFrame, QVBoxLayout, QHBoxLayout, QFormLayout, QLabel,
    QComboBox, QListWidget, QListWidgetItem, QPushButton, QScrollArea,
    QSizePolicy, QFileDialog, QMessageBox,
)

from tax_parser import (
    TaxTemplateLoader, TemplateValidationError, ResolvedTemplateSet,
    classify_base_recency, module_accepted_by_bases, localized, variant_choices,
    LEVELS, display_label, pretty_name,
)
from tax_profile import (
    TaxProfileManager, record_selection, stored_layer, stored_module_enabled,
)
from tax_calculator import ComputationBlockedError
import tax_data
from themed_combo import ThemedComboBox
from simple_theme import LIGHT, DARK, fmt_money, stylesheet

logger = logging.getLogger(__name__)

# Same template directories the Pro tab uses (tax_tab.py:33-36).
import os
_HOME = os.path.expanduser("~")
SHIPPED_DIR = os.path.join(_HOME, "CogniSuite", "TaxTemplates", "shipped")
USER_DIR = os.path.join(_HOME, "CogniSuite", "TaxTemplates", "user")
COMMUNITY_DIR = os.path.join(_HOME, "CogniSuite", "TaxTemplates", "community")

DOT = "·"          # middle dot separator
EMPTY = "—"        # em dash for "no value"


class SimpleTaxTab(QWidget):
    """Simple Mode's Taxes screen: template selection, income, calculation, actions."""

    data_modified = pyqtSignal()

    def __init__(self, ledger, parent=None):
        super().__init__(parent)
        # `gl` is the attribute ui_main._rebind_ledger_to_tabs looks for.
        self.gl = ledger
        self.ledger = ledger
        self.is_dark_mode = False
        self._theme = LIGHT

        self.profile_manager = TaxProfileManager(ledger)
        self._ui_state = self.profile_manager.load_ui_state()
        self.loader = TaxTemplateLoader(
            shipped_dir=SHIPPED_DIR, user_dir=USER_DIR, community_dir=COMMUNITY_DIR,
        )
        self._lang = QLocale().name()

        self.current_set: Optional[ResolvedTemplateSet] = None
        self._base_entries: List[dict] = []
        self._module_entries: List[dict] = []
        self._last_result: Optional[dict] = None
        self._last_carryforwards: Dict[str, object] = {}

        self._templates_expanded = False
        self._details_expanded = False
        self._combos: List[ThemedComboBox] = []

        self._build()
        self.refresh()

    # ------------------------------------------------------------ helpers

    def _card(self, title: str = ""):
        frame = QFrame()
        frame.setObjectName("HomeCard")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)
        if title:
            label = QLabel(title.upper())
            label.setObjectName("CardTitle")
            layout.addWidget(label)
        return frame, layout

    def _combo(self) -> ThemedComboBox:
        c = ThemedComboBox()
        self._combos.append(c)
        return c

    @staticmethod
    def _clear(layout):
        while layout.count():
            item = layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()
            elif item.layout() is not None:
                SimpleTaxTab._clear(item.layout())

    # -------------------------------------------------------------- build

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll)

        page = QWidget()
        page.setObjectName("TaxesPage")
        scroll.setWidget(page)
        col = QVBoxLayout(page)
        col.setContentsMargins(24, 20, 24, 24)
        col.setSpacing(16)

        title = QLabel("Taxes")
        title.setObjectName("Greeting")
        col.addWidget(title)

        col.addWidget(self._build_templates_card())
        col.addWidget(self._build_income_card())
        col.addWidget(self._build_calculation_card())
        col.addWidget(self._build_actions_card())
        col.addStretch()

    # -- templates --------------------------------------------------------
    def _build_templates_card(self) -> QFrame:
        card, lay = self._card("Tax templates")

        # Collapsed view: summary + Change
        summary_row = QHBoxLayout()
        self.templates_summary = QLabel("No templates selected")
        self.templates_summary.setWordWrap(True)
        summary_row.addWidget(self.templates_summary, 1)
        self.change_button = QPushButton("Change")
        self.change_button.setObjectName("SecondaryButton")
        self.change_button.clicked.connect(self._toggle_templates)
        summary_row.addWidget(self.change_button)
        lay.addLayout(summary_row)

        # Expanded view: the selectors, hidden until Change is pressed
        self.templates_form_host = QWidget()
        form = QFormLayout(self.templates_form_host)
        form.setContentsMargins(0, 8, 0, 0)
        form.setSpacing(8)

        self.country_combo = self._combo()
        self.country_combo.currentIndexChanged.connect(self._on_country_changed)
        form.addRow("Country:", self.country_combo)

        self.layer_labels: Dict[str, QLabel] = {}
        self.layer_combos: Dict[str, ThemedComboBox] = {}
        for level in LEVELS:
            lbl = QLabel(self._default_level_label(level) + ":")
            combo = self._combo()
            combo.currentIndexChanged.connect(self._on_layers_changed)
            self.layer_labels[level] = lbl
            self.layer_combos[level] = combo
            form.addRow(lbl, combo)

        self.variant_label = QLabel("Filing status:")
        self.variant_combo = self._combo()
        self.variant_combo.currentIndexChanged.connect(self._on_variant_changed)
        form.addRow(self.variant_label, self.variant_combo)

        self.modules_list = QListWidget()
        self.modules_list.setFixedHeight(80)
        self.modules_list.itemChanged.connect(self._on_template_changed)
        form.addRow("Modules:", self.modules_list)

        done = QPushButton("Done")
        done.setObjectName("SecondaryButton")
        done.clicked.connect(self._toggle_templates)
        form.addRow(done)

        self.templates_form_host.setVisible(False)
        lay.addWidget(self.templates_form_host)

        self.status_label = QLabel("Select templates to begin.")
        self.status_label.setObjectName("Muted")
        self.status_label.setWordWrap(True)
        lay.addWidget(self.status_label)
        return card

    def _toggle_templates(self):
        self._templates_expanded = not self._templates_expanded
        self.templates_form_host.setVisible(self._templates_expanded)
        self.change_button.setText("Done" if self._templates_expanded else "Change")

    # -- income -----------------------------------------------------------
    def _build_income_card(self) -> QFrame:
        card, lay = self._card("Income")
        self.income_rows = QVBoxLayout()
        self.income_rows.setSpacing(4)
        lay.addLayout(self.income_rows)
        self.income_empty = QLabel("No income buckets in the selected templates.")
        self.income_empty.setObjectName("Muted")
        self.income_empty.setWordWrap(True)
        lay.addWidget(self.income_empty)
        return card

    # -- calculation ------------------------------------------------------
    def _build_calculation_card(self) -> QFrame:
        card, lay = self._card("Calculation")

        self.calc_rows = QVBoxLayout()
        self.calc_rows.setSpacing(4)
        lay.addLayout(self.calc_rows)

        self.total_label = QLabel(EMPTY)
        self.total_label.setObjectName("BigNumber")
        lay.addWidget(self.total_label)
        self.total_caption = QLabel("")
        self.total_caption.setObjectName("Muted")
        lay.addWidget(self.total_caption)

        self.details_button = QPushButton("Show details")
        self.details_button.setObjectName("SecondaryButton")
        self.details_button.clicked.connect(self._toggle_details)
        lay.addWidget(self.details_button)

        self.details_rows = QVBoxLayout()
        self.details_rows.setSpacing(4)
        self.details_host = QWidget()
        self.details_host.setLayout(self.details_rows)
        self.details_host.setVisible(False)
        lay.addWidget(self.details_host)

        self.recon_label = QLabel("")
        self.recon_label.setObjectName("Muted")
        self.recon_label.setWordWrap(True)
        lay.addWidget(self.recon_label)

        self.calc_message = QLabel("")
        self.calc_message.setWordWrap(True)
        lay.addWidget(self.calc_message)
        return card

    def _toggle_details(self):
        self._details_expanded = not self._details_expanded
        self.details_host.setVisible(self._details_expanded)
        self.details_button.setText(
            "Hide details" if self._details_expanded else "Show details")

    # -- actions ----------------------------------------------------------
    def _build_actions_card(self) -> QFrame:
        card, lay = self._card("Actions")
        row = QHBoxLayout()
        row.setSpacing(8)
        self.btn_edit_profile = QPushButton("Edit profile")
        self.btn_edit_profile.setObjectName("SecondaryButton")
        self.btn_edit_profile.clicked.connect(self._open_profile_editor)
        row.addWidget(self.btn_edit_profile)

        self.btn_export = QPushButton("Export XLSX")
        self.btn_export.setObjectName("SecondaryButton")
        self.btn_export.clicked.connect(self.export_report)
        row.addWidget(self.btn_export)

        self.btn_save_cf = QPushButton("Save carry-forwards")
        self.btn_save_cf.setObjectName("SecondaryButton")
        self.btn_save_cf.setEnabled(False)
        self.btn_save_cf.clicked.connect(self._save_carryforwards)
        row.addWidget(self.btn_save_cf)
        row.addStretch()
        lay.addLayout(row)
        return card

    # -------------------------------------------------------------- theme

    def set_dark_mode(self, is_dark: bool):
        self.is_dark_mode = bool(is_dark)
        self._theme = DARK if is_dark else LIGHT
        for c in self._combos:
            if hasattr(c, "set_dark_theme"):
                c.set_dark_theme(self.is_dark_mode)
        self.refresh()

    def set_simple_mode(self, simple: bool):
        """No-op. Present because ui_main walks _mode_aware_tabs(); this screen
        only ever exists in Simple Mode."""
        return

    def _apply_theme(self):
        t = self._theme
        extra = f"""
            QListWidget {{ background: {t['card']}; color: {t['text']};
                           border: 1px solid {t['border']}; border-radius: 8px;
                           padding: 4px; }}
            QListWidget::item {{ padding: 2px; }}
            QCheckBox {{ color: {t['text']}; }}
            QLabel#RowLabel {{ color: {t['text']}; }}
            QLabel#RowAmount {{ color: {t['text']}; }}
        """
        self.setStyleSheet(stylesheet(t, "TaxesPage") + extra)

    # ------------------------------------------------------------ refresh

    def refresh(self):
        """Called on theme changes, data changes and lock/unlock rebinds.

        Mirrors the Pro tab's refresh_summary: once a template set is loaded,
        a refresh recomputes against it rather than re-scanning the template
        directories. Enumeration happens on first build, or if nothing has
        loaded yet (so a transient failure can recover).
        """
        self._apply_theme()
        self._rebind_loader_if_needed()
        if self.current_set is not None:
            self._recompute()
            self._render_reconciliation()
        else:
            self._refresh_template_lists()

    def _rebind_loader_if_needed(self):
        """After an unlock, ui_main reassigns self.gl. The profile manager and
        loader captured the previous ledger, so rebuild them."""
        try:
            if getattr(self.profile_manager, "gl", None) is not self.gl:
                self.profile_manager = TaxProfileManager(self.gl)
                self._ui_state = self.profile_manager.load_ui_state()
        except Exception:
            logger.exception("Simple Taxes: could not rebind the profile manager")

    # ------------------------------------------------ template selection

    def _refresh_template_lists(self):
        try:
            available = self.loader.list_available_templates(lang=self._lang)
        except Exception as e:
            logger.exception("Simple Taxes: could not list templates")
            self.status_label.setText(f"Could not read tax templates: {e}")
            self._clear_results()
            return

        accepted = available.get("accepted", [])
        self._base_entries = [t for t in accepted if t["template_type"] == "jurisdiction_base"]
        self._module_entries = [t for t in accepted if t["template_type"] == "income_module"]

        if not self._base_entries:
            self.status_label.setText("No tax templates found.")
            self.templates_summary.setText("No tax templates found")
            self._clear_results()
            return

        previous = self.country_combo.currentData() or self._ui_state.get("country")
        self.country_combo.blockSignals(True)
        try:
            self.country_combo.clear()
            names = {}
            for t in self._base_entries:
                j = t["jurisdiction"]
                if j.get("country_name") and j["country"] not in names:
                    names[j["country"]] = localized(j["country_name"], self._lang)
            for code in sorted({t["jurisdiction"]["country"] for t in self._base_entries}):
                self.country_combo.addItem(
                    f"{code} — {names[code]}" if code in names else code, userData=code)
            idx = self.country_combo.findData(previous) if previous else -1
            if idx >= 0:
                self.country_combo.setCurrentIndex(idx)
        finally:
            self.country_combo.blockSignals(False)

        self._rebuild_layer_combos()
        self._rebuild_variant_combo()
        self._rebuild_modules_list()
        self._on_template_changed()

    def _on_country_changed(self, *_):
        self._rebuild_layer_combos()
        self._rebuild_variant_combo()
        self._rebuild_modules_list()
        self._on_template_changed()

    def _on_layers_changed(self, *_):
        self._rebuild_variant_combo()
        self._rebuild_modules_list()
        self._on_template_changed()

    def _on_variant_changed(self, *_):
        name = self.variant_combo.currentData()
        if name:
            self.profile_manager.set_variant(self._section_name(), name)
        self._on_template_changed()

    def _section_name(self) -> str:
        country = self.country_combo.currentData()
        return self.profile_manager.resolve_section_name(country) if country else "Default"

    def _rebuild_variant_combo(self):
        selected = [t for t in self._base_entries if t["template_id"] in self._selected_base_ids()]
        heading, choices, default = variant_choices(selected, self._lang)
        combo = self.variant_combo
        previous = combo.currentData()
        combo.blockSignals(True)
        try:
            combo.clear()
            for name, label in choices:
                combo.addItem(label, userData=name)
            stored = self.profile_manager.get_variant(self._section_name()) if choices else None
            for candidate in (previous, stored, default):
                idx = combo.findData(candidate) if candidate else -1
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                    break
        finally:
            combo.blockSignals(False)
        self.variant_label.setVisible(bool(choices))
        combo.setVisible(bool(choices))
        if choices:
            self.variant_label.setText(f"{heading or 'Filing status'}:")

    def _default_level_label(self, level: str) -> str:
        return {"national": "National", "regional": "Regional", "local": "Local"}[level]

    def _level_label(self, level: str, entries: List[dict]) -> str:
        for t in entries:
            custom = (t.get("jurisdiction") or {}).get("level_label")
            if custom:
                return localized(custom, self._lang, default=self._default_level_label(level))
        return self._default_level_label(level)

    def _rebuild_layer_combos(self):
        country = self.country_combo.currentData()
        for level in LEVELS:
            combo = self.layer_combos[level]
            label = self.layer_labels[level]
            entries = [
                t for t in self._base_entries
                if t["jurisdiction"]["country"] == country and t["jurisdiction"]["level"] == level
            ]
            previous = combo.currentData()
            combo.blockSignals(True)
            try:
                combo.clear()
                for t in entries:
                    combo.addItem(self._format_template_label(t), userData=t["template_id"])
                if entries and level != "national":
                    combo.addItem("(none)", userData=None)
                idx = combo.findData(previous) if previous else -1
                wanted = stored_layer(self._ui_state, country, level)
                if idx < 0 and wanted:
                    idx = combo.findData(wanted)
                if idx >= 0:
                    combo.setCurrentIndex(idx)
                elif entries and level != "national" and wanted == "":
                    combo.setCurrentIndex(combo.count() - 1)
                elif entries and level == "local":
                    combo.setCurrentIndex(combo.count() - 1)
            finally:
                combo.blockSignals(False)
            label.setVisible(bool(entries))
            combo.setVisible(bool(entries))
            if entries:
                label.setText(f"{self._level_label(level, entries)}:")

    def _selected_base_ids(self) -> List[str]:
        ids = [self.layer_combos[level].currentData() for level in LEVELS]
        return [i for i in ids if i]

    def _rebuild_modules_list(self):
        selected = [t for t in self._base_entries if t["template_id"] in self._selected_base_ids()]
        previously = {
            self.modules_list.item(i).data(Qt.ItemDataRole.UserRole):
                self.modules_list.item(i).checkState()
            for i in range(self.modules_list.count())
        }
        self.modules_list.blockSignals(True)
        try:
            self.modules_list.clear()
            for t in self._module_entries:
                if not selected or not module_accepted_by_bases(selected, t):
                    continue
                item = QListWidgetItem(self._format_template_label(t))
                item.setData(Qt.ItemDataRole.UserRole, t["template_id"])
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                remembered = (
                    Qt.CheckState.Checked
                    if stored_module_enabled(self._ui_state, self.country_combo.currentData(),
                                             t["template_id"])
                    else Qt.CheckState.Unchecked
                )
                item.setCheckState(previously.get(t["template_id"], remembered))
                self.modules_list.addItem(item)
        finally:
            self.modules_list.blockSignals(False)

    def _format_template_label(self, t_data: dict) -> str:
        tp = t_data.get("tax_period")
        year_info = tp.label if tp else (t_data.get("tax_year") or t_data.get("valid_from"))
        name = t_data.get("display_name", t_data["template_id"])
        return f"{name} ({year_info})"

    def _save_selection(self):
        country = self.country_combo.currentData()
        if not country:
            return
        layers = {level: (self.layer_combos[level].currentData() or "") for level in LEVELS}
        modules = {}
        for i in range(self.modules_list.count()):
            item = self.modules_list.item(i)
            modules[item.data(Qt.ItemDataRole.UserRole)] = (
                item.checkState() == Qt.CheckState.Checked)
        self._ui_state = record_selection(self._ui_state, country, layers, modules)
        try:
            self.profile_manager.save_ui_state(self._ui_state)
        except Exception:
            logger.exception("Simple Taxes: could not save the template selection")

    def _on_template_changed(self, *_):
        self._save_selection()
        base_ids = self._selected_base_ids()
        mod_ids = []
        for i in range(self.modules_list.count()):
            item = self.modules_list.item(i)
            if item.checkState() == Qt.CheckState.Checked:
                mod_ids.append(item.data(Qt.ItemDataRole.UserRole))

        self.calc_message.setText("")
        self.calc_message.setStyleSheet("")
        if not base_ids:
            self.current_set = None
            self.status_label.setText("Select at least one jurisdiction template.")
            self._clear_results()
            return

        try:
            self.current_set = self.loader.load_layers(
                base_ids, mod_ids,
                ledger_currency=getattr(self.gl, "base_currency", None),
                variant=(self.variant_combo.currentData()
                         if self.variant_combo.count() else None),
            )
        except TemplateValidationError as e:
            self.current_set = None
            self.status_label.setText(f"Validation error: {e}")
            self._clear_results()
            return
        except Exception as e:
            logger.exception("Simple Taxes: template load failed")
            self.current_set = None
            self.status_label.setText(f"Could not load templates: {e}")
            self._clear_results()
            return

        outdated = any(
            classify_base_recency(layer, today=date.today()) == "outdated"
            for layer in self.current_set.layers)
        if outdated:
            self.status_label.setText(
                "Base template is outdated. Computes normally, but verify the rates.")
        else:
            self.status_label.setText(
                f"Loaded {len(self.current_set.modules)} module(s) for "
                f"{self.current_set.tax_period.label} ({self.current_set.currency}).")

        self._update_summary()
        self._recompute()

    def _update_summary(self):
        if not self.current_set:
            self.templates_summary.setText("No templates selected")
            return
        parts = [self.current_set.tax_period.label]
        for layer in self.current_set.layers:
            level = layer["jurisdiction"]["level"]
            if level == "national":
                continue
            parts.append(localized(layer.get("display_name"), self._lang,
                                   default=layer.get("template_id", level)))
        variant = self.variant_combo.currentData() if self.variant_combo.count() else None
        if variant:
            parts.append(variant)
        self.templates_summary.setText(f" {DOT} ".join(p for p in parts if p))

    # --------------------------------------------------------- calculation

    def _clear_results(self):
        self._last_result = None
        self._last_carryforwards = {}
        self.btn_save_cf.setEnabled(False)
        self.total_label.setText(EMPTY)
        self.total_caption.setText("")
        self.recon_label.setText("")
        self._clear(self.income_rows)
        self._clear(self.details_rows)
        self.income_empty.setVisible(True)

    @staticmethod
    def _row(label: str, amount: str, bold: bool = False) -> QWidget:
        w = QWidget()
        h = QHBoxLayout(w)
        h.setContentsMargins(0, 0, 0, 0)
        name = QLabel(label)
        name.setObjectName("RowLabel")
        if bold:
            name.setStyleSheet("font-weight: 700;")
        amt = QLabel(amount)
        amt.setObjectName("RowAmount")
        amt.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if bold:
            amt.setStyleSheet("font-weight: 700;")
        h.addWidget(name, 1)
        h.addWidget(amt)
        return w

    def _money(self, amount) -> str:
        return fmt_money(amount)

    def _recompute(self):
        if not self.current_set:
            self._clear_results()
            return
        try:
            result, sheltered_notes = tax_data.prepare_estimate(
                self.gl, self.profile_manager, self.current_set, self._section_name())
        except ComputationBlockedError as e:
            self._last_result = None
            self._clear_results()
            self.calc_message.setText(f"Enter a value for: {e}")
            self.calc_message.setStyleSheet(
                f"color: {self._theme['negative']}; font-weight: 600;")
            return
        except Exception as e:
            logger.exception("Simple Taxes: calculation failed")
            self._last_result = None
            self._clear_results()
            self.calc_message.setText(f"Calculation error: {e}")
            self.calc_message.setStyleSheet(f"color: {self._theme['negative']};")
            return

        breakdown = result["breakdown"]
        breakdown.setdefault("warnings", []).extend(sheltered_notes)
        self._last_result = result
        self._last_carryforwards = dict(result.get("carryforwards") or {})
        self.btn_save_cf.setEnabled(bool(self._last_carryforwards))

        self._render_income(breakdown)
        self._render_calculation(result, breakdown)
        self._render_reconciliation()
        self.calc_message.setText("")

    def _render_income(self, breakdown: dict):
        self._clear(self.income_rows)
        buckets = sorted(self.current_set.all_buckets.keys())
        self.income_empty.setVisible(not buckets)
        for name in buckets:
            bucket = breakdown["buckets"].get(name, {})
            raw = bucket.get("raw", 0)
            taxable = bucket.get("taxable", 0)
            label = display_label(self.current_set.all_buckets.get(name),
                                  pretty_name(name), self._lang)
            self.income_rows.addWidget(self._row(label, self._money(raw)))
            if taxable != raw:
                self.income_rows.addWidget(
                    self._row("  Taxable after adjustment", self._money(taxable)))

    def _render_calculation(self, result: dict, breakdown: dict):
        self._clear(self.calc_rows)
        add = self.calc_rows.addWidget
        add(self._row("Total income", self._money(result["total_income"])))
        add(self._row("Deductions", self._money(breakdown["deductions"])))
        add(self._row("Net income", self._money(result["net_income"]), bold=True))
        add(self._row("Adjusted taxable income",
                      self._money(result["adjusted_taxable_income"]), bold=True))
        add(self._row("Income tax owed", self._money(result["income_tax_owed"])))
        add(self._row("Credits", self._money(breakdown["credits_applied"])))
        add(self._row("Tax after credits",
                      self._money(result["tax_after_credits"]), bold=True))

        total_tax = result["total_tax"]
        if total_tax < 0:
            self.total_label.setText(fmt_money(abs(total_tax)))
            self.total_caption.setText("Estimated net refund")
        else:
            self.total_label.setText(fmt_money(total_tax))
            self.total_caption.setText("Total estimated tax")

        # Details: the rows the Pro tree shows that Simple hides.
        self._clear(self.details_rows)
        d = self.details_rows.addWidget
        if len(self.current_set.layers) > 1:
            for layer in self.current_set.layers:
                level = layer["jurisdiction"]["level"]
                detail = breakdown["layers"].get(level, {})
                name = localized(layer.get("display_name"), self._lang,
                                 default=layer.get("template_id", level))
                d(self._row(f"Income tax — {name}",
                            self._money(detail.get("income_tax", 0))))
        if breakdown.get("pre_adjustments"):
            d(self._row("Pre adjustments", self._money(breakdown["pre_adjustments"])))
        if breakdown.get("post_credit_adjustments"):
            d(self._row("Post-credit charges",
                        self._money(breakdown["post_credit_adjustments"])))
        if breakdown.get("refundable_credits"):
            d(self._row("Refundable credits",
                        self._money(breakdown["refundable_credits"])))
        levy_entries = {l.get("name"): l for l in self.current_set.all_levies}
        for key, amount in breakdown.get("levies", {}).items():
            entry = levy_entries.get(key) or levy_entries.get(key.rsplit(" (", 1)[0])
            d(self._row(display_label(entry, key, self._lang), self._money(amount)))
        if self._last_carryforwards:
            cf_labels = {
                cf["name"]: display_label(cf, pretty_name(cf["name"]), self._lang)
                for layer in self.current_set.layers for cf in layer.get("carryforwards") or []
            }
            for name, amount in self._last_carryforwards.items():
                d(self._row(f"Carry-forward — {cf_labels.get(name, pretty_name(name))}",
                            self._money(amount)))
        for warning in breakdown.get("warnings", []):
            w = QLabel(warning)
            w.setObjectName("Muted")
            w.setWordWrap(True)
            d(w)

    def _render_reconciliation(self):
        """Ledger income vs. bucket-assigned income, same check as Pro."""
        try:
            start, end = self.current_set.tax_period.start, self.current_set.tax_period.end
            ledger_total = self.gl.business_income_total(start, end)
            import investment_tax_feed
            ledger_total -= investment_tax_feed.sheltered_revenue(self.gl, start, end)
            section = self.profile_manager.load_section(self._section_name()) or {}
            category_map = section.get("category_map", {})
            totals = self.gl.aggregate_by_category(start, end, category_map)
            totals, _ = tax_data.exclude_sheltered(
                self.gl, totals, category_map, start, end)
            assigned = sum((a for a in totals.values() if a > 0), 0)
            gap = ledger_total - assigned
            if gap == 0:
                self.recon_label.setText(
                    f"Ledger income matches the buckets ({self._money(ledger_total)}).")
            else:
                self.recon_label.setText(
                    f"{self._money(gap)} of ledger income is not assigned to a bucket "
                    f"(ledger {self._money(ledger_total)}, buckets {self._money(assigned)}).")
        except Exception:
            self.recon_label.setText("")
            logger.exception("Simple Taxes: reconciliation check failed")

    # ------------------------------------------------------------ actions

    def _open_profile_editor(self):
        if self.current_set is None:
            QMessageBox.information(self, "No template loaded",
                                    "Load a template set before editing the profile.")
            return
        try:
            from tax_profile_dialog import ProfileEditDialog
        except Exception:
            logger.exception("Simple Taxes: profile dialog unavailable")
            QMessageBox.warning(self, "Unavailable", "The profile editor could not be opened.")
            return
        dialog = ProfileEditDialog(
            ledger=self.gl,
            template_set=self.current_set,
            section_name=self._section_name(),
            parent=self,
        )
        if dialog.exec() == dialog.DialogCode.Accepted:
            self._recompute()

    def export_report(self):
        if not self.current_set:
            QMessageBox.warning(self, "No template",
                                "Select a valid template set first.")
            return
        start, end = self.current_set.tax_period.start, self.current_set.tax_period.end
        period = re.sub(r"[^\w.-]+", "_", self.current_set.tax_period.label)
        path, _ = QFileDialog.getSaveFileName(
            self, "Export tax report", f"Tax_Report_{period}.xlsx",
            "Excel Files (*.xlsx);;All Files (*)")
        if not path:
            return
        if not path.endswith(".xlsx"):
            path += ".xlsx"
        try:
            self.gl.export_tax_report_xlsx(start, end, path, category_map={},
                                           include_medical=True, medical_accounts=[])
            QMessageBox.information(self, "Export complete", f"Tax report exported to:\n{path}")
        except Exception as e:
            QMessageBox.critical(self, "Export failed", str(e))

    def _save_carryforwards(self):
        if not self.current_set or not self._last_carryforwards:
            return
        ok = self.profile_manager.save_carryforwards(
            self._section_name(), self.current_set.tax_year, self._last_carryforwards)
        if ok:
            QMessageBox.information(
                self, "Carry-forwards saved",
                f"Saved for the {self.current_set.tax_period.label} tax year. "
                "They will be applied automatically to the following year.")
            self.data_modified.emit()
        else:
            QMessageBox.warning(self, "Not saved", "The carry-forwards could not be saved.")
