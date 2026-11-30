# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""Are we on plan? Answered from what has arrived, before anything has grown.

A propagation plan says, week by week, what material is to arrive (tissue
culture, roots: units, and the plants each delivery is to hand to the farm)
and which week those plants are due at the farm. Once a delivery is in, its
units are known, so the plants it will hand over are known too -- at the
plan's own rate, the losses it planned for already in it:

	projected to the farm = units arrived x (plants planned / units planned)

Set against what each farm week was promised, that says whether the unit is
on plan the day the material comes in, not weeks later at dispatch. What was
actually delivered and the losses recorded so far stand beside it.

Rose plans are seedling requests: requested against dispatched, by when.
"""

import frappe
from frappe.utils import cint, flt, getdate, today

PLAN = "Summer Flower Propagation Plan"
TOLERANCE = 0.02  # within 2% is on plan


def _iso(d):
	if not d:
		return None
	y, w, _ = getdate(d).isocalendar()
	return "%s-W%02d" % (y, w)


def _verdict(promised, projected):
	if not promised:
		return {"status": "waiting", "by": 0, "pct": None}
	gap = cint(projected) - cint(promised)
	pct = round(gap * 100.0 / promised, 1)
	if abs(gap) <= promised * TOLERANCE:
		return {"status": "on plan", "by": gap, "pct": pct}
	return {"status": "ahead" if gap > 0 else "short", "by": gap, "pct": pct}


def plan_status(name):
	"""One plan: arrivals against the order, the farm weeks against the promise."""
	doc = frappe.get_doc(PLAN, name)
	on = getdate(today())
	arrivals, by_week = [], {}
	for r in doc.get("intake") or []:
		ordered, planned = cint(r.units), cint(r.plants)
		arrived = cint(r.actual_units)
		per_unit = (planned / ordered) if ordered else 0
		due = getdate(r.week_start_date) <= on if r.week_start_date else False
		# Arrived: what it will hand over at the plan's own rate. Not yet due:
		# the plan stands. Due and missing: nothing is coming from it.
		projected = round(arrived * per_unit) if arrived else (planned if not due else 0)
		arrivals.append({
			"week": r.week_iso or _iso(r.week_start_date), "form": r.form, "source": r.source,
			"ordered": ordered, "arrived": arrived, "state": r.state, "days_late": cint(r.days_late),
			"planned_plants": planned, "projected_plants": projected,
			"to_farm_week": _iso(r.deliver_on), "due": due,
		})
		key = _iso(r.deliver_on) or "—"
		w = by_week.setdefault(key, {"week": key, "promised": 0, "projected": 0, "delivered": 0})
		w["promised"] += planned
		w["projected"] += projected
	for r in doc.get("weeks") or []:
		key = _iso(r.deliver_on)
		if key and key in by_week:
			by_week[key]["delivered"] += cint(r.actual_plants)
	farm_weeks = sorted(by_week.values(), key=lambda x: x["week"])
	for w in farm_weeks:
		w.update(_verdict(w["promised"], w["projected"]))

	# The verdict as of today: the deliveries already due, and what they will make.
	due = [a for a in arrivals if a["due"]]
	promised_due = sum(a["planned_plants"] for a in due)
	projected_due = sum(a["projected_plants"] for a in due)
	totals = {
		"ordered": sum(a["ordered"] for a in arrivals),
		"arrived": sum(a["arrived"] for a in arrivals),
		"promised": sum(a["planned_plants"] for a in arrivals),
		"projected": sum(a["projected_plants"] for a in arrivals),
		"delivered": cint(doc.get("plants_to_farm")),
		"lost": cint(doc.get("plants_lost")),
		"survival_so_far_pct": flt(doc.get("actual_survival_pct")) or None,
	}
	return {
		"plan": doc.name, "variety": doc.variety, "farm": doc.farm,
		"unit": doc.get("propagation_unit"), "season": doc.get("season"), "status": doc.status,
		"verdict": _verdict(promised_due, projected_due) if due else {"status": "waiting", "by": 0, "pct": None},
		"season_verdict": _verdict(totals["promised"], totals["projected"]),
		"totals": totals, "arrivals": arrivals, "farm_weeks": farm_weeks,
	}


def plans_for(unit=None, company=None):
	"""Live plans for this unit: those naming it, and those naming no unit in its company."""
	if not frappe.db.table_exists(PLAN):
		return []
	filters = {"docstatus": ["<", 2], "status": ["!=", "Rejected"]}
	rows = frappe.get_all(PLAN, filters=filters, fields=["name", "propagation_unit", "company"],
	                      order_by="modified desc")
	if unit:
		rows = [r for r in rows if r.propagation_unit == unit
		        or (not r.propagation_unit and (not company or r.company == company))]
	return [r.name for r in rows]


def requests_status(company=None):
	"""Seedling requests still open: requested, dispatched, by when."""
	if not frappe.db.table_exists("Seedling Request"):
		return []
	filters = {"docstatus": 1, "status": ["not in", ["Fulfilled", "Cancelled"]]}
	if company:
		filters["company"] = company
	on = getdate(today())
	out = []
	for r in frappe.get_all("Seedling Request", filters=filters,
	                        fields=["name", "farm", "required_by_date", "priority", "status",
	                                "total_qty_requested", "total_qty_dispatched"],
	                        order_by="required_by_date asc"):
		left = max(0, cint(r.total_qty_requested) - cint(r.total_qty_dispatched))
		out.append(dict(r, outstanding=left,
		                overdue=bool(r.required_by_date and getdate(r.required_by_date) < on and left)))
	return out
