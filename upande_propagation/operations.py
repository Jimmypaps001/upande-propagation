# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""The day in the propagation unit: arrivals, batches, moves, dispatches.

Everything here is a thin shell over documents that already exist. An arrival is
a Plant Consignment, a move is Propagation Batch.advance_stage, mortality is a
Daily Propagation Log and a dispatch is a Seedling Dispatch. Nothing is
recomputed and no figure is stored twice.

What this adds is the shape of the work rather than the shape of the schema: a
unit does not move one batch, it moves the bench -- six trays that finished
callusing together go to rooting together -- so move_batches takes a list, does
them one at a time, and says plainly which ones would not go and why. A loop on
the phone would have given six separate round trips, six separate failures and
no way to tell a partial move from a total one.

Nothing here is whitelisted. upande_propagation.mobile.api is the one HTTP
surface the app knows about, and a second whitelisted name for the same function
is a second thing to keep in step with it -- and one that can be called with
arguments the mobile wrapper would have refused.
"""

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

from upande_propagation.upande_propagation.doctype.plant_consignment.plant_consignment import (
	PROPAGATABLE_FORMS,
)
from upande_propagation.upande_propagation.doctype.propagation_batch.propagation_batch import (
	COMPLETED,
	advance_stage,
)
from upande_propagation import methods as pm

PLANT_GROUP_FALLBACK = "Summer Flowers"


def _guard(doctype="Propagation Batch", perm="read"):
	if frappe.session.user == "Guest":
		frappe.throw(_("Please sign in."), frappe.PermissionError)
	if not frappe.has_permission(doctype, perm):
		frappe.throw(_("You are not permitted to do that."), frappe.PermissionError)


def _clean(exc):
	"""A thrown message, without the HTML Frappe wraps its links in."""
	import re

	msg = getattr(exc, "message", None) or str(exc)
	msg = re.sub(r"<[^>]+>", "", frappe.utils.strip_html_tags(msg) or msg)
	return (msg or _("could not be moved")).strip()


def plant_item_group():
	return frappe.db.get_single_value(
		"Propagation Settings", "seedling_item_group") or PLANT_GROUP_FALLBACK


# Where plant material is filed when Propagation Settings names no group: whichever
# of these the site has. Roses sit in subgroups ("Standard Roses - Premium"), so
# each group counts with everything under it.
PLANT_GROUP_DEFAULTS = (PLANT_GROUP_FALLBACK, "Seedling", "Standard Roses", "Spray Roses", "Roses")


def plant_item_groups():
	"""Every item group a variety can be in: the configured one (or the defaults
	the site has), each with all of its subgroups."""
	configured = frappe.db.get_single_value("Propagation Settings", "seedling_item_group")
	roots = [configured] if configured else [g for g in PLANT_GROUP_DEFAULTS if frappe.db.exists("Item Group", g)]
	groups = set()
	for root in roots:
		bounds = frappe.db.get_value("Item Group", root, ["lft", "rgt"])
		if not bounds:
			continue
		groups.update(frappe.get_all("Item Group", filters={"lft": [">=", bounds[0]], "rgt": ["<=", bounds[1]]},
		                             pluck="name"))
	return sorted(groups)


# ------------------------------------------------------------------- the pickers
def varieties(search=None, limit=500):
	"""The items a consignment can be of: plant material, nothing else.

	The phone loads this once and filters it there, so the limit is generous.
	A search matches the item code as well as the name."""
	_guard()
	groups = plant_item_groups()
	if not groups:
		return []
	or_filters = None
	if search:
		like = "%%%s%%" % search
		or_filters = {"item_name": ["like", like], "name": ["like", like]}
	return frappe.get_all("Item", filters={"item_group": ["in", groups], "disabled": 0}, or_filters=or_filters,
	                      fields=["name", "item_name", "stock_uom", "item_group"],
	                      order_by="item_name asc", limit=cint(limit) or 500)


def suppliers(search=None, limit=50):
	"""Suppliers, newest-used first, because a unit buys from the same few labs."""
	_guard()
	filters = {"disabled": 0}
	if search:
		filters["supplier_name"] = ["like", "%%%s%%" % search]
	recent = frappe.get_all(
		"Plant Consignment", filters={"docstatus": ["<", 2]},
		fields=["supplier"], order_by="creation desc", limit=200)
	seen, order = set(), []
	for r in recent:
		if r.supplier and r.supplier not in seen:
			seen.add(r.supplier)
			order.append(r.supplier)
	rows = frappe.get_all("Supplier", filters=filters,
	                      fields=["name", "supplier_name", "supplier_group"],
	                      order_by="supplier_name asc", limit=cint(limit) or 50)
	rows.sort(key=lambda r: (order.index(r["name"]) if r["name"] in seen else 999,
	                         r["supplier_name"] or ""))
	for r in rows:
		r["used_before"] = r["name"] in seen
	return rows


def company_of(unit=None):
	"""The company this phone is recording for.

	A propagation unit is a Warehouse and a Warehouse belongs to exactly one
	company, so the unit the phone was set up with already answers this. There
	is deliberately no separate company picker: two things that must agree are
	two things that can disagree, and the one the operator actually chose --
	the shed they are standing in -- is the one to trust.

	Falls back to the user default only when no unit is known, which is the
	moment before setup has finished.
	"""
	if unit:
		company = frappe.db.get_value("Warehouse", unit, "company")
		if company:
			return company
	return frappe.defaults.get_user_default("Company")


def warehouses(search=None, units_only=0, limit=50, unit=None, company=None):
	"""Where plants can be received, or benched -- in this company only.

	Scoped because the alternative was offering all 559 warehouses on this
	site across eight companies, capped at 50 and sorted by name, so that
	`A1 - KL` sat near the top of a Kaitet Group operator's list. Picking it
	wrote a Purchase Receipt ERPNext was always going to refuse, and the
	delivery was Held for a reason the operator could do nothing about. A
	picker that offers what the server will reject is the bug; the rejection
	is only where it surfaces.
	"""
	_guard()
	filters = {"is_group": 0, "disabled": 0}
	company = company or company_of(unit)
	if company:
		filters["company"] = company
	if cint(units_only):
		filters["custom_prop_is_unit"] = 1
	if search:
		filters["name"] = ["like", "%%%s%%" % search]
	return frappe.get_all(
		"Warehouse", filters=filters,
		fields=["name", "warehouse_name", "company",
		        "custom_prop_is_unit as is_unit",
		        "custom_prop_capacity_plants as capacity_plants"],
		order_by="custom_prop_is_unit desc, name asc", limit=cint(limit) or 50)


def next_consignment_code(arrival_date=None):
	"""What the next arrival on this date would be numbered. Shown before saving."""
	_guard()
	from upande_propagation.upande_propagation.doctype.plant_consignment.plant_consignment import (
		consignment_code,
		next_name,
	)
	_name, code = next_name(consignment_code(arrival_date))
	return {"consignment": code, "arrival_date": str(getdate(arrival_date or today()))}


# ---------------------------------------------------------------------- arrivals
def consignments(status=None, variety=None, supplier=None, from_date=None,
                 to_date=None, limit=60, unit=None, company=None):
	"""The arrivals history -- what the arrivals screen opens on.

	This company's arrivals. A unit that can see another company's deliveries
	can open one, check it, and receive it onto a ledger it has no business
	touching.
	"""
	_guard("Plant Consignment")
	filters = {"docstatus": ["<", 2]}
	company = company or company_of(unit)
	if company:
		filters["company"] = company
	if status:
		filters["status"] = status
	if variety:
		filters["variety"] = variety
	if supplier:
		filters["supplier"] = supplier
	if from_date:
		filters["arrival_date"] = [">=", getdate(from_date)]
	if to_date:
		filters["arrival_date"] = (["between", [getdate(from_date), getdate(to_date)]]
		                           if from_date else ["<=", getdate(to_date)])
	rows = frappe.get_all(
		"Plant Consignment", filters=filters,
		fields=["name", "consignment", "arrival_date", "supplier", "variety",
		        "variety_name", "form", "qty_received", "qty_accepted",
		        "qty_rejected", "qty_unbatched", "batches_created", "qc_status",
		        "status", "warehouse", "purchase_receipt", "docstatus"],
		order_by="arrival_date desc, creation desc", limit=cint(limit) or 60)
	for r in rows:
		r["supplier_name"] = frappe.get_cached_value(
			"Supplier", r["supplier"], "supplier_name") if r["supplier"] else None
		r["arrival_date"] = str(r["arrival_date"]) if r["arrival_date"] else None
	return rows


def consignment_detail(consignment):
	"""One arrival, with its check sheet and everything raised off it."""
	_guard("Plant Consignment")
	from upande_propagation.upande_propagation.doctype.plant_consignment.plant_consignment import (
		check_sheet,
	)

	doc = frappe.get_doc("Plant Consignment", consignment)
	doc.check_permission("read")
	payload = doc.as_dict()
	for key in ("arrival_date", "checked_on"):
		if payload.get(key):
			payload[key] = str(payload[key])
	# What paperwork is on it. A site can refuse to submit a goods receipt
	# without the supplier's delivery note attached -- karenroses does -- and
	# the phone has to know that before it tries, not after the stock is held.
	files = frappe.get_all(
		"File", filters={"attached_to_doctype": "Plant Consignment",
		                 "attached_to_name": consignment},
		fields=["name", "file_url", "file_name"])
	return {
		"consignment": payload,
		"attachments": files,
		"paperwork_needed": not files and _receipt_needs_paperwork(),
		"check": check_sheet(consignment),
		"batches": frappe.get_all(
			"Propagation Batch",
			filters={"plant_consignment": consignment, "docstatus": ["<", 2]},
			fields=["name", "batch_title", "current_stage", "start_date",
			        "total_cuttings_planned", "total_survived",
			        "available_to_dispatch", "propagation_unit", "docstatus"],
			order_by="creation asc"),
		"can_batch": (doc.status == "Received"
		              and doc.form in PROPAGATABLE_FORMS
		              and cint(doc.qty_unbatched) > 0),
	}


def _receipt_needs_paperwork():
	"""Does this site refuse a goods receipt with nothing attached to it?

	It is a Server Script on Purchase Receipt, not a field, so there is nothing
	in the schema to read. Matching one by its reference, its event and the
	fact that it looks at File rows is crude, but the alternative is letting
	the unit find out by having a delivery held at the gate.
	"""
	if not frappe.db.exists("DocType", "Server Script"):
		return False
	return bool(frappe.db.exists("Server Script", {
		"reference_doctype": "Purchase Receipt",
		"script_type": "DocType Event",
		"doctype_event": ["in", ("Before Submit", "Before Save", "Before Validate")],
		"disabled": 0,
		"script": ["like", "%attached_to_doctype%"],
	}))


def _tell_the_plan(doctype, name):
	"""Pass an event to the production plan, where that app is installed.

	Never fatal. The unit's own record is the thing that has to be written; a
	plan that misses one event is a worse outcome than a dispatch that refuses
	to save because another app was unhappy.
	"""
	try:
		from upande_summer_flowers.summer_flowers import propagation_feed
	except ImportError:
		return None
	return propagation_feed.feed(doctype, name)


def new_consignment(supplier, variety, qty_received, arrival_date=None,
                    form="Tissue Culture", warehouse=None, rejected_warehouse=None,
                    rate=0, supplier_delivery_note=None, uom=None,
                    propagation_plan=None, notes=None, company=None,
                    unit=None, submit=1, expected_week=None, expected_units=None):
	"""Write down a delivery. Supplier, variety, quantity -- and it has a number.

	Submitted by default: an arrival that sits in draft is one the unit has to
	remember to come back to, and the number it was given at the gate is already
	on the paperwork.
	"""
	_guard("Plant Consignment", "create")
	doc = frappe.new_doc("Plant Consignment")
	doc.arrival_date = getdate(arrival_date or today())
	doc.supplier = supplier
	doc.variety = variety
	doc.form = form
	doc.qty_received = cint(qty_received)
	doc.uom = uom
	doc.rate = flt(rate)
	doc.warehouse = warehouse
	doc.rejected_warehouse = rejected_warehouse
	doc.supplier_delivery_note = supplier_delivery_note
	doc.propagation_plan = propagation_plan
	# The delivery the plan was waiting for, picked when the arrival was typed,
	# so what came stands beside what was due.
	doc.expected_week = expected_week
	doc.expected_units = cint(expected_units)
	doc.notes = notes
	# The shed the phone is standing in decides the company, not whatever
	# company this user happens to default to on the desk. A unit recording
	# for Kaitet Group must not write a Karen Roses receipt because someone
	# set a user default years ago.
	doc.company = company or company_of(unit)
	doc.insert()
	if cint(submit):
		doc.submit()
		_tell_the_plan("Plant Consignment", doc.name)
	return consignment_detail(doc.name)


# ----------------------------------------------------------------------- batches
def create_batch(plant_consignment, qty=None, propagation_unit=None,
                 propagation_method=None, start_date=None,
                 seedling_request=None, notes=None, submit=1):
	"""Take a received consignment onto the bench as a batch.

	The batch inherits the variety, the unit and its number from the arrival, so
	the only decision here is how many of the delivery this batch is -- a lab
	consignment is often split across two benches and two start dates.
	"""
	_guard("Propagation Batch", "create")
	c = frappe.get_doc("Plant Consignment", plant_consignment)
	if c.status != "Received":
		frappe.throw(_("{0} is {1}. Check it in before benching it.").format(
			c.name, c.status))
	if c.form not in PROPAGATABLE_FORMS:
		frappe.throw(_("{0} arrived as {1}, which does not go onto a bench.")
		             .format(c.name, c.form))

	qty = cint(qty) or cint(c.qty_unbatched)
	if qty <= 0:
		frappe.throw(_("There is nothing left of {0} to batch.").format(c.name))

	doc = frappe.new_doc("Propagation Batch")
	doc.plant_consignment = c.name
	doc.start_date = getdate(start_date or today())
	doc.variety = c.variety
	if propagation_method:
		doc.propagation_method = propagation_method
	else:
		doc.propagation_protocol, doc.propagation_method = pm.choose(
			c.variety, c.form, doc.start_date, *doc._planned_for())
	# Where the batch starts depends on what turned up. Tissue culture and
	# unrooted cuttings still have to be stuck; rooted material is past that and
	# starting it at Sticking would invite a log of work nobody did.
	doc.current_stage = pm.first_stage(pm.plan_of(doc), c.form)
	doc.total_cuttings_planned = qty
	doc.total_cuttings_received = qty
	doc.propagation_unit = propagation_unit or c.warehouse
	doc.seedling_request = seedling_request
	doc.company = c.company
	doc.notes = notes
	doc.insert()
	if cint(submit):
		doc.submit()
	return {"batch": doc.name, "consignment": c.name, "code": c.consignment,
	        "stage": doc.current_stage, "qty": qty,
	        "unit": doc.propagation_unit, "docstatus": doc.docstatus}


def move_batches(batches, stage=None, on_date=None, propagation_unit=None,
                 notes=None):
	"""Move a bench, not a batch. Each one judged on its own, nothing silently skipped.

	A failure on one does not stop the rest: the plants have physically moved and
	refusing the whole set because one batch is already at that stage would leave
	the unit with five records that disagree with the bench.
	"""
	_guard("Propagation Batch", "write")
	if isinstance(batches, str):
		batches = frappe.parse_json(batches) if batches.strip().startswith("[") \
			else [b.strip() for b in batches.split(",") if b.strip()]
	if not batches:
		frappe.throw(_("Say which batches moved."))
	if stage and not frappe.db.exists("Propagation Stage", stage):
		frappe.throw(_("{0} is not a nursery stage.").format(stage))

	from upande_propagation.upande_propagation.doctype.propagation_batch.propagation_batch import (
		complete_batch,
	)

	moved, refused = [], []
	for i, name in enumerate(batches):
		# A savepoint per batch: without one, the first refusal would poison the
		# transaction and take the batches that did move down with it.
		point = "move_%d" % i
		frappe.db.savepoint(point)
		try:
			now_at = (complete_batch(name) if stage == COMPLETED
			          else advance_stage(name, stage=stage, notes=notes))
			if propagation_unit:
				frappe.db.set_value("Propagation Batch", name,
				                    "propagation_unit", propagation_unit)
			moved.append({"batch": name, "stage": now_at,
			              "unit": propagation_unit})
		except Exception as e:
			frappe.db.rollback(save_point=point)
			refused.append({"batch": name, "reason": _clean(e)})

	return {"moved": moved, "refused": refused,
	        "stage": stage, "unit": propagation_unit,
	        "on_date": str(getdate(on_date or today()))}


def record_mortality(batches, qty, log_date=None, observations=None):
	"""Losses across one or several batches.

	The quantity is per batch, not split between them: a unit counts the dead
	tray by tray and a figure divided by the server would be a figure nobody
	counted.
	"""
	_guard("Daily Propagation Log", "create")
	if isinstance(batches, str):
		batches = frappe.parse_json(batches) if batches.strip().startswith("[") \
			else [b.strip() for b in batches.split(",") if b.strip()]
	if isinstance(qty, str) and qty.strip().startswith("{"):
		qty = frappe.parse_json(qty)

	written, refused = [], []
	for i, name in enumerate(batches):
		dead = cint(qty.get(name) if isinstance(qty, dict) else qty)
		if dead <= 0:
			continue
		point = "dead_%d" % i
		frappe.db.savepoint(point)
		try:
			doc = frappe.new_doc("Daily Propagation Log")
			doc.propagation_batch = name
			doc.activity_type = "Mortality Count"
			doc.log_date = getdate(log_date or today())
			doc.mortality_today = dead
			doc.observations = observations
			doc.insert()
			# Loss is the one event the ledger can never carry -- nothing moves
			# when a tray fails -- so the plan hears about it from here or not
			# at all.
			_tell_the_plan("Daily Propagation Log", doc.name)
			written.append({"batch": name, "log": doc.name, "mortality": dead})
		except Exception as e:
			frappe.db.rollback(save_point=point)
			refused.append({"batch": name, "reason": _clean(e)})
	return {"written": written, "refused": refused}


# --------------------------------------------------------------------- dispatch
def dispatch_targets(farm=None, unit=None, company=None):
	"""Where seedlings can go: our farms, and the greenhouses on them."""
	_guard("Seedling Dispatch")
	# Plants move between warehouses of one company. A greenhouse on another
	# company's books is not somewhere this unit can send a lorry, and the
	# Stock Entry would refuse it on submit.
	company = company or company_of(unit)
	# Farm is a custom doctype and not every site gives it a disabled flag, a
	# company or a farm_name: filter and read only what this site has.
	farm_filters = {}
	if frappe.db.has_column("Farm", "disabled"):
		farm_filters["disabled"] = 0
	house_filters = {"is_group": 0, "disabled": 0}
	if company:
		if frappe.db.has_column("Farm", "company"):
			farm_filters["company"] = company
		house_filters["company"] = company
	farm_fields = ["name"] + [f for f in ("farm_name", "company") if frappe.db.has_column("Farm", f)]
	farms = frappe.get_all("Farm", filters=farm_filters, fields=farm_fields,
	                       order_by=("farm_name asc" if "farm_name" in farm_fields else "name asc"))
	for f in farms:
		f.setdefault("farm_name", f["name"])
	houses = frappe.get_all(
		"Warehouse", filters=house_filters,
		fields=["name", "warehouse_name", "company"], order_by="name asc",
		limit=500)
	requests = frappe.get_all(
		"Seedling Request",
		filters={"docstatus": 1,
		         "status": ["in", ("Submitted", "In Progress", "Partially Fulfilled")]},
		fields=["name", "farm", "required_by_date", "total_qty_requested",
		        "total_qty_dispatched"], order_by="required_by_date asc", limit=50)
	for r in requests:
		r["outstanding"] = max(0, cint(r["total_qty_requested"])
		                       - cint(r["total_qty_dispatched"]))
		r["required_by_date"] = str(r["required_by_date"]) if r["required_by_date"] else None
	return {"farms": farms, "greenhouses": houses, "requests": requests}


def dispatch_batch(propagation_batch, qty_dispatched, target_greenhouse=None,
                   farm=None, dispatch_date=None, grade=None,
                   seedling_request=None, source_warehouse=None, notes=None,
                   submit=1):
	"""Send seedlings to the farm, and move the stock with them."""
	_guard("Seedling Dispatch", "create")
	doc = frappe.new_doc("Seedling Dispatch")
	doc.dispatch_date = getdate(dispatch_date or today())
	doc.purpose = "Internal Planting"
	doc.propagation_batch = propagation_batch
	doc.qty_dispatched = cint(qty_dispatched)
	doc.grade = grade
	doc.farm = farm
	doc.target_greenhouse = target_greenhouse
	doc.source_warehouse = source_warehouse
	doc.seedling_request = seedling_request
	doc.notes = notes
	doc.insert()
	if cint(submit):
		doc.submit()
		_tell_the_plan("Seedling Dispatch", doc.name)
	doc.reload()
	return {"dispatch": doc.name, "batch": propagation_batch,
	        "qty": cint(doc.qty_dispatched), "stock_entry": doc.stock_entry,
	        "consignment": doc.plant_consignment, "docstatus": doc.docstatus}


# ---------------------------------------------------------------------- reports
def reports(from_date=None, to_date=None, variety=None, farm=None, unit=None,
            company=None):
	"""Consignments in, plants standing, seedlings out -- over one window.

	Three questions a unit manager is asked every week, answered off the same
	documents the screens use, so the report and the screen cannot disagree.
	Stock at hand is the batch rollup, which counts logs rather than typed
	totals: a batch nobody has logged against contributes nothing, deliberately.
	"""
	_guard()
	to_date = getdate(to_date or today())
	from_date = getdate(from_date or add_days(to_date, -90))

	company = company or company_of(unit)

	# --- what came in
	cfilters = {"docstatus": 1,
	            "arrival_date": ["between", [from_date, to_date]]}
	if variety:
		cfilters["variety"] = variety
	if company:
		cfilters["company"] = company
	arrivals = frappe.get_all(
		"Plant Consignment", filters=cfilters,
		fields=["name", "consignment", "arrival_date", "supplier", "variety",
		        "variety_name", "form", "qty_received", "qty_accepted",
		        "qty_rejected", "status", "qc_status"],
		order_by="arrival_date desc")
	for a in arrivals:
		a["arrival_date"] = str(a["arrival_date"])
	received_total = sum(cint(a["qty_received"]) for a in arrivals)
	accepted_total = sum(cint(a["qty_accepted"]) for a in arrivals)
	rejected_total = sum(cint(a["qty_rejected"]) for a in arrivals)

	by_supplier = {}
	for a in arrivals:
		s = by_supplier.setdefault(a["supplier"] or _("unknown"), {
			"supplier": a["supplier"],
			"supplier_name": frappe.get_cached_value(
				"Supplier", a["supplier"], "supplier_name") if a["supplier"] else None,
			"consignments": 0, "received": 0, "accepted": 0, "rejected": 0})
		s["consignments"] += 1
		s["received"] += cint(a["qty_received"])
		s["accepted"] += cint(a["qty_accepted"])
		s["rejected"] += cint(a["qty_rejected"])
	for s in by_supplier.values():
		s["reject_pct"] = (flt(s["rejected"] * 100.0 / s["received"], 1)
		                   if s["received"] else 0.0)

	# --- what is standing
	bfilters = {"docstatus": 1, "current_stage": ["!=", COMPLETED]}
	if company:
		bfilters["company"] = company
	if variety:
		bfilters["variety"] = variety
	if unit:
		bfilters["propagation_unit"] = unit
	standing = frappe.get_all(
		"Propagation Batch", filters=bfilters,
		fields=["name", "variety", "variety_name", "current_stage",
		        "propagation_unit", "start_date", "total_survived",
		        "total_mortality", "available_to_dispatch",
		        "total_cuttings_planned"])
	on_hand = sum(cint(b["total_survived"]) for b in standing)
	ready = sum(cint(b["available_to_dispatch"]) for b in standing)

	by_stage, by_variety, by_unit = {}, {}, {}
	for b in standing:
		for key, bucket, label in (("current_stage", by_stage, "stage"),
		                           ("variety", by_variety, "variety"),
		                           ("propagation_unit", by_unit, "unit")):
			k = b[key] or _("unassigned")
			row = bucket.setdefault(k, {label: k, "batches": 0, "plants": 0,
			                            "ready": 0, "mortality": 0})
			row["batches"] += 1
			row["plants"] += cint(b["total_survived"])
			row["ready"] += cint(b["available_to_dispatch"])
			row["mortality"] += cint(b["total_mortality"])
	for row in by_variety.values():
		row["variety_name"] = frappe.get_cached_value(
			"Item", row["variety"], "item_name") if row["variety"] else None

	# --- what went out
	dfilters = {"docstatus": 1,
	            "dispatch_date": ["between", [from_date, to_date]]}
	if variety:
		dfilters["variety"] = variety
	if farm:
		dfilters["farm"] = farm
	if company:
		dfilters["company"] = company
	dispatches = frappe.get_all(
		"Seedling Dispatch", filters=dfilters,
		fields=["name", "dispatch_date", "propagation_batch", "variety",
		        "variety_name", "qty_dispatched", "farm", "target_greenhouse",
		        "purpose", "grade", "stock_entry", "plant_consignment"],
		order_by="dispatch_date desc")
	for d in dispatches:
		d["dispatch_date"] = str(d["dispatch_date"])
	dispatched_total = sum(cint(d["qty_dispatched"]) for d in dispatches)
	by_farm = {}
	for d in dispatches:
		k = d["farm"] or _("unassigned")
		row = by_farm.setdefault(k, {"farm": k, "dispatches": 0, "plants": 0})
		row["dispatches"] += 1
		row["plants"] += cint(d["qty_dispatched"])

	# --- losses over the same window, off the logs rather than the batch totals
	losses = frappe.db.sql("""
		select sum(l.mortality_today) as dead, count(*) as logs
		from `tabDaily Propagation Log` l
		join `tabPropagation Batch` b on b.name = l.propagation_batch
		where l.log_date between %(from_date)s and %(to_date)s
		  and b.docstatus = 1
		  {variety}
	""".format(variety="and b.variety = %(variety)s" if variety else ""),
		{"from_date": from_date, "to_date": to_date, "variety": variety},
		as_dict=True)[0]

	return {
		"window": {"from_date": str(from_date), "to_date": str(to_date),
		           "variety": variety, "farm": farm, "unit": unit},
		"arrivals": {
			"consignments": len(arrivals),
			"received": received_total,
			"accepted": accepted_total,
			"rejected": rejected_total,
			"reject_pct": (flt(rejected_total * 100.0 / received_total, 1)
			               if received_total else 0.0),
			"by_supplier": sorted(by_supplier.values(),
			                      key=lambda r: -r["received"]),
			"rows": arrivals[:60],
		},
		"stock": {
			"batches": len(standing),
			"on_hand": on_hand,
			"ready_to_dispatch": ready,
			"by_stage": [by_stage[s] for s in pm.display_order() if s in by_stage],
			"by_variety": sorted(by_variety.values(), key=lambda r: -r["plants"]),
			"by_unit": sorted(by_unit.values(), key=lambda r: -r["plants"]),
		},
		"dispatches": {
			"count": len(dispatches),
			"plants": dispatched_total,
			"by_farm": sorted(by_farm.values(), key=lambda r: -r["plants"]),
			"rows": dispatches[:60],
		},
		"losses": {"plants": cint(losses.dead), "logs": cint(losses.logs)},
	}


# ----------------------------------------------------------- motherstock cuttings
def stick_cuttings(log, qty=None, propagation_unit=None, start_date=None):
	"""Stick what a Cutting log cut off a motherstock, as a rooting batch of its own.

	The cuttings take the variety's motherstock-cuttings protocol (rooting weeks
	and loss from the same crop protocol version as the motherstock), and the
	sticking is logged on the new batch at once, so it counts from what went in.
	"""
	_guard("Propagation Batch", "create")
	d = frappe.get_doc("Daily Propagation Log", log)
	if d.activity_type != "Cutting":
		frappe.throw(_("{0} is not a cutting log.").format(d.name))
	if d.stuck_into:
		frappe.throw(_("These cuttings are already stuck, in {0}.").format(d.stuck_into))
	cut = cint(d.qty_done_today)
	qty = cint(qty) or cut
	if qty <= 0:
		frappe.throw(_("Nothing to stick."))
	if qty > cut:
		frappe.throw(_("{0} stems were cut. {1} cannot be stuck from them.").format(cut, qty))
	mother = frappe.get_doc("Propagation Batch", d.propagation_batch)

	protocol = None
	if mother.propagation_protocol:
		src = frappe.db.get_value("Propagation Protocol", mother.propagation_protocol,
		                          ["source_version", "source_way"], as_dict=True)
		if src and src.source_version:
			protocol = frappe.db.get_value("Propagation Protocol", {
				"source_version": src.source_version,
				"source_way": "%s cuttings" % src.source_way, "status": "Active"}, "name")
	if not protocol:
		protocol = frappe.db.get_value("Propagation Protocol", {
			"variety": mother.variety, "route": pm.CUTTINGS_ROUTE, "status": "Active"}, "name")

	b = frappe.new_doc("Propagation Batch")
	b.variety = mother.variety
	b.from_batch = mother.name
	b.propagation_protocol = protocol
	b.propagation_method = None if protocol else pm.CUTTINGS_ROUTE
	b.start_date = getdate(start_date or d.log_date or today())
	b.total_cuttings_planned = qty
	b.propagation_unit = propagation_unit or mother.propagation_unit
	b.company = mother.company
	b.seedling_request = mother.seedling_request
	b.insert()
	b.submit()

	stuck = frappe.new_doc("Daily Propagation Log")
	stuck.propagation_batch = b.name
	stuck.activity_type = "Sticking"
	stuck.log_date = b.start_date
	stuck.qty_done_today = qty
	stuck.observations = _("Cuttings off {0}").format(mother.name)
	stuck.insert()

	frappe.db.set_value("Daily Propagation Log", d.name, "stuck_into", b.name)
	return {"batch": b.name, "protocol": protocol, "route": b.propagation_method,
	        "stage": frappe.db.get_value("Propagation Batch", b.name, "current_stage"),
	        "stuck": qty, "from": mother.name}
