# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""How a crop is propagated, read from set-up records instead of code.

	Propagation Stage      a step plants pass through (Sowing, Rooting, Grafting...)
	Propagation Activity   work written on a Daily Propagation Log
	Propagation Route      the ordered stages a crop type goes through, with
	                       default weeks, losses and the count belonging to each
	Propagation Protocol   one variety on its crop type's route: the variety's
	                       own weeks, losses, density, grades and inputs

A batch follows its variety's active protocol; without one, the route; without
a route -- every batch raised before routes existed -- the old rose ladder, so
nothing already on a bench changes meaning.

Most functions here take a `plan`: the name of a protocol or of a route,
whichever the batch follows (see plan_of).
"""

import math

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate, today

COMPLETED = "Completed"

# The rose ladder the app shipped with. Batches without a route still use it.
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

PROTOCOL = "Propagation Protocol"
ROUTE = "Propagation Route"
# Cuttings off a motherstock are rooted on this route, and only by sticking them.
CUTTINGS_ROUTE = "Motherstock Cuttings"


def _exists(doctype, name):
	return bool(name) and frappe.db.table_exists(doctype) and bool(frappe.db.exists(doctype, name))


def _rows(plan):
	"""The stage rows of a protocol or a route."""
	for doctype in (PROTOCOL, ROUTE):
		if _exists(doctype, plan):
			return frappe.get_cached_doc(doctype, plan).get("stages") or []
	return []


def plan_of(doc):
	"""What a batch follows: its protocol, else its route."""
	return doc.get("propagation_protocol") or doc.get("propagation_method")


def sequence(plan=None):
	"""The stages a batch on this plan passes through, in order."""
	rows = _rows(plan)
	return [r.stage for r in rows] if rows else list(LEGACY_SEQUENCE)


def stage_index(stage, plan=None):
	try:
		return sequence(plan).index(stage)
	except ValueError:
		return -1


def dispatchable(stage, plan=None):
	"""Whether plants at this stage may leave for the farm."""
	if not stage or stage == COMPLETED:
		return stage == COMPLETED
	rows = _rows(plan)
	if rows:
		first = next((i for i, r in enumerate(rows) if cint(r.can_dispatch)), None)
		return first is not None and stage_index(stage, plan) >= first
	return stage_index(stage) >= stage_index(LEGACY_FIRST_DISPATCHABLE)


def first_dispatchable(plan=None):
	rows = _rows(plan)
	if rows:
		return next((r.stage for r in rows if cint(r.can_dispatch)), None)
	return LEGACY_FIRST_DISPATCHABLE


def expected_days(plan=None):
	"""Days expected at each stage: the plan's weeks, else Settings, else the stage's."""
	out = {}
	if frappe.db.table_exists("Propagation Stage"):
		for name, weeks in frappe.get_all("Propagation Stage", fields=["name", "default_weeks"],
		                                  as_list=True):
			if cint(weeks):
				out[name] = cint(weeks) * 7
	try:
		settings = frappe.get_cached_doc("Propagation Settings")
		out.update({r.stage: cint(r.expected_days) for r in (settings.stage_durations or [])
		            if r.stage and cint(r.expected_days)})
	except frappe.DoesNotExistError:
		pass
	# A protocol or route says how long each of its stages takes, 0 included.
	for r in _rows(plan):
		out[r.stage] = cint(r.weeks) * 7
	return out


def activity_stage(activity, plan=None):
	"""The stage a log of this activity belongs to, or None."""
	rows = _rows(plan)
	if rows:
		return next((r.stage for r in rows if r.count_activity == activity), None)
	return LEGACY_ACTIVITY_STAGE.get(activity)


def activities():
	"""Every activity that can be logged, with what it does."""
	if not frappe.db.table_exists("Propagation Activity"):
		return []
	return frappe.get_all(
		"Propagation Activity", filters={"disabled": 0},
		fields=["name", "starts_count", "always_allowed", "is_scouting", "records_losses",
		        "adds_plants"],
		order_by="creation asc")


def in_plan(activity, plan=None):
	"""Whether this plan has any use for the activity at all."""
	if cint(frappe.db.get_value("Propagation Activity", activity, "always_allowed")):
		return True
	rows = _rows(plan)
	if not rows:
		return True
	return any(r.count_activity == activity for r in rows)


def count_activities(plan=None):
	"""Activities that count what is put in, earliest in the plan first.

	Cuttings taken, seeds sown, plantlets stuck -- whichever the plan logs
	first is the number survival is worked from.
	"""
	starts = {a.name for a in activities() if cint(a.starts_count)}
	rows = _rows(plan)
	if rows:
		ordered = [r.count_activity for r in rows if r.count_activity in starts]
		return ordered + sorted(starts - set(ordered))
	return ["Cutting", "Sticking"] + sorted(starts - {"Cutting", "Sticking"})


def needs_rootstock(route):
	if not route:
		return False
	if _exists(ROUTE, route):
		return bool(cint(frappe.get_cached_value(ROUTE, route, "needs_rootstock")))
	return route in LEGACY_GRAFTED


# --------------------------------------------------------------- choosing
def protocol_for(variety, arrives_as=None, on_date=None, farm=None, version=None):
	"""The active protocol for a variety.

	One made from the crop protocol version the material was planned on comes
	first, then one for the farm, then one for any farm; within those, one made
	for how the material arrived.
	"""
	if not variety or not frappe.db.table_exists(PROTOCOL):
		return None
	rows = frappe.get_all(PROTOCOL, filters={"variety": variety, "status": "Active",
	                                         "route": ["!=", CUTTINGS_ROUTE]},
	                      fields=["name", "arrives_as", "effective_from", "farm", "source_version"],
	                      order_by="effective_from desc, modified desc")
	on = getdate(on_date or today())
	rows = [r for r in rows if not r.effective_from or getdate(r.effective_from) <= on] or rows
	for narrow in ((lambda r: version and r.source_version == version),
	               (lambda r: farm and r.farm == farm),
	               (lambda r: not r.farm)):
		if any(narrow(r) for r in rows):
			rows = [r for r in rows if narrow(r)]
			break
	if arrives_as:
		exact = [r for r in rows if r.arrives_as == arrives_as]
		if exact:
			return exact[0].name
		rows = [r for r in rows if not r.arrives_as]
	return rows[0].name if rows else None


@frappe.whitelist()
def route_for(crop_type=None, arrives_as=None):
	"""The default route for a crop type: its own, else one for any crop."""
	if not frappe.db.table_exists(ROUTE):
		return None
	routes = frappe.get_all(ROUTE, filters={"disabled": 0},
	                        fields=["name", "crop_type", "arrives_as", "is_default"])

	# A default beats a route merely made for the crop; the crop's own beats
	# one for any crop; one made for how the material arrived beats the rest.
	def rank(r):
		if r.crop_type and r.crop_type != crop_type:
			return None
		if arrives_as and r.arrives_as and r.arrives_as != arrives_as:
			return None
		return (0 if cint(r.is_default) else 1,
		        0 if r.crop_type else 1,
		        0 if (arrives_as and r.arrives_as == arrives_as) else 1, r.name)

	ranked = sorted((k, r.name) for r in routes if (k := rank(r)) is not None)
	return ranked[0][1] if ranked else None


def first_stage(plan=None, arrives_as=None):
	"""Where a new batch starts.

	Bought-in material has had some work done before it arrived: a rooted
	cutting has been stuck, a plant has been through the nursery. The batch
	starts at the first stage of its plan that is still to be done.
	"""
	seq = sequence(plan)
	wanted = {
		"Tissue Culture": ("Sticking", "Deflasking", "Acclimatisation"),
		"Unrooted Cuttings": ("Sticking",),
		"Rooted Cuttings": ("Rooting",),
		"Roots": ("Rooting",),
		"Plants": ("Nursery", "Hardening"),
		"Seeds": ("Sowing",),
	}.get(arrives_as or "", ())
	return next((s for s in seq if s in wanted), seq[0])


def choose(variety, arrives_as=None, on_date=None, farm=None, version=None):
	"""(protocol, route) a new batch of this variety follows."""
	protocol = protocol_for(variety, arrives_as, on_date, farm, version)
	if protocol:
		return protocol, frappe.db.get_value(PROTOCOL, protocol, "route")
	route = route_for(None, arrives_as)
	made_for_it = bool(arrives_as) and route and \
		frappe.db.get_value(ROUTE, route, "arrives_as") == arrives_as
	if arrives_as and not made_for_it:
		# The crop is not known without a protocol, but a route made for what
		# arrived (tissue culture, rooted cuttings) is specific enough.
		for_form = frappe.get_all(ROUTE, filters={"arrives_as": arrives_as, "disabled": 0},
		                          pluck="name", order_by="is_default desc, name asc", limit=1)
		if for_form:
			route, made_for_it = for_form[0], True
	if not made_for_it:
		from upande_propagation import prop_settings as ps

		route = ps.value("default_route") or route
	return None, route


def display_order():
	"""Every stage in the order the dashboards list them."""
	if not frappe.db.table_exists("Propagation Stage"):
		return list(LEGACY_SEQUENCE)
	names = frappe.get_all("Propagation Stage", filters={"name": ["!=", COMPLETED]},
	                       pluck="name", order_by="sort_order asc, name asc")
	return names or list(LEGACY_SEQUENCE)


# ----------------------------------------------------------- stage tables
def check_stage_rows(doc):
	"""Shared by routes and protocols: sound rows, defaults, and the totals."""
	if not doc.stages:
		frappe.throw(_("Add the stages."))
	seen, counts = set(), []
	for r in doc.stages:
		if r.stage == COMPLETED:
			frappe.throw(_("Row {0}: Completed is where every batch ends, not a stage to list.")
			             .format(r.idx))
		if r.stage in seen:
			frappe.throw(_("Row {0}: {1} is listed twice.").format(r.idx, frappe.bold(r.stage)))
		seen.add(r.stage)
		if r.count_activity:
			if r.count_activity in counts:
				frappe.throw(_("Row {0}: {1} already belongs to another stage.").format(
					r.idx, frappe.bold(r.count_activity)))
			counts.append(r.count_activity)
		if flt(r.loss_pct) < 0 or flt(r.loss_pct) > 100:
			frappe.throw(_("Row {0}: loss must be between 0 and 100%.").format(r.idx))
		new = not (r.name and frappe.db.exists(r.doctype, r.name))
		# Rows written from a crop protocol carry its own figures, zeros included.
		if new and not doc.flags.keep_weeks:
			stage = frappe.get_cached_doc("Propagation Stage", r.stage)
			if not cint(r.weeks):
				r.weeks = cint(stage.default_weeks)
			if not flt(r.loss_pct):
				r.loss_pct = flt(stage.default_loss_pct)
			if not cint(r.can_dispatch):
				r.can_dispatch = cint(stage.can_dispatch)
	# A route with no stage plants may leave from is a motherstock: what leaves
	# it is cuttings, not its plants.

	week, alive, total = 0, 100.0, None
	for r in doc.stages:
		if cint(r.can_dispatch) and total is None:
			total = week
		if r.meta.has_field("start_week"):
			r.start_week = week
		week += cint(r.weeks)
		alive *= (100.0 - flt(r.loss_pct)) / 100.0
		if r.meta.has_field("plants_left_pct"):
			r.plants_left_pct = flt(alive, 2)
	doc.total_weeks = total if total is not None else week
	doc.survival_pct = flt(alive, 2)


# ------------------------------------------------------------- how much
GRAFT_OR_CUT = ("Grafting Count", "Cutting")


def material_for(plan, plants):
	"""What to put in, and how many stems, for this many plants ready for the farm.

	Every stage's loss comes off on the way, so more goes in than comes out.
	Where the plan grafts or cuts from stems, each stem gives its eyes, and the
	stems are worked from the grafts (or cuttings) needed at that stage.
	"""
	plants = cint(plants)
	if plants <= 0:
		return {"put_in": 0, "stems": 0}
	rows = list(_rows(plan))
	ready = first_dispatchable(plan)
	upto = []
	for r in rows:
		upto.append(r)
		if r.stage == ready:
			break

	def keep(from_row):
		k = 1.0
		for r in upto[from_row:]:
			k *= (100.0 - flt(r.loss_pct)) / 100.0
		return k

	whole = keep(0)
	out = {"put_in": int(math.ceil(plants / whole)) if whole > 0 else 0, "stems": 0}
	eyes = flt(frappe.db.get_value(PROTOCOL, plan, "eyes_per_stem")) if _exists(PROTOCOL, plan) else 0
	if eyes > 0:
		at = next((i for i, r in enumerate(upto) if r.count_activity in GRAFT_OR_CUT), 0)
		k = keep(at)
		if k > 0:
			out["stems"] = int(math.ceil(math.ceil(plants / k) / eyes))
	return out


def inputs_for(bom, put_in):
	"""A BOM's items for this many plants put in. The BOM's quantity is the
	number of plants its items are for."""
	put_in = flt(put_in)
	if not bom or put_in <= 0 or not frappe.db.exists("BOM", bom):
		return []
	b = frappe.get_cached_doc("BOM", bom)
	per = flt(b.quantity) or 1.0
	out = []
	for i in b.items:
		qty = flt(i.stock_qty or i.qty) * put_in / per
		uom = i.stock_uom or i.uom
		# Trays, pots, plantlets: a whole-number unit is ordered whole.
		whole = cint(frappe.get_cached_value("UOM", uom, "must_be_whole_number")) if uom else 0
		qty = math.ceil(qty - 1e-9) if whole else math.ceil(qty * 1000) / 1000.0
		out.append({"item_code": i.item_code, "item_name": i.item_name,
		            "uom": uom, "qty": qty,
		            "warehouse": i.get("source_warehouse") or b.get("default_source_warehouse")})
	return out


@frappe.whitelist()
def what_to_order(protocol, plants):
	"""From a protocol: what goes in, the stems, and every input, for this many plants."""
	frappe.has_permission(PROTOCOL, "read", throw=True)
	need = material_for(protocol, plants)
	bom = frappe.db.get_value(PROTOCOL, protocol, "bom")
	return dict(need, plants=cint(plants), bom=bom, inputs=inputs_for(bom, need["put_in"]))


@frappe.whitelist()
def material_needed(plan, plants):
	frappe.has_permission("Propagation Batch", "read", throw=True)
	return material_for(plan, plants)


# ------------------------------------------------------------ for the forms
@frappe.whitelist()
def route_details(route):
	frappe.has_permission(ROUTE, "read", throw=True)
	doc = frappe.get_cached_doc(ROUTE, route)
	return {
		"route": doc.name, "crop_type": doc.crop_type, "needs_rootstock": cint(doc.needs_rootstock),
		"total_weeks": cint(doc.total_weeks), "survival_pct": flt(doc.survival_pct),
		"stages": [{"stage": r.stage, "weeks": cint(r.weeks), "loss_pct": flt(r.loss_pct),
		            "counted_by": r.count_activity, "can_dispatch": cint(r.can_dispatch)}
		           for r in doc.stages],
	}


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def routes_for_crop(doctype, txt, searchfield, start, page_len, filters):
	"""Routes made for this crop type, then those for any crop."""
	crop = (filters or {}).get("crop_type") or ""
	return frappe.db.sql(
		"""select name, ifnull(crop_type, '') from `tabPropagation Route`
		where disabled = 0 and name like %(txt)s
		  and (ifnull(crop_type, '') = '' or crop_type = %(crop)s)
		order by (crop_type = %(crop)s) desc, is_default desc, name
		limit %(start)s, %(len)s""",
		{"txt": "%%%s%%" % txt, "crop": crop, "start": cint(start), "len": cint(page_len) or 20})


@frappe.whitelist()
def default_for_batch(variety=None, plant_consignment=None):
	"""The protocol and route a new batch of this variety would follow, and its first stage."""
	frappe.has_permission("Propagation Batch", "read", throw=True)
	form = frappe.db.get_value("Plant Consignment", plant_consignment, "form") if plant_consignment else None
	protocol, route = choose(variety, form)
	return {"protocol": protocol, "route": route, "first_stage": first_stage(protocol or route, form)}


@frappe.whitelist()
def stages_after(batch):
	"""The stages a batch can still move to, in order."""
	doc = frappe.get_doc("Propagation Batch", batch)
	doc.check_permission("read")
	if doc.current_stage == COMPLETED:
		return []
	plan = plan_of(doc)
	seq = sequence(plan)
	i = stage_index(doc.current_stage, plan)
	return seq[i + 1:] if i >= 0 else seq
