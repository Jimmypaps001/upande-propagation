# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.naming import make_autoname
from frappe.utils import cint, date_diff, flt, getdate, today

from upande_propagation import methods as pm

# The stage ladder now comes from each batch's Propagation Method; these names
# are kept for code that still imports them and mean the old rose ladder.
STAGE_SEQUENCE = list(pm.LEGACY_SEQUENCE)
COMPLETED = pm.COMPLETED
FIRST_DISPATCHABLE_STAGE = pm.LEGACY_FIRST_DISPATCHABLE
GRAFTED_METHODS = pm.LEGACY_GRAFTED
ACTIVITY_STAGE_MAP = dict(pm.LEGACY_ACTIVITY_STAGE, **{"Mortality Count": None})


def stage_index(stage, method=None):
	return pm.stage_index(stage, method)


class PropagationBatch(Document):
	def autoname(self):
		"""Day.week.year of planting: Monday 01 to Sunday 07, the ISO week and
		its year -- 02.48.2026 was started on Tuesday of week 48. A second
		batch started the same day is 02.48.2026-2, then -3."""
		self.set_iso_week_year()
		year, week, day = getdate(self.start_date or today()).isocalendar()
		base = f"{day:02d}.{week:02d}.{year}"
		if not frappe.db.exists("Propagation Batch", base):
			self.name = base
			return
		taken = frappe.db.sql_list("select name from `tabPropagation Batch` where name like %s",
		                           (base + "-%",))
		n = max([cint(t.rsplit("-", 1)[1]) for t in taken] + [1]) + 1
		self.name = f"{base}-{n}"

	def validate(self):
		self.set_site_defaults()
		self.set_iso_week_year()
		self.set_from_consignment()
		self.set_variety_name()
		self.set_raised_for()
		self.set_method()
		self.set_material_needed()
		self.fill_materials()
		self.set_batch_title()
		self.validate_sources()
		self.validate_quantities()
		self.open_initial_stage()
		self.validate_stages()
		self.calculate_grafting_rate()
		self.calculate_costs()

	def before_update_after_submit(self):
		# validate() does not run once a document is submitted, but stages advance,
		# seedlings get graded and costs land long after submission.
		self.set_batch_title()
		self.validate_quantities()
		self.validate_stages()
		self.calculate_grafting_rate()
		self.calculate_costs()

	def on_submit(self):
		if self.seedling_request:
			update_request(self.seedling_request)
		self.refresh_consignment()

	def before_cancel(self):
		# Guards belong before the docstatus is written, not after.
		if frappe.db.exists("Seedling Dispatch", {"propagation_batch": self.name, "docstatus": 1}):
			frappe.throw(_("Cancel the Seedling Dispatches raised against this batch first."))
		if frappe.db.exists("Daily Propagation Log", {"propagation_batch": self.name}):
			frappe.throw(_("Delete the Daily Propagation Logs for this batch first."))
		if frappe.db.exists("Budwood Harvest", {"propagation_batch": self.name, "docstatus": 1}):
			frappe.throw(_("Unlink the Budwood Harvests booked into this batch first."))

	def on_cancel(self):
		if self.seedling_request:
			update_request(self.seedling_request)
		self.refresh_consignment()

	def on_trash(self):
		self.refresh_consignment()

	# ------------------------------------------------------------------ helpers

	def set_iso_week_year(self):
		if not self.start_date:
			return
		iso_year, iso_week, _weekday = getdate(self.start_date).isocalendar()
		self.iso_year = iso_year
		self.iso_week = iso_week

	def set_from_consignment(self):
		"""Take the variety, the unit and the quantity ceiling from the arrival.

		A batch raised off a consignment cannot claim a different variety or more
		plants than the delivery had left, because the consignment is what the
		stock ledger actually received and the batch is only a way of working it.
		"""
		if not self.plant_consignment:
			return
		c = frappe.db.get_value(
			"Plant Consignment", self.plant_consignment,
			["consignment", "variety", "qty_accepted", "qty_received", "warehouse",
			 "status", "docstatus", "company", "form"], as_dict=True)
		if not c:
			return
		if cint(c.docstatus) != 1:
			frappe.throw(_("Consignment {0} is not submitted.").format(
				frappe.bold(self.plant_consignment)))
		if c.status not in ("Received", "Awaiting Check"):
			frappe.throw(_("Consignment {0} is {1}. Only a received delivery can "
			               "be taken into a batch.").format(
				frappe.bold(self.plant_consignment), frappe.bold(c.status)))

		self.consignment_code = c.consignment
		if self.variety and self.variety != c.variety:
			frappe.throw(_("Consignment {0} delivered {1}, not {2}.").format(
				frappe.bold(self.plant_consignment), frappe.bold(c.variety),
				frappe.bold(self.variety)))
		self.variety = c.variety
		if not self.company:
			self.company = c.company
		if not self.propagation_unit:
			self.propagation_unit = c.warehouse
		if not cint(self.total_cuttings_received):
			self.total_cuttings_received = cint(self.total_cuttings_planned)

		available = cint(c.qty_accepted or c.qty_received)
		others = sum(cint(r.total_cuttings_planned) for r in frappe.get_all(
			"Propagation Batch",
			filters={"plant_consignment": self.plant_consignment,
			         "docstatus": ["<", 2], "name": ["!=", self.name or ""]},
			fields=["total_cuttings_planned"]))
		left = available - others
		if cint(self.total_cuttings_planned) > left:
			frappe.throw(_("Consignment {0} has {1} plant(s) left to batch, not {2}.")
			             .format(frappe.bold(self.plant_consignment), left,
			                     cint(self.total_cuttings_planned)))

	def refresh_consignment(self):
		if not self.plant_consignment:
			return
		from upande_propagation.upande_propagation.doctype.plant_consignment.plant_consignment import (
			refresh_batched,
		)
		refresh_batched(self.plant_consignment)

	def _arrived_as(self):
		if not self.plant_consignment:
			return None
		return frappe.db.get_value("Plant Consignment", self.plant_consignment, "form")

	def set_site_defaults(self):
		from upande_propagation import prop_settings as ps

		if not self.company:
			self.company = ps.value("default_company")
		if not self.propagation_unit:
			self.propagation_unit = ps.value("default_propagation_unit")

	def set_raised_for(self):
		"""What this batch is for: a plan, a seedling request, or the unit's own
		initiative. Nothing here caps it -- a batch may do more than it was asked."""
		if self.docstatus != 0:
			return
		if not self.propagation_plan and self.plant_consignment:
			self.propagation_plan = frappe.db.get_value(
				"Plant Consignment", self.plant_consignment, "propagation_plan")
		if self.raised_for == "Propagation Plan" and not self.propagation_plan:
			from upande_propagation import plan_links

			self.propagation_plan = plan_links.plan_for(
				self.variety, self.propagation_unit, self.start_date)
		if not self.raised_for:
			self.raised_for = ("Seedling Request" if self.seedling_request
			                   else "Propagation Plan" if self.propagation_plan else "Own")
		from upande_propagation import prop_settings as ps

		# Only the plans this site keeps: Propagation Settings says which.
		if self.raised_for == "Propagation Plan" and not ps.uses_production_planning():
			frappe.throw(_("This site does not plan propagation through production planning "
			               "(Propagation Settings). Raise the batch for a seedling request or "
			               "as the unit's own."))
		if self.raised_for == "Seedling Request" and not ps.uses_seedling_requests():
			frappe.throw(_("This site does not take seedling requests (Propagation Settings). "
			               "Raise the batch for a propagation plan or as the unit's own."))

	def _planned_for(self):
		"""(farm, crop protocol version) this batch was planned for, where known."""
		farm = version = None
		plan = self.get("propagation_plan") or (
			frappe.db.get_value("Plant Consignment", self.plant_consignment, "propagation_plan")
			if self.plant_consignment else None)
		if plan and frappe.db.exists("Summer Flower Propagation Plan", plan):
			farm, version = frappe.db.get_value("Summer Flower Propagation Plan", plan,
			                                    ["farm", "protocol"])
		if not farm and self.seedling_request:
			farm = frappe.db.get_value("Seedling Request", self.seedling_request, "farm")
		return farm, version

	def set_method(self):
		"""The method this batch follows, and where on it the batch starts."""
		form = self._arrived_as()
		if self.docstatus == 0:
			if not self.propagation_protocol and not self.propagation_method:
				farm, version = self._planned_for()
				self.propagation_protocol, self.propagation_method = pm.choose(
					self.variety, form, self.start_date, farm, version)
			if self.propagation_protocol:
				p = frappe.db.get_value(
					"Propagation Protocol", self.propagation_protocol,
					["variety", "route", "rootstock_variety", "rooting_hormone",
					 "hormone_concentration", "rooting_medium"], as_dict=True)
				if p.variety != self.variety:
					frappe.throw(_("Protocol {0} is for {1}, not {2}.").format(
						frappe.bold(self.propagation_protocol), frappe.bold(p.variety),
						frappe.bold(self.variety)))
				self.propagation_method = p.route
				for field in ("rootstock_variety", "rooting_hormone",
				              "hormone_concentration", "rooting_medium"):
					if not self.get(field) and p.get(field):
						self.set(field, p.get(field))
			from upande_propagation import prop_settings as ps

			if ps.on("require_protocol") and not self.propagation_protocol:
				frappe.throw(_("{0} has no active propagation protocol. Create one, or switch off "
				               "'Batches need an active protocol' in Propagation Settings.").format(
					frappe.bold(self.variety)))
			if self.current_stage != COMPLETED and \
					pm.stage_index(self.current_stage, pm.plan_of(self)) < 0:
				self.current_stage = pm.first_stage(pm.plan_of(self), form)

	def set_material_needed(self):
		"""Plants wanted at the farm: what to put in, and the stems to get it from."""
		from upande_propagation import prop_settings as ps

		if not cint(self.plants_wanted) or not ps.on("use_plants_wanted"):
			self.stems_needed = 0
			return
		need = pm.material_for(pm.plan_of(self), self.plants_wanted)
		self.stems_needed = need["stems"]
		if self.docstatus == 0:
			self.total_cuttings_planned = need["put_in"]

	def fill_materials(self):
		"""The protocol's inputs, scaled to the plants this batch puts in.

		A row already requested keeps its quantity; anything added by hand stays."""
		from upande_propagation import prop_settings as ps

		if self.docstatus != 0 or not ps.on("materials_from_bom"):
			return
		if self.propagation_protocol:
			self.bom = frappe.db.get_value("Propagation Protocol", self.propagation_protocol, "bom")
		issue_from = ps.value("default_issue_warehouse")
		for need in pm.inputs_for(self.bom, self.total_cuttings_planned):
			row = next((r for r in self.get("materials") or [] if r.item_code == need["item_code"]), None)
			if row:
				if not flt(row.requested_qty):
					row.qty = need["qty"]
				row.warehouse = row.warehouse or need["warehouse"] or issue_from
			else:
				self.append("materials", {"item_code": need["item_code"], "item_name": need["item_name"],
				                          "uom": need["uom"], "qty": need["qty"],
				                          "warehouse": need["warehouse"] or issue_from
				                          or self.propagation_unit})

	def set_variety_name(self):
		if self.variety and not self.variety_name:
			self.variety_name = frappe.db.get_value("Item", self.variety, "item_name")

	def set_batch_title(self):
		# title_field is `batch_title`, not `title`, so Frappe's set_title_field()
		# never interpolated its {braced} default — it is built here instead.
		variety = self.variety_name or self.variety or ""
		title = _("Batch {0}/{1}").format(cint(self.iso_week), cint(self.iso_year))
		self.batch_title = f"{title} - {variety}" if variety else title

	def validate_sources(self):
		if self.mother_block:
			block = frappe.db.get_value(
				"Mother Block", self.mother_block, ["variety", "status"], as_dict=True
			)
			if self.variety and block.variety and block.variety != self.variety:
				frappe.throw(
					_("Mother Block {0} carries variety {1}, not {2}.").format(
						frappe.bold(self.mother_block),
						frappe.bold(block.variety),
						frappe.bold(self.variety),
					)
				)
			if block.status != "Active" and self.is_new():
				frappe.throw(
					_("Mother Block {0} is {1} and cannot supply cuttings.").format(
						frappe.bold(self.mother_block), frappe.bold(block.status)
					)
				)

		if self.seedling_request:
			docstatus = cint(frappe.db.get_value("Seedling Request", self.seedling_request, "docstatus"))
			if docstatus == 0:
				frappe.throw(
					_("Seedling Request {0} is a draft. Submit it before propagating against it.").format(
						frappe.bold(self.seedling_request)
					)
				)
			if docstatus == 2:
				frappe.throw(
					_("Seedling Request {0} is cancelled.").format(frappe.bold(self.seedling_request))
				)

		if pm.needs_rootstock(self.propagation_method):
			if not self.rootstock_variety:
				frappe.throw(
					_("Rootstock Variety is required for {0}.").format(frappe.bold(self.propagation_method))
				)
		else:
			self.rootstock_variety = None
			self.grafting_success_count = 0
			self.grafting_failure_count = 0

	def validate_quantities(self):
		if cint(self.total_cuttings_planned) <= 0:
			frappe.throw(_("Total Cuttings Planned must be greater than zero."))

		for fieldname in (
			"grade_a_count",
			"grade_b_count",
			"cull_count",
			"grafting_success_count",
			"grafting_failure_count",
		):
			if cint(self.get(fieldname)) < 0:
				frappe.throw(_("{0} cannot be negative.").format(_(self.meta.get_label(fieldname))))

		graded = cint(self.grade_a_count) + cint(self.grade_b_count) + cint(self.cull_count)
		survived = cint(self.total_survived)
		if survived and graded > survived:
			frappe.msgprint(
				_("Graded seedlings ({0}) exceed the {1} recorded as surviving.").format(graded, survived),
				alert=True,
			)

	def open_initial_stage(self):
		"""On submit, open the first pipeline stage so a batch is never stageless."""
		if self.docstatus != 1 or self.stages:
			return
		self.append(
			"stages",
			{
				"stage": self.current_stage or pm.sequence(pm.plan_of(self))[0],
				"start_date": self.start_date or today(),
				"qty_entered": cint(self.total_cuttings_received) or cint(self.total_cuttings_planned),
				"moved_by": frappe.session.user,
			},
		)

	def validate_stages(self):
		expected = pm.expected_days(pm.plan_of(self))
		seen = set()
		for row in self.stages:
			if row.stage in seen:
				frappe.throw(_("Stage {0} is listed more than once.").format(frappe.bold(row.stage)))
			seen.add(row.stage)

			row.expected_days = cint(expected.get(row.stage))

			if row.end_date and row.start_date and getdate(row.end_date) < getdate(row.start_date):
				frappe.throw(_("Row #{0}: End Date cannot be before Start Date.").format(row.idx))
			if row.start_date:
				until = getdate(row.end_date) if row.end_date else getdate(today())
				row.days_in_stage = max(0, date_diff(until, getdate(row.start_date)))
			if cint(row.qty_entered) and cint(row.qty_exited) > cint(row.qty_entered):
				frappe.throw(_("Row #{0}: Qty Exited cannot exceed Qty Entered.").format(row.idx))

	def calculate_grafting_rate(self):
		attempts = cint(self.grafting_success_count) + cint(self.grafting_failure_count)
		self.grafting_success_rate = (
			flt(cint(self.grafting_success_count) * 100.0 / attempts, 2) if attempts else 0.0
		)

	def calculate_costs(self):
		self.total_cost = flt(self.material_cost) + flt(self.royalty_cost) + flt(self.labour_cost)
		survived = cint(self.total_survived)
		dispatched = cint(self.total_dispatched)
		self.cost_per_surviving_seedling = flt(self.total_cost / survived, 2) if survived else 0.0
		self.cost_per_dispatched_seedling = flt(self.total_cost / dispatched, 2) if dispatched else 0.0


# ---------------------------------------------------------------------- rollups


def get_expected_days(method=None):
	"""Expected days per stage: the method's, else Propagation Settings'."""
	return pm.expected_days(method)


def recalculate_batch(batch_name, update_seedling_request=True):
	"""Recompute every derived number on a batch from its source documents.

	Sources: Budwood Harvest (cuttings in), Daily Propagation Log (work done and
	mortality) and Seedling Dispatch (seedlings out).
	"""
	if not batch_name or not frappe.db.exists("Propagation Batch", batch_name):
		return

	batch = frappe.get_doc("Propagation Batch", batch_name)

	received = sum(
		cint(row.number_of_stems)
		for row in frappe.get_all(
			"Budwood Harvest",
			filters={"propagation_batch": batch_name, "docstatus": 1},
			fields=["number_of_stems"],
		)
	)

	# Material that was BOUGHT arrives on a Plant Consignment, not on a Budwood
	# Harvest -- nobody cut it off a mother block here. Counting only harvested
	# stems left every bought-in batch at zero survived and zero available, so
	# roots and plantlets could be received, receipted and benched and then
	# never dispatched to the farm: the whole bought-in route dead-ended at the
	# bench. What the consignment put on the bench is material received.
	if not received and batch.plant_consignment:
		received = cint(batch.total_cuttings_planned)

	logs = frappe.get_all(
		"Daily Propagation Log",
		filters={"propagation_batch": batch_name},
		fields=["activity_type", "qty_done_today", "mortality_today"],
	)
	mortality = sum(cint(log.mortality_today) for log in logs)
	adds = {a.name for a in pm.activities() if cint(a.get("adds_plants"))}
	refilled = sum(cint(log.qty_done_today) for log in logs if log.activity_type in adds)
	stems_cut = sum(cint(log.qty_done_today) for log in logs if log.activity_type == "Cutting")

	# What was put in is the truth once logged -- cuttings taken, seeds sown,
	# plantlets stuck, whichever the method counts first -- otherwise the stems
	# booked in from the mother blocks.
	actual = 0
	for activity in pm.count_activities(pm.plan_of(batch)):
		actual = sum(cint(log.qty_done_today) for log in logs if log.activity_type == activity)
		if actual:
			break
	actual = actual or received

	dispatched = sum(
		cint(row.qty_dispatched)
		for row in frappe.get_all(
			"Seedling Dispatch",
			filters={"propagation_batch": batch_name, "docstatus": 1},
			fields=["qty_dispatched"],
		)
	)

	base = actual or received
	# A refill puts plants back where others died; they stand like the rest.
	survived = max(0, base + refilled - mortality)
	available = max(0, survived - dispatched)

	denominator = base or cint(batch.total_cuttings_planned)
	success_rate = flt(survived * 100.0 / denominator, 2) if denominator else 0.0

	total_cost = flt(batch.material_cost) + flt(batch.royalty_cost) + flt(batch.labour_cost)

	batch.db_set(
		{
			"total_cuttings_received": received,
			"total_cuttings_actual": actual,
			"total_mortality": mortality,
			"total_refilled": refilled,
			"total_stems_cut": stems_cut,
			"total_survived": survived,
			"total_dispatched": dispatched,
			"available_to_dispatch": available,
			"success_rate": success_rate,
			"total_cost": total_cost,
			"cost_per_surviving_seedling": flt(total_cost / survived, 2) if survived else 0.0,
			"cost_per_dispatched_seedling": flt(total_cost / dispatched, 2) if dispatched else 0.0,
		},
		update_modified=False,
		notify=True,
	)

	refresh_log_running_totals(batch_name)

	if update_seedling_request and batch.seedling_request:
		update_request(batch.seedling_request)


def refresh_log_running_totals(batch_name):
	"""Rewrite cumulative_qty / surviving_qty on every log of a batch.

	Editing or deleting an early log shifts the running totals of every later
	one, so they are always recomputed as a set.

	`cumulative_qty` is the running total of that activity. `surviving_qty` is
	the population still alive, so it counts one base activity only — counting
	every activity would tally the same seedlings several times over and would
	not reconcile with the batch's own total_survived.
	"""
	logs = frappe.get_all(
		"Daily Propagation Log",
		filters={"propagation_batch": batch_name},
		fields=["name", "activity_type", "qty_done_today", "mortality_today"],
		order_by="log_date asc, creation asc",
	)
	if not logs:
		return

	method = pm.plan_of(frappe.db.get_value(
		"Propagation Batch", batch_name, ["propagation_protocol", "propagation_method"], as_dict=True))
	logged = {log.activity_type for log in logs}
	base_activity = next((a for a in pm.count_activities(method) if a in logged), None)
	fallback_base = cint(frappe.db.get_value("Propagation Batch", batch_name, "total_cuttings_received"))

	adds = {a.name for a in pm.activities() if cint(a.get("adds_plants"))}
	per_activity = {}
	base = 0
	mortality_so_far = 0
	for log in logs:
		cumulative = per_activity.get(log.activity_type, 0) + cint(log.qty_done_today)
		per_activity[log.activity_type] = cumulative
		if log.activity_type == base_activity:
			base += cint(log.qty_done_today)
		if log.activity_type in adds:
			mortality_so_far -= cint(log.qty_done_today)
		mortality_so_far += cint(log.mortality_today)

		frappe.db.set_value(
			"Daily Propagation Log",
			log.name,
			{
				"cumulative_qty": cumulative,
				"surviving_qty": max(0, (base or fallback_base) - mortality_so_far),
			},
			update_modified=False,
		)


def update_request(seedling_request):
	from upande_propagation.upande_propagation.doctype.seedling_request.seedling_request import (
		update_fulfilment,
	)

	update_fulfilment(seedling_request)


def count_put_in(batch_name, activity):
	"""A stage holds what its count logs add up to.

	399 stuck yesterday and 101 today is 500 in the stage, not 101: every log of
	the count adds to it. The stage the count belongs to is the protocol's, or
	the one the batch is at for a count no stage owns. The stage the plants came
	from cannot have let out more than it held."""
	batch = frappe.get_doc("Propagation Batch", batch_name)
	plan = pm.plan_of(batch)
	stage = pm.activity_stage(activity, plan) or batch.current_stage
	# Stems cut off a motherstock are not plants in the stage.
	if activity == "Cutting" and pm.stage_index(stage, plan) > 0:
		return
	total = cint(frappe.db.sql(
		"""select sum(qty_done_today) from `tabDaily Propagation Log`
		where propagation_batch=%s and activity_type=%s""", (batch_name, activity))[0][0])
	rows = list(batch.stages or [])
	row = next((r for r in reversed(rows) if r.stage == stage), None)
	if not row or not total or cint(row.qty_entered) == total:
		return
	added = total - cint(row.qty_entered)
	row.qty_entered = total
	if row.end_date:
		# A late lift into pots on a motherstock already being cut: the plants
		# go straight through the closed stage into the one the batch is at.
		row.qty_exited = cint(row.qty_exited) + added
		after = rows[rows.index(row) + 1] if rows.index(row) + 1 < len(rows) else None
		if after:
			after.qty_entered = cint(after.qty_entered) + added
	before = rows[rows.index(row) - 1] if rows.index(row) > 0 else None
	if before and before.end_date:
		before.qty_exited = min(total, cint(before.qty_entered)) if cint(before.qty_entered) else total
	batch.flags.ignore_permissions = True
	batch.save()


def add_to_stage(batch_name, qty):
	"""Refilled plants join the stage the batch is at."""
	batch = frappe.get_doc("Propagation Batch", batch_name)
	row = next((r for r in batch.stages if r.stage == batch.current_stage and not r.end_date), None)
	if not row or cint(qty) <= 0:
		return
	row.qty_entered = cint(row.qty_entered) + cint(qty)
	batch.flags.ignore_permissions = True
	batch.save()


def maybe_advance_stage(batch_name, stage, on_date=None, qty=None):
	"""Move a batch forward to `stage` if it is not already there or beyond."""
	if not stage:
		return

	batch = frappe.get_doc("Propagation Batch", batch_name)
	if batch.docstatus != 1 or batch.current_stage == COMPLETED:
		return
	method = pm.plan_of(batch)
	if pm.stage_index(stage, method) <= pm.stage_index(batch.current_stage, method):
		return

	_move_to_stage(batch, stage, on_date=on_date, qty=qty)
	batch.flags.ignore_permissions = True
	batch.save()


def _move_to_stage(batch, stage, on_date=None, qty=None, notes=None):
	on_date = getdate(on_date or today())

	open_row = None
	for row in batch.stages:
		if row.stage == batch.current_stage and not row.end_date:
			open_row = row
			break

	moving_qty = cint(qty) if qty is not None else cint(batch.total_survived)
	# A count can be of something other than the plants -- stems cut off a
	# motherstock -- and never moves more plants than the stage holds.
	if open_row and cint(open_row.qty_entered) and moving_qty > cint(open_row.qty_entered):
		moving_qty = cint(open_row.qty_entered)
	if open_row:
		open_row.end_date = on_date
		open_row.qty_exited = moving_qty or cint(open_row.qty_entered)
		if notes:
			open_row.notes = notes

	existing = next((row for row in batch.stages if row.stage == stage), None)
	if existing:
		existing.start_date = existing.start_date or on_date
		existing.end_date = None
		existing.qty_entered = moving_qty or cint(existing.qty_entered)
	else:
		batch.append(
			"stages",
			{
				"stage": stage,
				"start_date": on_date,
				"qty_entered": moving_qty or cint(batch.total_cuttings_actual),
				"moved_by": frappe.session.user,
				"notes": notes,
			},
		)

	batch.current_stage = stage


# ----------------------------------------------------------------- desk actions


@frappe.whitelist()
def advance_stage(batch, stage=None, qty=None, notes=None):
	"""Move a batch to the next stage, or to an explicitly named later stage."""
	doc = frappe.get_doc("Propagation Batch", batch)
	doc.check_permission("write")

	if doc.docstatus != 1:
		frappe.throw(_("Submit the batch before advancing its stage."))
	if doc.current_stage == COMPLETED:
		frappe.throw(_("Batch {0} is already completed.").format(frappe.bold(batch)))

	method = pm.plan_of(doc)
	seq = pm.sequence(method)
	current = pm.stage_index(doc.current_stage, method)
	if stage:
		if pm.stage_index(stage, method) < 0:
			frappe.throw(_("{0} is not a stage of {1}.").format(
				frappe.bold(stage), frappe.bold(doc.propagation_protocol or doc.propagation_method
				                                or _("this batch"))))
		if pm.stage_index(stage, method) <= current:
			frappe.throw(
				_("{0} is not ahead of the current stage {1}.").format(
					frappe.bold(stage), frappe.bold(doc.current_stage)
				)
			)
		target = stage
	else:
		if current >= len(seq) - 1:
			frappe.throw(_("Batch is at the last stage. Use Complete Batch to close it."))
		target = seq[current + 1]

	_move_to_stage(doc, target, qty=qty, notes=notes)
	doc.save()
	return doc.current_stage


@frappe.whitelist()
def complete_batch(batch):
	"""Close the open stage and mark the batch Completed."""
	doc = frappe.get_doc("Propagation Batch", batch)
	doc.check_permission("write")

	if doc.docstatus != 1:
		frappe.throw(_("Submit the batch before completing it."))
	if doc.current_stage == COMPLETED:
		return doc.current_stage

	for row in doc.stages:
		if not row.end_date:
			row.end_date = today()
			row.qty_exited = cint(row.qty_exited) or cint(doc.total_survived)
			if cint(row.qty_entered):
				row.qty_exited = min(cint(row.qty_exited), cint(row.qty_entered))

	doc.current_stage = COMPLETED
	doc.save()
	return doc.current_stage


@frappe.whitelist()
def recalculate(batch):
	doc = frappe.get_doc("Propagation Batch", batch)
	doc.check_permission("write")
	recalculate_batch(batch)
	return True
