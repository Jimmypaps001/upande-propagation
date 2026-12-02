# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, getdate, today

from upande_propagation import methods as pm
from upande_propagation.upande_propagation.doctype.propagation_batch.propagation_batch import (
	COMPLETED,
	maybe_advance_stage,
	recalculate_batch,
)


SCOUTING = "Disease / Scouting"


class DailyPropagationLog(Document):
	def validate(self):
		self.validate_batch()
		self.validate_activity()
		self.validate_counts()
		from upande_propagation import motherstock

		motherstock.check_potting(self)
		self.set_batch_details()

	def on_update(self):
		# Runs on insert and on update: the batch moves on first, then the
		# stage the count belongs to is set to what all its logs add up to,
		# then the totals are derived from the logs.
		kind = frappe.db.get_value("Propagation Activity", self.activity_type,
		                           ["starts_count", "adds_plants", "records_losses", "is_scouting"],
		                           as_dict=True) or frappe._dict()
		method = pm.plan_of(frappe.db.get_value("Propagation Batch", self.propagation_batch,
		                                   ["propagation_protocol", "propagation_method"], as_dict=True))
		stage = pm.activity_stage(self.activity_type, method)
		qty = cint(self.qty_done_today) or None
		if self.activity_type == "Cutting" and stage and pm.stage_index(stage, method) > 0:
			# Cuttings off a motherstock are stems, not plants: the plants that
			# move into cutting are the ones standing in the pots.
			qty = None
		maybe_advance_stage(self.propagation_batch, stage, on_date=self.log_date, qty=qty)
		if cint(kind.adds_plants):
			from upande_propagation.upande_propagation.doctype.propagation_batch.propagation_batch import (
				add_to_stage,
			)

			add_to_stage(self.propagation_batch, self.qty_done_today)
		elif cint(self.qty_done_today) and (stage or cint(kind.starts_count)):
			from upande_propagation.upande_propagation.doctype.propagation_batch.propagation_batch import (
				count_put_in,
			)

			count_put_in(self.propagation_batch, self.activity_type)
		recalculate_batch(self.propagation_batch)
		self.load_running_totals()

	def on_trash(self):
		self.flags.recalculate_batch = self.propagation_batch

	def after_delete(self):
		recalculate_batch(self.flags.recalculate_batch or self.propagation_batch)

	# ------------------------------------------------------------------ helpers

	def validate_batch(self):
		batch = frappe.db.get_value(
			"Propagation Batch",
			self.propagation_batch,
			["docstatus", "current_stage", "start_date"],
			as_dict=True,
		)
		if batch.docstatus == 0:
			frappe.throw(
				_("Propagation Batch {0} is a draft. Submit it before logging work against it.").format(
					frappe.bold(self.propagation_batch)
				)
			)
		if batch.docstatus == 2:
			frappe.throw(_("Propagation Batch {0} is cancelled.").format(frappe.bold(self.propagation_batch)))
		if batch.current_stage == COMPLETED:
			frappe.throw(
				_("Propagation Batch {0} is completed and no longer accepts logs.").format(
					frappe.bold(self.propagation_batch)
				)
			)

		if batch.start_date and getdate(self.log_date) < getdate(batch.start_date):
			frappe.throw(
				_("Log Date cannot be before the batch start date {0}.").format(
					frappe.bold(frappe.format(batch.start_date, "Date"))
				)
			)
		if getdate(self.log_date) > getdate(today()):
			frappe.throw(_("Log Date cannot be in the future."))
		from upande_propagation import prop_settings as ps

		back = cint(ps.value("max_backdate_days"))
		if back and self.is_new() and (getdate(today()) - getdate(self.log_date)).days > back:
			frappe.throw(_("Logs can go back {0} days at most (Propagation Settings).").format(back))

	def validate_activity(self):
		"""Only on a new log, and only on the activity actually chosen.

		Re-judging an existing log would make a protocol change retroactively
		invalidate work that was correctly recorded at the time, and the farm
		would be unable to so much as fix a typo on it.
		"""
		if not self.is_new():
			return
		from upande_propagation import protocol_rules

		protocol_rules.enforce(self.propagation_batch, self.activity_type,
		                       log_date=self.log_date)

	def validate_counts(self):
		if cint(self.qty_done_today) < 0:
			frappe.throw(_("Qty Done Today cannot be negative."))
		if cint(self.mortality_today) < 0:
			frappe.throw(_("Mortality Today cannot be negative."))
		if cint(self.affected_qty) < 0:
			frappe.throw(_("Plants Affected cannot be negative."))
		# A scouting round is a log with nothing done and nothing dead: what it
		# records is what was SEEN. Requiring a count here forced the finding to
		# be typed as mortality, which both overstated the loss and lost the
		# disease behind it.
		if self.activity_type == SCOUTING or cint(frappe.db.get_value(
				"Propagation Activity", self.activity_type, "is_scouting")):
			if not cint(self.affected_qty) and not (self.observations or "").strip():
				frappe.throw(_("Say how many plants are affected, or what you saw."))
			return
		# Each activity records one thing. Deaths go on a Mortality Count, so a
		# count is a count and a loss is never hidden inside one.
		kind = frappe.db.get_value("Propagation Activity", self.activity_type,
		                           ["records_losses"], as_dict=True) or frappe._dict()
		if cint(kind.records_losses):
			if self.is_new() and cint(self.qty_done_today):
				frappe.throw(_("{0} records plants that died only.").format(self.activity_type))
			if not cint(self.mortality_today):
				frappe.throw(_("Say how many plants died."))
			return
		if self.is_new() and cint(self.mortality_today):
			frappe.throw(_("{0} records how many only. Log plants that died as a Mortality Count.")
			             .format(self.activity_type))
		if not cint(self.qty_done_today) and not cint(self.mortality_today):
			frappe.throw(_("Say how many."))

	def set_batch_details(self):
		batch = frappe.db.get_value(
			"Propagation Batch",
			self.propagation_batch,
			["variety", "propagation_unit", "seedling_request"],
			as_dict=True,
		)
		self.rose_variety = batch.variety
		self.greenhouse = batch.propagation_unit
		self.propagation_order = batch.seedling_request
		if not self.logged_by:
			self.logged_by = frappe.session.user

	def load_running_totals(self):
		"""Read back what the batch rollup wrote, so the in-memory doc agrees with it.

		The running totals span every log of the batch, so they are computed once
		for the whole set rather than per document.
		"""
		totals = frappe.db.get_value(
			"Daily Propagation Log", self.name, ["cumulative_qty", "surviving_qty"], as_dict=True
		)
		if totals:
			self.cumulative_qty = totals.cumulative_qty
			self.surviving_qty = totals.surviving_qty


@frappe.whitelist()
def stick_cuttings(log, qty=None, propagation_unit=None, start_date=None):
	"""Desk: stick a Cutting log's stems as their own rooting batch."""
	from upande_propagation import operations

	return operations.stick_cuttings(log=log, qty=qty, propagation_unit=propagation_unit,
	                                 start_date=start_date)
