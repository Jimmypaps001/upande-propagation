# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""Which propagation plan a delivery or a batch belongs to.

A delivery bought for a plan arrives on a purchase order the plan raised:

	Purchase Order -> Summer Flower Procurement Plan -> production plan
	              -> the Summer Flower Propagation Plan for this unit

Where the order says nothing, the variety's plan at the unit whose weeks
take in the arrival is the one it was planned for.

Finding a plan never limits anything. A batch can do more than its plan asked,
and a batch can be raised with no plan at all.
"""

import frappe
from frappe.utils import getdate

PLAN = "Summer Flower Propagation Plan"


def available():
	return frappe.db.table_exists(PLAN)


def _live(filters):
	return frappe.get_all(PLAN, filters=dict(filters, docstatus=["<", 2], status=["!=", "Rejected"]),
	                      fields=["name", "propagation_unit"], order_by="modified desc")


def _from_order(purchase_order, variety, unit):
	if not purchase_order or not frappe.db.has_column("Purchase Order", "custom_sf_procurement_plan"):
		return None
	procurement = frappe.db.get_value("Purchase Order", purchase_order, "custom_sf_procurement_plan")
	production = frappe.db.get_value("Summer Flower Procurement Plan", procurement,
	                                 "production_plan") if procurement else None
	if not production:
		return None
	plans = _live({"production_plan": production, "variety": variety}) or \
		_live({"production_plan": production})
	pick = [p for p in plans if unit and p.propagation_unit == unit] or plans
	return pick[0].name if pick else None


def _covering(variety, unit, on_date):
	"""The variety's plan whose sticking weeks take in this date, at this unit first."""
	on = getdate(on_date)
	tries = ([{"variety": variety, "propagation_unit": unit}] if unit else []) + [{"variety": variety}]
	for filters in tries:
		best = None
		for p in _live(filters):
			weeks = frappe.get_all("Summer Flower Propagation Week", filters={"parent": p.name},
			                       pluck="week_start_date")
			weeks = [getdate(w) for w in weeks if w]
			if not weeks:
				continue
			lo, hi = min(weeks), max(weeks)
			if lo <= on <= hi:
				return p.name
			gap = min(abs((on - lo).days), abs((on - hi).days))
			if best is None or gap < best[0]:
				best = (gap, p.name)
		if best and best[0] <= 56:
			return best[1]
	return None


def plan_for(variety, unit=None, on_date=None, purchase_order=None):
	if not (available() and variety):
		return None
	return (_from_order(purchase_order, variety, unit)
	        or _covering(variety, unit, on_date or frappe.utils.today()))


def link_consignment(doc, method=None):
	"""Plant Consignment validate: name the plan it was bought for, if it does not."""
	if doc.get("propagation_plan") or not available():
		return
	from upande_propagation import prop_settings as ps

	if not ps.on("link_consignments_to_plans") or not ps.uses_production_planning():
		return
	doc.propagation_plan = plan_for(doc.variety, doc.warehouse, doc.arrival_date,
	                                doc.purchase_order)
