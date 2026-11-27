# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import cint, flt, today

from upande_propagation import methods as pm


class PropagationProtocol(Document):
	def validate(self):
		if not self.route:
			self.route = pm.route_for(self.crop_type)
		if not self.route:
			frappe.throw(_("No route is set up for {0}. Create a Propagation Route for it first.")
			             .format(frappe.bold(self.crop_type)))
		route = frappe.get_cached_doc("Propagation Route", self.route)
		if route.crop_type and route.crop_type != self.crop_type:
			frappe.throw(_("{0} is a route for {1}, not {2}.").format(
				frappe.bold(self.route), frappe.bold(route.crop_type), frappe.bold(self.crop_type)))
		self.needs_rootstock = cint(route.needs_rootstock)
		self.from_stems = cint(route.get("from_stems"))
		self.has_rooting = cint(route.get("has_rooting"))
		if not self.from_stems:
			self.eyes_per_stem = 0
		if not self.has_rooting:
			self.rooting_hormone = self.hormone_concentration = self.rooting_medium = None
		if self.needs_rootstock and not self.rootstock_variety:
			frappe.throw(_("{0} is grafted. Choose the rootstock.").format(frappe.bold(self.route)))
		self.arrives_as = route.arrives_as
		self.follow_route(route)
		pm.check_stage_rows(self)
		grades = flt(self.grade_a_pct) + flt(self.grade_b_pct) + flt(self.cull_pct)
		if grades > 100.001:
			frappe.throw(_("Grade A, Grade B and Cull add up to {0}%, more than 100%.").format(
				flt(grades, 1)))
		if self.bom:
			ok = frappe.db.get_value("BOM", self.bom, ["docstatus", "is_active"], as_dict=True)
			if not ok or ok.docstatus != 1 or not ok.is_active:
				frappe.throw(_("{0} is not a submitted, active BOM.").format(frappe.bold(self.bom)))
		if self.status == "Active" and not self.effective_from:
			self.effective_from = today()

	def follow_route(self, route):
		"""The route's stages, in its order, with this variety's own figures kept."""
		mine = {r.stage: r for r in (self.stages or [])}
		rows = []
		for r in route.stages:
			had = mine.get(r.stage)
			if had:
				rows.append(had)
			else:
				rows.append(frappe._dict(stage=r.stage, weeks=r.weeks, loss_pct=r.loss_pct,
				                         count_activity=r.count_activity, can_dispatch=r.can_dispatch,
				                         fresh=1))
		if [r.stage for r in rows] == [r.stage for r in (self.stages or [])]:
			return
		self.set("stages", [])
		for r in rows:
			self.append("stages", {k: r.get(k) for k in (
				"stage", "weeks", "loss_pct", "count_activity", "can_dispatch", "plants_per_sqm")})

	def on_update(self):
		frappe.clear_document_cache("Propagation Protocol", self.name)
		if self.status == "Active":
			# One active protocol per variety, route and farm.
			for other in frappe.get_all("Propagation Protocol", filters={
					"variety": self.variety, "route": self.route, "status": "Active",
					"farm": self.farm or ["is", "not set"],
					"name": ["!=", self.name]}, pluck="name"):
				frappe.db.set_value("Propagation Protocol", other, "status", "Retired")
