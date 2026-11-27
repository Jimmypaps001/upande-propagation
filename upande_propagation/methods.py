# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""How a crop is propagated, read from set-up records instead of code.

	Propagation Stage      a step plants pass through (Sowing, Rooting, Grafting...)
	Propagation Activity   work written on a Daily Propagation Log
	Propagation Method     the ordered stages one way of raising a crop goes through,
	                       with days, losses and the count that moves a batch on

A batch follows its method. A batch with no method -- every one raised before
methods existed -- follows the old rose ladder, so nothing already on a bench
changes meaning.
"""

import frappe
from frappe.utils import cint, flt

COMPLETED = "Completed"

# The rose ladder the app shipped with. Batches without a method still use it.
LEGACY_SEQUENCE = (
	"Cutting", "Sticking", "Callusing", "Rooting",
	"Nursery", "Hardening", "Ready for Dispatch",
)
LEGACY_FIRST_DISPATCHABLE = "Hardening"
LEGACY_ACTIVITY_STAGE = {
	"Cutting": "Cutting",
	"Sticking": "Sticking",
	"Germination Count": "Rooting",
	"Nursery Count": "Nursery",
	"Hardening Count": "Hardening",
	"Dispatch Count": "Ready for Dispatch",
}
LEGACY_GRAFTED = ("Grafting (T-bud)", "Grafting (Splice)", "Stenting")


def _rows(method):
	if not method or not frappe.db.exists("Propagation Method", method):
		return []
	return frappe.get_cached_doc("Propagation Method", method).get("stages") or []


def sequence(method=None):
	"""The stages a batch on this method passes through, in order."""
	rows = _rows(method)
	return [r.stage for r in rows] if rows else list(LEGACY_SEQUENCE)


def stage_index(stage, method=None):
	try:
		return sequence(method).index(stage)
	except ValueError:
		return -1


def next_stage(stage, method=None):
	seq = sequence(method)
	i = stage_index(stage, method)
	return seq[i + 1] if 0 <= i < len(seq) - 1 else None


def dispatchable(stage, method=None):
	"""Whether plants at this stage may leave for the farm."""
	if not stage or stage == COMPLETED:
		return stage == COMPLETED
	rows = _rows(method)
	if rows:
		first = next((i for i, r in enumerate(rows) if cint(r.can_dispatch)), None)
		here = stage_index(stage, method)
		return first is not None and here >= first
	return stage_index(stage) >= stage_index(LEGACY_FIRST_DISPATCHABLE)


def first_dispatchable(method=None):
	rows = _rows(method)
	if rows:
		return next((r.stage for r in rows if cint(r.can_dispatch)), None)
	return LEGACY_FIRST_DISPATCHABLE


def expected_days(method=None):
	"""Days expected at each stage: the method's, else Propagation Settings'."""
	out = {}
	try:
		settings = frappe.get_cached_doc("Propagation Settings")
		out = {r.stage: cint(r.expected_days) for r in (settings.stage_durations or []) if r.stage}
	except frappe.DoesNotExistError:
		pass
	for name, days in frappe.get_all("Propagation Stage", fields=["name", "default_days"],
	                                 as_list=True):
		if cint(days) and not out.get(name):
			out[name] = cint(days)
	for r in _rows(method):
		if cint(r.days):
			out[r.stage] = cint(r.days)
	return out


def activity_stage(activity, method=None):
	"""The stage a log of this activity says the batch has reached, or None."""
	rows = _rows(method)
	if rows:
		return next((r.stage for r in rows if r.count_activity == activity), None)
	return LEGACY_ACTIVITY_STAGE.get(activity)


def activities():
	"""Every activity that can be logged, with what it does."""
	if not frappe.db.table_exists("Propagation Activity"):
		return []
	return frappe.get_all(
		"Propagation Activity", filters={"disabled": 0},
		fields=["name", "starts_count", "always_allowed", "is_scouting", "records_losses"],
		order_by="creation asc")


def in_method(activity, method=None):
	"""Whether this method has any use for the activity at all."""
	act = frappe.db.get_value("Propagation Activity", activity,
	                          ["always_allowed", "starts_count"], as_dict=True) or {}
	if cint(act.get("always_allowed")):
		return True
	rows = _rows(method)
	if not rows:
		return True
	return any(r.count_activity == activity for r in rows)


def count_activities(method=None):
	"""Activities that count what is put in, earliest in the method first.

	Cuttings taken, seeds sown, plantlets stuck -- whichever the method logs
	first is the number survival is worked from.
	"""
	starts = {a.name for a in activities() if cint(a.starts_count)}
	rows = _rows(method)
	if rows:
		ordered = [r.count_activity for r in rows if r.count_activity in starts]
		rest = sorted(starts - set(ordered))
		return ordered + rest
	return ["Cutting", "Sticking"] + sorted(starts - {"Cutting", "Sticking"})


def needs_rootstock(method):
	if not method:
		return False
	if frappe.db.exists("Propagation Method", method):
		return bool(cint(frappe.get_cached_value("Propagation Method", method, "needs_rootstock")))
	return method in LEGACY_GRAFTED


def _group_line(item_group):
	"""The item group and every group above it, nearest first."""
	line = []
	g = item_group
	while g and g not in line:
		line.append(g)
		g = frappe.get_cached_value("Item Group", g, "parent_item_group")
	return line


def method_for(variety=None, arrives_as=None):
	"""The method a new batch of this variety should follow.

	The most specific set-up wins: one made for the variety, then for its crop
	(the item group, or any group above it), then a site-wide default. Material
	that arrived in a given form prefers a method made for that form.
	"""
	if not frappe.db.table_exists("Propagation Method"):
		return None
	methods = frappe.get_all(
		"Propagation Method", filters={"disabled": 0},
		fields=["name", "variety", "item_group", "arrives_as", "is_default"])
	if not methods:
		return None
	group = frappe.get_cached_value("Item", variety, "item_group") if variety else None
	line = _group_line(group)

	def rank(m):
		if m.variety:
			if m.variety != variety:
				return None
			where = 0
		elif m.item_group:
			if m.item_group not in line:
				return None
			where = 1 + line.index(m.item_group)
		else:
			where = 100
		if m.arrives_as and m.arrives_as != arrives_as:
			return None
		form = 0 if (arrives_as and m.arrives_as == arrives_as) else 1
		return (where, form, 0 if cint(m.is_default) else 1, m.name)

	ranked = sorted((r, m.name) for m in methods if (r := rank(m)) is not None)
	return ranked[0][1] if ranked else None


def first_stage(method=None, arrives_as=None):
	"""Where a new batch starts.

	Bought-in material has had some work done before it arrived: a rooted
	cutting has been stuck, a plant has been through the nursery. The batch
	starts at the first stage of its method that is still to be done.
	"""
	seq = sequence(method)
	if not arrives_as:
		return seq[0]
	wanted = {
		"Tissue Culture": ("Sticking", "Deflasking", "Acclimatisation"),
		"Unrooted Cuttings": ("Sticking",),
		"Rooted Cuttings": ("Rooting",),
		"Roots": ("Rooting",),
		"Plants": ("Nursery", "Hardening"),
		"Seeds": ("Sowing",),
	}.get(arrives_as, ())
	for stage in seq:
		if stage in wanted:
			return stage
	return seq[0]


def display_order():
	"""Every stage in the order the dashboards list them."""
	if not frappe.db.table_exists("Propagation Stage"):
		return list(LEGACY_SEQUENCE)
	names = frappe.get_all("Propagation Stage", filters={"name": ["!=", COMPLETED]},
	                       pluck="name", order_by="sort_order asc, name asc")
	return names or list(LEGACY_SEQUENCE)


def summary(method):
	"""Totals of a method: days start to ready and plants surviving."""
	rows = _rows(method)
	days, alive = 0, 100.0
	ready = first_dispatchable(method)
	for r in rows:
		alive *= (100.0 - flt(r.loss_pct)) / 100.0
		if r.stage == ready:
			break
		days += cint(r.days)
	return {"days": days, "survival_pct": flt(alive, 2)}


@frappe.whitelist()
def method_details(method):
	"""A method's stages for the forms and the phone."""
	frappe.has_permission("Propagation Method", "read", throw=True)
	doc = frappe.get_cached_doc("Propagation Method", method)
	return {
		"method": doc.name, "crop": doc.item_group, "needs_rootstock": cint(doc.needs_rootstock),
		"stages": [{"stage": r.stage, "days": cint(r.days), "loss_pct": flt(r.loss_pct),
		            "counted_by": r.count_activity, "can_dispatch": cint(r.can_dispatch)}
		           for r in doc.stages],
		**summary(doc.name),
	}


@frappe.whitelist()
def stages_after(batch):
	"""The stages a batch can still move to, in order."""
	doc = frappe.get_doc("Propagation Batch", batch)
	doc.check_permission("read")
	seq = sequence(doc.propagation_method)
	i = stage_index(doc.current_stage, doc.propagation_method)
	return seq[i + 1:] if i >= 0 else seq


@frappe.whitelist()
def default_method(variety=None, plant_consignment=None):
	"""The method a new batch of this variety would follow, and its first stage."""
	frappe.has_permission("Propagation Batch", "read", throw=True)
	form = frappe.db.get_value("Plant Consignment", plant_consignment, "form") if plant_consignment else None
	method = method_for(variety, form)
	return {"method": method, "first_stage": first_stage(method, form)}
