# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt
"""Mobile API -- every endpoint the Upande Propagation app calls for batches.

The same shape as upande_summer_flowers.mobile.api: one surface for the phone,
nothing clever behind it. The work stays in the app's own modules --
upande_propagation.api already builds the overview and the batch chain, and the
doctype controllers already do the arithmetic -- so a figure the phone shows is
the figure the dashboard shows.

What this adds that nothing else had:

	the unit's own spec and how full it is   (capacity lives on the Warehouse)
	when a batch should reach the farm       (worked from the stage durations)
	a scan that resolves a QR to a batch     (the QR carries the name, nothing else)

A QR carries the batch name and only the batch name. Everything else is looked
up live, so a label printed in week 32 still tells the truth in week 44 -- which
is the whole point of putting it on a batch that moves between benches.
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

from upande_propagation import api as _api
from upande_propagation import operations as _ops
from upande_propagation import protocol_rules as _rules
from upande_propagation.upande_propagation.doctype.plant_consignment import (
	plant_consignment as _consignment,
)

from upande_propagation import methods as _methods
from upande_propagation import prop_settings as _settings
from upande_propagation.mobile.once import declared as _declared
from upande_propagation.mobile.once import once

DONE = "Completed"


def _guard():
	"""Signed in, and allowed to see propagation at all."""
	if frappe.session.user == "Guest":
		frappe.throw(_("Please sign in."), frappe.PermissionError)
	if not frappe.has_permission("Propagation Batch", "read"):
		frappe.throw(_("You are not permitted to view propagation data."),
					 frappe.PermissionError)


def _stage_days(method=None):
	"""Expected days per stage: the batch's method, else Propagation Settings."""
	return _methods.expected_days(method)


def _expected_delivery(batch, days=None):
	"""When this batch should be ready to leave for the farm.

	Counted forward from where the batch actually is, not from when it started:
	a batch that sat three weeks in callusing is three weeks late, and a date
	worked from the start date alone would never say so.

	Returns None for a batch that is finished, because there is nothing left to
	wait for, and for one whose stage is not in the ladder at all.
	"""
	method = _methods.plan_of(batch)
	order = _methods.sequence(method)
	days = _methods.expected_days(method)
	stage = batch.get("current_stage")
	if not stage or stage == DONE or stage not in order:
		return None
	if stage == order[-1]:
		return {"date": str(getdate(today())), "days_out": 0, "basis": _("ready now")}

	here = order.index(stage)
	rest = order[here + 1:]

	# How long this stage has already had. The stage row is the honest source;
	# the batch start date is the fallback for a batch whose rows are thin.
	started = None
	for row in (batch.get("stages") or []):
		if row.get("stage") == stage and row.get("start_date"):
			started = getdate(row["start_date"])
			break
	if not started and batch.get("start_date"):
		started = getdate(batch["start_date"])

	expected_here = days.get(stage, 0)
	if started:
		elapsed = (getdate(today()) - started).days
		left_here = max(0, expected_here - elapsed)
		overdue = max(0, elapsed - expected_here)
	else:
		left_here, overdue = expected_here, 0

	out = left_here + sum(days.get(s, 0) for s in rest)
	return {
		"date": str(add_days(today(), out)),
		"days_out": out,
		"overdue_in_stage": overdue,
		"basis": _("{0} days left in {1}, then {2}").format(
			left_here, stage, ", ".join(rest) or _("nothing")),
	}


# ------------------------------------------------------------------- the unit
@frappe.whitelist()
def propagation_units():
	"""The units batches are raised in, with the spec of each.

	A unit standing empty between batches still belongs here, which is why this
	reads the flag on the Warehouse rather than the units named on batches.
	"""
	_guard()
	return frappe.get_all(
		"Warehouse",
		filters={"custom_prop_is_unit": 1, "disabled": 0},
		fields=["name", "custom_prop_capacity_plants as capacity_plants",
				"custom_prop_bench_sqm as bench_sqm",
				"custom_prop_spec as spec", "company"],
		order_by="name asc",
	)


@frappe.whitelist()
def unit_overview(unit=None):
	"""What is standing in a unit now, what is coming, and how full it is."""
	_guard()
	spec = {}
	if unit:
		spec = frappe.db.get_value(
			"Warehouse", unit,
			["name", "custom_prop_capacity_plants as capacity_plants",
			 "custom_prop_bench_sqm as bench_sqm", "custom_prop_spec as spec"],
			as_dict=True) or {}

	filters = {"docstatus": 1, "current_stage": ["!=", DONE]}
	if unit:
		filters["propagation_unit"] = unit
	batches = frappe.get_all(
		"Propagation Batch", filters=filters,
		fields=["name", "batch_title", "variety", "variety_name", "current_stage",
				"propagation_method", "propagation_protocol",
				"start_date", "iso_week", "iso_year", "propagation_unit",
				"total_cuttings_actual", "total_survived", "total_mortality",
				"available_to_dispatch", "success_rate", "seedling_request"],
		order_by="start_date asc")

	days = None
	for b in batches:
		# The stage rows are needed for the date, and only for the date.
		b["stages"] = frappe.get_all(
			"Propagation Batch Stage",
			filters={"parent": b["name"], "parenttype": "Propagation Batch"},
			fields=["stage", "start_date", "end_date"])
		b["expected_delivery"] = _expected_delivery(b, days)
		b.pop("stages", None)

	on_hand = sum(cint(b["total_survived"]) for b in batches)
	capacity = cint(spec.get("capacity_plants"))

	by_stage = []
	for stage in _methods.display_order():
		at = [b for b in batches if b["current_stage"] == stage]
		if at:
			by_stage.append({
				"stage": stage,
				"batches": len(at),
				"plants": sum(cint(b["total_survived"]) for b in at),
			})

	varieties = {}
	for b in batches:
		key = b["variety"] or _("unnamed")
		v = varieties.setdefault(key, {
			"variety": key, "variety_name": b["variety_name"],
			"batches": 0, "plants": 0, "ready": 0})
		v["batches"] += 1
		v["plants"] += cint(b["total_survived"])
		v["ready"] += cint(b["available_to_dispatch"])

	# Due out soonest first: the thing a unit plans its week around.
	due = sorted(
		[b for b in batches if b.get("expected_delivery")],
		key=lambda b: b["expected_delivery"]["date"])

	return {
		"unit": spec or None,
		"space": {
			"capacity_plants": capacity,
			"on_hand": on_hand,
			"free": max(0, capacity - on_hand) if capacity else None,
			# Without a capacity there is no utilisation, and a 0 here would
			# read as an empty unit rather than an unanswered question.
			"utilisation_pct": flt(on_hand * 100.0 / capacity, 1) if capacity else None,
			"bench_sqm": flt(spec.get("bench_sqm")),
			"plants_per_sqm": (flt(on_hand / flt(spec.get("bench_sqm")), 1)
							   if flt(spec.get("bench_sqm")) else None),
		},
		"by_stage": by_stage,
		"varieties": sorted(varieties.values(), key=lambda v: -v["plants"]),
		"batches": batches,
		"due_out": due[:20],
		"incoming": _incoming(unit),
		"diseases": disease_log(unit=unit, limit=10),
	}


def _incoming(unit=None):
	"""Requests still to be met. A request names a farm, never a unit.

	So this is not filtered by unit and says so: it is what the nursery as a
	whole still owes, which is the honest answer to what is coming.
	"""
	rows = frappe.get_all(
		"Seedling Request",
		filters={"docstatus": 1, "status": ["in", _api.OPEN_REQUEST_STATES]},
		fields=["name", "farm", "required_by_date", "priority", "status",
				"total_qty_requested", "total_qty_dispatched"],
		order_by="required_by_date asc", limit=20)
	for r in rows:
		r["outstanding"] = max(0, cint(r["total_qty_requested"])
							   - cint(r["total_qty_dispatched"]))
		r["unit_scoped"] = False
	return rows


# ------------------------------------------------------------------ batches
@frappe.whitelist()
def batches(unit=None, stage=None, variety=None, include_completed=0, limit=100):
	"""Batches, narrowed the way the phone narrows them."""
	_guard()
	filters = {"docstatus": 1}
	if unit:
		filters["propagation_unit"] = unit
	if stage:
		filters["current_stage"] = stage
	elif not cint(include_completed):
		filters["current_stage"] = ["!=", DONE]
	if variety:
		filters["variety"] = variety
	rows = frappe.get_all(
		"Propagation Batch", filters=filters,
		fields=["name", "batch_title", "variety", "variety_name", "current_stage",
				"propagation_method", "propagation_protocol",
				"start_date", "propagation_unit", "total_survived",
				"available_to_dispatch", "total_mortality", "success_rate"],
		order_by="start_date desc", limit=cint(limit) or 100)
	# How far along its own route each batch is: routes differ in length, so the
	# phone cannot work this out from one list of stages.
	for r in rows:
		seq = _methods.sequence(_methods.plan_of(r))
		if r.current_stage == DONE:
			r["progress_pct"] = 100
		elif r.current_stage in seq:
			r["progress_pct"] = round((seq.index(r.current_stage) + 1) * 100.0 / len(seq))
		else:
			r["progress_pct"] = 0
	return rows


@frappe.whitelist()
def batch_detail(batch):
	"""One batch end to end, plus when it should reach the farm."""
	_guard()
	out = _api.get_batch_detail(batch)
	doc = out.get("batch")
	payload = doc.as_dict() if hasattr(doc, "as_dict") else dict(doc or {})
	out["expected_delivery"] = _expected_delivery(payload)
	out["qr"] = batch
	return out


@frappe.whitelist()
def scan(code):
	"""Resolve what was scanned, or typed when the camera will not play.

	A QR from a label carries a batch name. A barcode on a variety carries an
	item. Saying which it was lets the phone open the right screen instead of
	guessing, and saying it found nothing is better than opening the wrong one.
	"""
	_guard()
	code = (code or "").strip()
	if not code:
		frappe.throw(_("Nothing was scanned."))

	if frappe.db.exists("Propagation Batch", code):
		return {"kind": "batch", "name": code, "detail": batch_detail(code)}

	# A label that has been through a polytunnel is often read in lower case.
	hit = frappe.db.get_value("Propagation Batch", {"name": ["like", code]}, "name")
	if hit:
		return {"kind": "batch", "name": hit, "detail": batch_detail(hit)}

	if frappe.db.exists("Item", code):
		return {"kind": "variety", "name": code,
				"batches": batches(variety=code)}
	hit = frappe.db.get_value("Item", {"item_name": code}, "name")
	if hit:
		return {"kind": "variety", "name": hit, "batches": batches(variety=hit)}

	return {"kind": "unknown", "code": code}


# --------------------------------------------------------------------- logs
@frappe.whitelist()
def diseases(search=None):
	"""What can be reported, so the phone offers a list rather than free text."""
	_guard()
	filters = {}
	if search:
		filters["common_name"] = ["like", "%%%s%%" % search]
	return frappe.get_all("Disease", filters=filters,
						  fields=["name", "common_name", "scientific_name"],
						  order_by="common_name asc", limit=50)


@frappe.whitelist()
def disease_log(unit=None, batch=None, limit=50):
	"""Scouting rounds, newest first."""
	_guard()
	filters = {"activity_type": "Disease / Scouting"}
	if batch:
		filters["propagation_batch"] = batch
	elif unit:
		filters["greenhouse"] = unit
	if not frappe.db.has_column("Daily Propagation Log", "disease"):
		return []
	return frappe.get_all(
		"Daily Propagation Log", filters=filters,
		fields=["name", "log_date", "propagation_batch", "rose_variety",
				"disease", "severity", "affected_qty", "treatment_applied",
				"observations", "greenhouse", "logged_by"],
		order_by="log_date desc, creation desc", limit=cint(limit) or 50)


@frappe.whitelist()
@once
def add_log(propagation_batch, activity_type, log_date=None, qty_done_today=0,
            mortality_today=0, observations=None, weather_conditions=None,
            disease=None, severity=None, affected_qty=0, treatment_applied=None,
            scan_barcode=None, plants_per_pot=None):
	"""Write one log against a batch.

	The controller fills in the variety, the unit and the running totals off the
	batch, so nothing here is passed that the batch already knows -- a figure
	typed twice is a figure that can disagree with itself.
	"""
	_guard()
	if not frappe.db.exists("Propagation Batch", propagation_batch):
		frappe.throw(_("No such batch: {0}").format(propagation_batch))
	# A scouting round is an observation: a disease when one was found, and
	# otherwise what was seen. The log itself refuses one that says neither.
	if activity_type == "Disease / Scouting" and not disease and not (observations or "").strip() \
			and not cint(affected_qty):
		frappe.throw(_("Say what you saw, or which disease was found."))

	doc = frappe.new_doc("Daily Propagation Log")
	doc.propagation_batch = propagation_batch
	doc.activity_type = activity_type
	doc.log_date = getdate(log_date) if log_date else getdate(today())
	doc.qty_done_today = cint(qty_done_today)
	doc.mortality_today = cint(mortality_today)
	doc.observations = observations
	doc.weather_conditions = weather_conditions
	doc.scan_barcode = scan_barcode
	doc.plants_per_pot = cint(plants_per_pot)
	if activity_type == "Disease / Scouting":
		doc.disease = disease
		doc.severity = severity
		doc.affected_qty = cint(affected_qty)
		doc.treatment_applied = treatment_applied
	doc.insert()
	return {"name": doc.name, "log_date": str(doc.log_date),
			"activity_type": doc.activity_type,
			"batch": doc.propagation_batch, "pots": cint(doc.pots)}


# --------------------------------------------------------------- the protocol
@frappe.whitelist()
def batch_activities(batch, on_date=None):
	"""Which activities this batch may be recording today, and why not the rest."""
	_guard()
	return _rules.batch_activities(batch, on_date=on_date)


@frappe.whitelist()
def stage_plan(batch):
	"""The stage ladder, with the nursery's days and the protocol's weeks."""
	_guard()
	return _rules.stage_plan(batch)


# ----------------------------------------------------------------- the pickers
@frappe.whitelist()
def varieties(search=None, limit=500):
	"""Plant items a consignment can be of."""
	_guard()
	return _ops.varieties(search=search, limit=limit)


@frappe.whitelist()
def suppliers(search=None, limit=50):
	"""Suppliers, the ones this unit has bought from first."""
	_guard()
	return _ops.suppliers(search=search, limit=limit)


@frappe.whitelist()
def warehouses(search=None, units_only=0, limit=50, unit=None, company=None):
	"""Where plants can be received, or benched -- in this unit's company."""
	_guard()
	return _ops.warehouses(search=search, units_only=units_only, limit=limit,
	                       unit=unit, company=company)


@frappe.whitelist()
def next_consignment_code(arrival_date=None):
	"""The number the next arrival on this date would get, before it is saved."""
	_guard()
	return _ops.next_consignment_code(arrival_date=arrival_date)


# -------------------------------------------------------------------- arrivals
@frappe.whitelist()
def consignments(status=None, variety=None, supplier=None, from_date=None,
                 to_date=None, limit=60, unit=None, company=None):
	"""The arrivals history for this unit's company, newest first."""
	_guard()
	return _ops.consignments(status=status, variety=variety, supplier=supplier,
	                         from_date=from_date, to_date=to_date, limit=limit,
	                         unit=unit, company=company)


@frappe.whitelist()
def consignment_detail(consignment):
	"""One arrival: what came, how it checked out, what was raised off it."""
	_guard()
	return _ops.consignment_detail(consignment)


@frappe.whitelist()
@once
def new_consignment(supplier, variety, qty_received, arrival_date=None,
                    form="Tissue Culture", warehouse=None,
                    rejected_warehouse=None, rate=0,
                    supplier_delivery_note=None, uom=None,
                    propagation_plan=None, notes=None, company=None,
                    unit=None, submit=1, expected_week=None, expected_units=None):
	"""Record an arrival. It gets its consignment number here."""
	_guard()
	_settings.app_allows("app_new_consignment")
	return _ops.new_consignment(
		supplier=supplier, variety=variety, qty_received=qty_received,
		arrival_date=arrival_date, form=form, warehouse=warehouse,
		rejected_warehouse=rejected_warehouse, rate=rate,
		supplier_delivery_note=supplier_delivery_note, uom=uom,
		propagation_plan=propagation_plan, notes=notes, company=company,
		unit=unit, submit=submit, expected_week=expected_week,
		expected_units=expected_units)


@frappe.whitelist()
@once
def check_consignment(consignment, accepted, rejected=0, readings=None,
                      reason=None, rejected_warehouse=None,
                      supplier_delivery_note=None):
	"""The quality check, and the stock receipt that follows a pass."""
	_guard()
	return _consignment.accept(
		consignment=consignment, accepted=accepted, rejected=rejected,
		readings=readings, reason=reason, rejected_warehouse=rejected_warehouse,
		supplier_delivery_note=supplier_delivery_note)


# --------------------------------------------------------------------- the work
@frappe.whitelist()
@once
def create_batch(plant_consignment, qty=None, propagation_unit=None,
                 propagation_method=None, start_date=None,
                 seedling_request=None, notes=None, submit=1):
	"""Take a received consignment onto the bench."""
	_guard()
	_settings.app_allows("app_new_batch")
	return _ops.create_batch(
		plant_consignment=plant_consignment, qty=qty,
		propagation_unit=propagation_unit, propagation_method=propagation_method,
		start_date=start_date, seedling_request=seedling_request, notes=notes,
		submit=submit)


@frappe.whitelist()
@once
def move_batches(batches, stage=None, on_date=None, propagation_unit=None,
                 notes=None):
	"""Move one batch or a whole bench to the next stage, or into a trough."""
	_guard()
	_settings.app_allows("app_move_batches")
	return _ops.move_batches(batches=batches, stage=stage, on_date=on_date,
	                         propagation_unit=propagation_unit, notes=notes)


@frappe.whitelist()
@once
def record_mortality(batches, qty, log_date=None, observations=None):
	"""Losses, across one batch or several."""
	_guard()
	return _ops.record_mortality(batches=batches, qty=qty, log_date=log_date,
	                             observations=observations)


# --------------------------------------------------------------------- dispatch
@frappe.whitelist()
def dispatch_targets(farm=None, unit=None, company=None):
	"""The farms, greenhouses and open requests a dispatch can go to."""
	_guard()
	return _ops.dispatch_targets(farm=farm, unit=unit, company=company)


@frappe.whitelist()
@once
def dispatch_batch(propagation_batch, qty_dispatched, target_greenhouse=None,
                   farm=None, dispatch_date=None, grade=None,
                   seedling_request=None, source_warehouse=None, notes=None,
                   submit=1):
	"""Send seedlings to the farm, moving the stock with them."""
	_guard()
	_settings.app_allows("app_dispatch")
	return _ops.dispatch_batch(
		propagation_batch=propagation_batch, qty_dispatched=qty_dispatched,
		target_greenhouse=target_greenhouse, farm=farm,
		dispatch_date=dispatch_date, grade=grade,
		seedling_request=seedling_request, source_warehouse=source_warehouse,
		notes=notes, submit=submit)


# ---------------------------------------------------------------------- reports
@frappe.whitelist()
def reports(from_date=None, to_date=None, variety=None, farm=None, unit=None,
            company=None):
	"""Consignments in, plants standing, seedlings out -- this company's."""
	_guard()
	return _ops.reports(from_date=from_date, to_date=to_date, variety=variety,
	                    farm=farm, unit=unit, company=company)


# ---------------------------------------------------------------------- troughs
# Setting a trough is the moment a plan becomes a fact, and it happens at the
# bench with a phone rather than at a desk. These three are the whole of it:
# what is free, put a crop in one, take a lift out.
@frappe.whitelist()
def free_troughs(unit, on_date=None):
	"""Troughs standing empty in this unit, largest first, and what holds the rest."""
	_guard()
	from upande_propagation import troughs as _t

	held = _t.settings_holding(unit, on_date)
	free = _t.free_troughs(unit, on_date)
	return {
		"unit": unit,
		"as_of": str(getdate(on_date) if on_date else today()),
		"free": [{"trough": t.name, "name": t.trough_name,
		          "plants_per_trough": cint(t.plants_per_trough)} for t in free],
		"held": [{"trough": k, "setting": v["name"], "variety": v["variety"],
		          "set_date": str(v["set_date"] or ""), "form": v["form"],
		          "plants_remaining": cint(v["plants_remaining"]),
		          "frees": str(v["freed_on"] or "")} for k, v in held.items()],
	}


@frappe.whitelist()
@once
def set_trough(trough, variety, form, plants, set_date=None, units=None,
               propagation_batch=None, crop_protocol_version=None,
               production_plan=None, notes=None, submit=1):
	"""Record a trough being filled. Refuses an occupied or over-filled trough."""
	_guard()
	doc = frappe.get_doc({
		"doctype": "Trough Setting", "trough": trough, "variety": variety,
		"form": form, "plants": cint(plants), "units": cint(units or 0),
		"set_date": getdate(set_date) if set_date else today(),
		"propagation_batch": propagation_batch,
		"crop_protocol_version": crop_protocol_version,
		"production_plan": production_plan, "notes": notes,
	})
	doc.insert()
	if cint(submit):
		doc.submit()
	return {"setting": doc.name, "status": doc.status,
	        "fill_pct": flt(doc.fill_pct),
	        "lifts": [{"lift_no": r.lift_no, "due": str(r.due_date or ""),
	                   "plants_due": cint(r.plants_due)} for r in doc.lifts]}


@frappe.whitelist()
@once
def lift_trough(setting, lift_no, plants_taken, lift_date=None, destination=None,
                notes=None, feed_plan=1, plants_per_pot=None):
	"""Record a lift, and tell the production plan about it.

	`feed_plan` writes the propagation actual the plan's variance engine reads,
	so the number is typed once at the bench and nowhere else.
	"""
	_guard()
	doc = frappe.get_doc("Trough Setting", setting)
	row = next((r for r in doc.lifts if cint(r.lift_no) == cint(lift_no)), None)
	if not row:
		# A protocol with no lift schedule -- tissue culture kept as motherstock
		# is lifted into pots as it is ready -- takes its lifts in turn.
		if cint(lift_no) != len(doc.lifts) + 1:
			frappe.throw(_("{0} has no lift {1}.").format(setting, lift_no))
		row = doc.append("lifts", {"lift_no": cint(lift_no)})
	row.lift_date = getdate(lift_date) if lift_date else today()
	row.plants_taken = cint(plants_taken)
	if destination:
		row.destination = destination
	if notes:
		row.notes = notes
	doc.save()
	potted = None
	if doc.propagation_batch and cint(plants_taken) > 0:
		from upande_propagation import motherstock as ms

		batch = frappe.get_doc("Propagation Batch", doc.propagation_batch)
		if ms.is_motherstock(batch):
			# Off the trough and into pots: the same plants, now the motherstock.
			# Unwrapped: the phone's client_id belongs to this lift, not to the log.
			potted = add_log.__wrapped__(doc.propagation_batch, ms.POTTING, log_date=row.lift_date,
			                 qty_done_today=plants_taken, plants_per_pot=plants_per_pot,
			                 observations=_("Lift {0} off {1}").format(lift_no, doc.trough))
			# The trays now hold that many fewer: read the trough again, so the
			# last live plant lifted frees it even where some died in it.
			doc.reload()
			doc.save()
	fed = None
	if cint(feed_plan):
		from upande_summer_flowers.summer_flowers import trough_actuals

		fed = trough_actuals.feed_actuals(doc.name)
	return {"setting": doc.name, "status": doc.status,
	        "lifted": cint(doc.plants_lifted),
	        "remaining": cint(doc.plants_remaining),
	        "frees": str(doc.freed_on or ""),
	        "variance": cint(row.variance), "fed_to_plan": fed, "potted": potted}


@frappe.whitelist()
@once
def stick_cuttings(log, qty=None, propagation_unit=None, start_date=None):
	"""Stick the stems a Cutting log cut off a motherstock, as their own rooting batch."""
	_guard()
	_settings.app_allows("app_stick_cuttings")
	return _ops.stick_cuttings(log=log, qty=qty, propagation_unit=propagation_unit,
	                           start_date=start_date)


# --------------------------------------------------------------- settings
@frappe.whitelist()
def settings():
	"""What is switched on, and the site's defaults, as Propagation Settings has them."""
	_guard()
	return _settings.everything()


# ---------------------------------------------------------------------------
# What the phone needs from the protocol/route model, as thin reads over the
# app's own logic (methods.py, batch_materials.py, api.py): the stages and
# activities a batch's route uses, its materials, the protocols, mother stock,
# seedling requests and -- where a site keeps them -- the propagation plans.
# ---------------------------------------------------------------------------

from upande_propagation import api as _dash  # noqa: E402
from upande_propagation import batch_materials as _materials  # noqa: E402
from upande_propagation import plan_links as _plan_links  # noqa: E402


@frappe.whitelist()
def stage_order():
	"""Every stage, in the order the screens list them, ending with Completed."""
	_guard()
	order = list(_methods.display_order())
	if _methods.COMPLETED not in order:
		order.append(_methods.COMPLETED)
	return order


@frappe.whitelist()
def batch_stages(batch):
	"""The stages this batch's route has, and the ones it can still move to."""
	_guard()
	doc = frappe.get_doc("Propagation Batch", batch)
	plan = _methods.plan_of(doc)
	nxt = list(_methods.stages_after(batch))
	# Completed is a stage of its own, outside any route's rows: always reachable.
	if doc.current_stage != _methods.COMPLETED and _methods.COMPLETED not in nxt:
		nxt.append(_methods.COMPLETED)
	return {"current": doc.current_stage, "sequence": _methods.sequence(plan), "next": nxt}


@frappe.whitelist()
def log_activities(batch=None):
	"""Activities that can be logged -- on a batch, only those its route uses."""
	_guard()
	rows = _methods.activities()
	if not batch:
		return rows
	plan = _methods.plan_of(frappe.get_doc("Propagation Batch", batch))
	return [r for r in rows if _methods.in_plan(r.name, plan)]


@frappe.whitelist()
def batch_materials(batch):
	"""A batch's materials -- needed, requested, issued -- the requests made, and what
	is still to request."""
	_guard()
	doc = frappe.get_doc("Propagation Batch", batch)
	doc.check_permission("read")
	return {
		"rows": [{"item_code": r.item_code, "item_name": r.item_name, "uom": r.uom,
		          "warehouse": r.warehouse, "needed": r.qty, "requested": r.requested_qty,
		          "issued": r.issued_qty, "amount": r.amount} for r in doc.materials],
		**_materials.materials(batch),
	}


@frappe.whitelist(methods=["POST"])
@once
def request_materials(batch, request_type=None, save=0, submit=0):
	"""A material request for the batch, prefilled with what is still to request.

	By default it comes back unsaved, for the phone to show and send. With save=1 it
	is saved here (submit=1 also submits it), each line's expense account filled."""
	_guard()
	_settings.app_allows("app_request_materials")
	draft = _materials.make_material_request(batch, request_type=request_type or None)
	if not (cint(save) or cint(submit)):
		return draft
	mr = frappe.get_doc(draft)
	missing = [r.item_code for r in mr.items if not r.get("expense_account")]
	if missing and frappe.get_meta("Material Request Item").get_field("expense_account").reqd:
		frappe.throw(_("No expense account for {0}. Set 'Expense materials to' in Propagation "
		               "Settings, or an expense account on the item.").format(", ".join(missing)))
	mr.insert()
	if cint(submit):
		mr.submit()
	return {"material_request": mr.name, "docstatus": mr.docstatus,
	        "items": [{"item_code": i.item_code, "qty": i.qty} for i in mr.items]}


@frappe.whitelist()
def protocols(variety=None, crop_type=None):
	"""Propagation protocols, newest first: one per variety on its route."""
	_guard()
	filters = {}
	if variety:
		filters["variety"] = variety
	if crop_type:
		filters["crop_type"] = crop_type
	return frappe.get_list(
		"Propagation Protocol", filters=filters,
		fields=["name", "variety", "variety_name", "crop_type", "route", "farm", "status",
				"effective_from", "total_weeks", "survival_pct", "arrives_as"],
		order_by="modified desc", limit_page_length=200)


@frappe.whitelist()
def protocol(name):
	"""One protocol: its stages (weeks, loss, what counts them) and its route."""
	_guard()
	doc = frappe.get_doc("Propagation Protocol", name)
	doc.check_permission("read")
	out = {k: doc.get(k) for k in ("name", "variety", "variety_name", "crop_type", "route", "farm",
									"status", "effective_from", "arrives_as", "total_weeks",
									"survival_pct", "eyes_per_stem", "grade_a_pct", "grade_b_pct",
									"cull_pct", "rooting_hormone", "hormone_concentration",
									"rooting_medium", "cost_per_plant", "rootstock_variety")}
	out["effective_from"] = str(out["effective_from"] or "") or None
	out["stages"] = [{"stage": r.stage, "weeks": cint(r.weeks), "loss_pct": flt(r.loss_pct),
					  "counted_by": r.count_activity, "can_dispatch": cint(r.can_dispatch),
					  "plants_per_sqm": flt(r.plants_per_sqm)} for r in doc.stages]
	out["route_details"] = _methods.route_details(doc.route) if doc.route else None
	return out


@frappe.whitelist()
def mother_stock(company=None):
	"""Mother blocks and the budwood taken off them."""
	_guard()
	return _dash.get_mother_stock(company=company)


@frappe.whitelist()
def seedling_requests(company=None, include_closed=0):
	"""Seedling requests with fulfilment, overdue flags and their rows."""
	_guard()
	return _dash.get_requests(company=company, include_closed=include_closed)


@frappe.whitelist(methods=["POST"])
@once
def new_seedling_request(required_by_date, items, priority=None, farm=None, reason=None,
						 company=None, submit=1):
	"""A seedling request from the phone: the varieties and how many, needed by a date."""
	_guard()
	if isinstance(items, str):
		items = frappe.parse_json(items)
	rows = [i for i in (items or []) if i.get("variety") and cint(i.get("qty") or i.get("qty_requested"))]
	if not rows:
		frappe.throw(_("Add at least one variety and quantity."))
	company = company or frappe.defaults.get_user_default("Company") or frappe.db.get_single_value(
		"Global Defaults", "default_company")
	doc = frappe.get_doc({
		"doctype": "Seedling Request",
		"status": "Draft",
		"requested_by": frappe.session.user,
		"request_date": today(),
		"required_by_date": required_by_date,
		"farm": farm,
		"reason": reason,
		"company": company,
		"items": [{"variety": i["variety"], "qty_requested": cint(i.get("qty") or i.get("qty_requested"))}
				  for i in rows],
	})
	if priority:
		doc.priority = priority  # otherwise the doctype's own default
	doc.insert()
	if cint(submit):
		doc.submit()
	return {"name": doc.name, "status": doc.status, "docstatus": doc.docstatus}


PLAN_DOCTYPE = "Summer Flower Propagation Plan"


@frappe.whitelist()
def propagation_plans():
	"""Propagation plans, where this site keeps them (the planning side owns the doctype), each with the
	farm's company and whether work has started: any batch, weekly count or arrival recorded against it."""
	_guard()
	# The table can outlive its doctype (the planning side not installed): ask for both.
	if not (_plan_links.available() and frappe.db.exists("DocType", PLAN_DOCTYPE)):
		return []
	rows = frappe.get_all(PLAN_DOCTYPE, filters={"docstatus": ["<", 2]},
						  fields=["name", "variety", "farm", "season", "status", "propagation_unit", "company"],
						  order_by="modified desc", limit_page_length=500)
	if not rows:
		return rows
	names = [r.name for r in rows]
	farms = list({r.farm for r in rows if r.farm})
	items = list({r.variety for r in rows if r.variety})
	# The business unit is the farm's company: plans were sometimes saved under another company.
	farm_company = dict(frappe.get_all("Farm", filters={"name": ["in", farms]}, fields=["name", "company"],
									   as_list=True)) if farms else {}
	item_name = dict(frappe.get_all("Item", filters={"name": ["in", items]}, fields=["name", "item_name"],
									as_list=True)) if items else {}
	work = {}
	for key, doctype in (("batches", "Propagation Batch"), ("counts", "Summer Flower Propagation Actual"),
						 ("arrivals", "Plant Consignment")):
		if not frappe.db.exists("DocType", doctype) or not frappe.db.has_column(doctype, "propagation_plan"):
			continue
		for plan, n, last in frappe.db.sql(
			f"""select propagation_plan, count(*), max(creation) from `tab{doctype}`
			where propagation_plan in %(names)s and docstatus < 2 group by propagation_plan""",
			{"names": names},
		):
			w = work.setdefault(plan, {"batches": 0, "counts": 0, "arrivals": 0, "last": None})
			w[key] = n
			w["last"] = max(filter(None, [w["last"], last]))
	for r in rows:
		w = work.get(r.name) or {"batches": 0, "counts": 0, "arrivals": 0, "last": None}
		r.variety_name = item_name.get(r.variety) or r.variety
		r.company = farm_company.get(r.farm) or r.company
		r.batches, r.counts, r.arrivals = w["batches"], w["counts"], w["arrivals"]
		r.started = bool(w["batches"] or w["counts"] or w["arrivals"])
		r.last_activity = str(w["last"].date()) if w["last"] else None
	return rows


# Doctypes whose Select options the phone may read (it never keeps its own copy).
OPTION_DOCTYPES = ("Propagation Batch", "Plant Consignment", "Daily Propagation Log",
				   "Seedling Request", "Seedling Dispatch", "Propagation Protocol",
				   "Summer Flower Propagation Actual")


@frappe.whitelist()
def field_options(doctype, fieldname):
	"""A Select field's options, straight from the doctype -- so a choice offered on the
	phone is always one the server accepts."""
	_guard()
	if doctype not in OPTION_DOCTYPES:
		frappe.throw(_("Options are not served for {0}.").format(doctype), frappe.PermissionError)
	if not frappe.db.exists("DocType", doctype):
		# Owned by an app this site does not run (the planning side): nothing to offer.
		return []
	field = frappe.get_meta(doctype).get_field(fieldname)
	if not field or field.fieldtype != "Select":
		return []
	return [o for o in (field.options or "").split("\n") if o.strip()]


@frappe.whitelist()
def stickable_logs(batch):
	"""This batch's cutting logs whose stems have not been stuck yet -- the ones
	stick_cuttings will take (the rule is operations.stick_cuttings')."""
	_guard()
	filters = {"propagation_batch": batch, "activity_type": "Cutting", "docstatus": ["<", 2]}
	if frappe.db.has_column("Daily Propagation Log", "stuck_into"):
		filters["stuck_into"] = ["in", ["", None]]
	return frappe.get_all("Daily Propagation Log", filters=filters,
						  fields=["name", "log_date", "qty_done_today"], order_by="log_date desc")


# ------------------------------------------------------------ what to order
@frappe.whitelist()
def what_to_order(protocol, plants=1000):
	"""From a propagation protocol: plants to put in, stems, and every input, for this many."""
	_guard()
	return _methods.what_to_order(protocol, plants)


# ----------------------------------------------------- the planning side
# The production plan, crop protocol, motherstock and plant orders belong to the
# planning side: summer flowers' own mobile API where that app is installed, or
# upande_production's summer-flowers planning_api where planning has moved there.
# The phone talks to this one module, so those calls are handed on here. Where no
# planning side is installed, the three read views the phone opens on (deliveries,
# the farm's plan, the motherstock build-up) still answer -- empty, but with the
# site's real farms and varieties, so the screens' choices work; the rest answer
# "not on this site".
PLANNING_HOMES = ("upande_summer_flowers.mobile.api", "upande_production.summer_flowers.planning_api")
PLAN_DOCTYPES = ("Summer Flower Propagation Plan", "Summer Flower Production Plan")
WRITES = {"record_propagation_actual", "save_protocol", "submit_protocol_for_approval",
          "draft_plant_receipt"}
NO_PLANS = _("Plans are not kept on this site.")


def _planning_module():
	if not all(frappe.db.exists("DocType", dt) for dt in PLAN_DOCTYPES):
		return None
	for home in PLANNING_HOMES:
		try:
			return frappe.get_module(home)
		except ImportError:
			continue
	return None


def _site_farms(unit=None):
	filters = {}
	company = _ops.company_of(unit) if unit else None
	if company and frappe.db.has_column("Farm", "company"):
		filters["company"] = company
	return frappe.get_all("Farm", filters=filters, pluck="name", order_by="name asc")


def _site_varieties():
	return [v["name"] for v in _ops.varieties(limit=500)]


# What the read views answer with no planning side: their own shape, empty.
EMPTY_VIEWS = {
	"delivery_schedule": lambda kw: {
		"weeks": [], "rows": [], "totals": {"plants": 0, "delivered": 0, "outstanding": 0, "weeks": 0},
		"farms": _site_farms(kw.get("unit")), "varieties": _site_varieties(), "reason": NO_PLANS},
	"farm_plan": lambda kw: {
		"farm": kw.get("farm"), "weeks": [], "own_units": [],
		"totals": {"plants": 0, "weeks": 0, "from_own_units": 0}, "reason": NO_PLANS},
	"motherstock_plan": lambda kw: {
		"variety": kw.get("variety"), "farm": kw.get("farm"), "batches": [], "steps": [], "reason": NO_PLANS},
}


def _planning(name):
	def call(**kwargs):
		_guard()
		module = _planning_module()
		target = getattr(module, name, None) if module else None
		if target is None:
			if name in EMPTY_VIEWS:
				return EMPTY_VIEWS[name](kwargs)
			frappe.throw(NO_PLANS, frappe.DoesNotExistError)
		target = getattr(target, "__wrapped__", target)
		return target(**_declared(target, kwargs))

	call.__name__ = name
	call.__doc__ = "Answered by the planning side: %s" % name
	if name in WRITES:
		return frappe.whitelist(methods=["POST"])(once(call))
	return frappe.whitelist()(call)


for _name in ("production_plans", "propagation_detail", "record_propagation_actual",
              "protocol_detail", "save_protocol", "submit_protocol_for_approval",
              "motherstock_line", "motherstock_batches", "tc_suppliers", "open_plant_orders",
              "draft_plant_receipt", "propagation_varieties", "propagation_schedule",
              "delivery_schedule", "farm_plan", "motherstock_plan"):
	globals()[_name] = _planning(_name)


# ---------------------------------------------------------------- on plan?
@frappe.whitelist()
def on_plan(unit=None, plan=None, limit=20):
	"""Are we on plan: from what has arrived, what will reach the farm against
	what was promised; what is coming in; and the seedling requests still open.
	Only the plans this site keeps -- production planning, seedling requests or
	both, as Propagation Settings says."""
	_guard()
	from upande_propagation import on_plan as _on

	if plan:
		return _on.plan_status(plan)
	company = _ops.company_of(unit) if unit else None
	planning = _settings.uses_production_planning()
	requests = _settings.uses_seedling_requests()
	names = _on.plans_for(unit, company) if planning else []
	plans = []
	for name in names[: cint(limit) or 20]:
		try:
			plans.append(_on.plan_status(name))
		except Exception:
			frappe.log_error(frappe.get_traceback(), "on_plan %s" % name)
	return {
		"source": _settings.value("plan_source") or "Both",
		"plans": plans,
		"requests": _on.requests_status(company) if requests else [],
		"incoming": _on.incoming(names[: cint(limit) or 20], company, with_requests=requests),
	}


# ------------------------------------------------------- actual vs protocol
@frappe.whitelist()
def batch_performance(batch):
	"""Each stage of a batch: days and losses, actual against its protocol."""
	_guard()
	from upande_propagation import performance as _perf

	frappe.get_doc("Propagation Batch", batch).check_permission("read")
	return _perf.batch_performance(batch)


@frappe.whitelist()
def performance(unit=None, months=6, from_date=None, to_date=None, crop=None, variety=None,
                route=None, stage=None, raised_for=None, state=None):
	"""The unit's batches against their protocols: per stage, crop and variety, and who is late."""
	_guard()
	from upande_propagation import performance as _perf

	return _perf.unit_performance(unit=unit, months=months, from_date=from_date, to_date=to_date,
	                              crop=crop, variety=variety, route=route, stage=stage,
	                              raised_for=raised_for, state=state)


# ------------------------------------------------------------- tissue culture
@frappe.whitelist()
def expected_arrivals(unit=None, variety=None, form=None, weeks_back=4, weeks_ahead=8):
	"""Deliveries the plans are waiting for, near today, to record an arrival against."""
	_guard()
	from upande_propagation import on_plan

	until = str(add_days(getdate(today()), 7 * cint(weeks_ahead or 8)))
	rows = on_plan.incoming(on_plan.plans_for(unit, _ops.company_of(unit) if unit else None),
	                        with_requests=False, weeks_back=cint(weeks_back) or 4)
	return [r for r in rows if r.get("kind") == "Delivery" and (r.get("date") or "") <= until
	        and (not variety or r.get("variety") == variety)
	        and (not form or r.get("form") == form)][:100]


@frappe.whitelist()
def motherstock_batches(unit=None, include_spent=0):
	"""Every motherstock standing: trays, pots, and this week's cutting against expected."""
	_guard()
	from upande_propagation import motherstock as ms

	return ms.batches(unit=unit, include_spent=include_spent)


@frappe.whitelist()
def motherstock(batch):
	"""One motherstock: its lifts into pots and its cutting, week by week."""
	_guard()
	from upande_propagation import motherstock as ms

	doc = frappe.get_doc("Propagation Batch", batch)
	doc.check_permission("read")
	# Only a batch that is potted and cut has a motherstock to show.
	return ms.summary(doc) if ms.is_motherstock(doc) else None
