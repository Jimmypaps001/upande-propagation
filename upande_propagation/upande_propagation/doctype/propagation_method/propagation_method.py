# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt


class PropagationMethod(Document):
	def validate(self):
		if not self.stages:
			frappe.throw(_("Add the stages this method goes through."))
		seen = set()
		for r in self.stages:
			if r.stage in seen:
				frappe.throw(_("Row {0}: {1} is listed twice.").format(r.idx, frappe.bold(r.stage)))
			seen.add(r.stage)
			if r.stage == "Completed":
				frappe.throw(_("Row {0}: Completed is where every batch ends; it is not a stage to list.")
				             .format(r.idx))
			stage = frappe.get_cached_doc("Propagation Stage", r.stage)
			if not (r.name and frappe.db.exists("Propagation Method Stage", r.name)):
				r.days = cint(r.days) or cint(stage.default_days)
				r.loss_pct = flt(r.loss_pct) or flt(stage.default_loss_pct)
				r.can_dispatch = cint(r.can_dispatch) or cint(stage.can_dispatch)
		activities = [r.count_activity for r in self.stages if r.count_activity]
		dup = {a for a in activities if activities.count(a) > 1}
		if dup:
			frappe.throw(_("{0} moves the batch to more than one stage.").format(", ".join(sorted(dup))))
		if not any(cint(r.can_dispatch) for r in self.stages):
			self.stages[-1].can_dispatch = 1
		if self.variety and not self.item_group:
			self.item_group = frappe.db.get_value("Item", self.variety, "item_group")
		self.set_totals()
		if cint(self.is_default):
			self.clear_other_defaults()

	def set_totals(self):
		days, alive = 0, 100.0
		ready = next((r.stage for r in self.stages if cint(r.can_dispatch)), None)
		for r in self.stages:
			alive *= (100.0 - flt(r.loss_pct)) / 100.0
			if r.stage == ready:
				break
			days += cint(r.days)
		self.total_days = days
		self.survival_pct = flt(alive, 2)

	def clear_other_defaults(self):
		"""One default per crop, variety and arrival form."""
		filters = {"is_default": 1, "name": ["!=", self.name],
		           "item_group": self.item_group or ["is", "not set"],
		           "variety": self.variety or ["is", "not set"],
		           "arrives_as": self.arrives_as or ["is", "not set"]}
		for other in frappe.get_all("Propagation Method", filters=filters, pluck="name"):
			frappe.db.set_value("Propagation Method", other, "is_default", 0)

	def on_update(self):
		frappe.clear_document_cache("Propagation Method", self.name)
