# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""Propagation protocols made from summer-flower crop protocol versions.

A summer-flower version already says, for every way its material comes in,
the stages it goes through, the weeks and the loss at each, and when the
plants are lifted. The production plan is worked out from exactly those
figures, so the propagation unit has to work to them too, or the plants
the plan counted on are not the plants that come off the bench.

So each way with propagation work in it becomes a Propagation Protocol for
the variety and farm, on a Propagation Route named after the material route:

	TC > Rooting > Plants            Rooting is the unit's work, lifted to the farm
	Tubers > Sprouting > Rooting     both are the unit's work
	TC > Plants, Bought as plants    nothing for the unit; straight to the ground

The stage rows come from crop_protocol.route_chains -- the same rows the plan
reads -- so a stage's weeks and loss on the bench are the plan's weeks and
loss, never a second copy typed in somewhere else.

Does nothing on a site without summer flowers.
"""

import frappe
from frappe import _
from frappe.utils import cint, flt

PROTOCOL = "Propagation Protocol"
ROUTE = "Propagation Route"
VERSION = "Crop Protocol Version"

# What arrives at the unit, for each way's first stage.
ARRIVES_AS = {
	"TC": "Tissue Culture",
	"Roots": "Roots",
	"Roots (Own)": "Roots",
	"Seeds": "Seeds",
	"Budwoods": "Unrooted Cuttings",
	"Cuttings (Own)": "Unrooted Cuttings",
	"Bought-in Plants": "Plants",
}
CROP_TYPE = {"Summer Flower": "Summer Flower", "Rose": "Rose", "Other": "Other"}
ENTRY_KINDS = ("Bought", "Taken from own crop")
END_KINDS = ("End",)
STATUS = {"Active": "Active", "Superseded": "Retired"}
CUTTINGS_ROUTE = "Motherstock Cuttings"


def available():
	return frappe.db.table_exists(VERSION) and frappe.db.table_exists(PROTOCOL)


def _kind(stage):
	return frappe.get_cached_value("Material Stage", stage, "kind") if stage else None


def _unit_stages(names):
	"""The stages of a way that are the unit's work: not what arrives, not the planting."""
	return [s for s in names if _kind(s) not in ENTRY_KINDS + END_KINDS and s != "Plants"]


def _route_names():
	"""{stage list: material route name}. Where routes share a stage list, the one
	most ways use wins, so a version whose ways table is out of step still lands
	on the route everybody knows it by."""
	used = {}
	for r in frappe.get_all("Crop Protocol Way", fields=["route"]):
		used[r.route] = used.get(r.route, 0) + 1
	out = {}
	for name in frappe.get_all("Material Route", pluck="name"):
		key = tuple(frappe.get_all("Material Route Stage", filters={"parent": name},
		                           pluck="stage", order_by="idx"))
		best = out.get(key)
		if not best or (used.get(name, 0), name != "Test") > (used.get(best, 0), best != "Test"):
			out[key] = name
	return out


def ways_of(v):
	"""Each way in of a version: its route, entry, the unit's stages, lifts and share.

	The stage rows are the plan's own (crop_protocol.route_chains). Two things
	are added that the plan's route takes as read:

	  - a motherstock is cut, and its cuttings rooted, before plants reach the
	    farm: Motherstock is followed by Rooting for the version's sticking-to-
	    planting weeks;
	  - plants leave the unit at the end of its last stage: Ready for Dispatch.

	Where the plan plants from lifts, the first lift is when plants are ready, so
	the last stage on the bench is lengthened or shortened to meet it.
	"""
	from upande_production.summer_flowers import crop_protocol as cp

	chains = cp.route_chains(v)
	ways = list(v.get("ways") or [])
	known = _route_names()
	out = []
	for i, chain in enumerate(chains):
		names = [st.stage for st, _steps in chain]
		way = ways[i] if len(ways) == len(chains) else None
		route = (way.route if way and way.route
		         else known.get(tuple(names)) or " → ".join(names))
		unit = []
		mother = False
		for st, steps in chain:
			if st.stage not in _unit_stages([st.stage]):
				continue
			weeks, loss = cp.block_weeks(st, steps), flt(st.get("loss_pct"))
			if _kind(st.stage) == "Motherstock":
				# Plantlets into trays, then pots, then cut for as long as the
				# motherstock lives. What leaves is cuttings, not these plants.
				mother = True
				tray, pot = cint(v.get("weeks_on_tray")), cint(v.get("weeks_on_pot"))
				if not (tray or pot):
					tray = weeks
				unit += [{"stage": "Tray", "weeks": tray, "loss_pct": loss},
				         {"stage": "Pot", "weeks": pot, "loss_pct": 0.0},
				         {"stage": "Cutting", "loss_pct": 0.0,
				          "weeks": cint(v.get("motherstock_life_weeks"))}]
			elif names[0] == "TC" and st.stage in ("Rooting", "Propagation"):
				# Tissue culture stays in its trays until it is planted out.
				unit.append({"stage": "Tray", "weeks": weeks, "loss_pct": loss})
			else:
				unit.append({"stage": st.stage, "weeks": weeks, "loss_pct": loss})
		lifts = _lifts(v, names)
		note = None
		if unit and not mother:
			first = min((cint(x.get("weeks_after")) for x in lifts), default=None)
			bench = sum(cint(u["weeks"]) for u in unit)
			if first is not None and first != bench:
				last = unit[-1]
				last["weeks"] = max(0, cint(last["weeks"]) + first - bench)
				note = _("{0} weeks on the bench, but the plan lifts the first plants "
				         "{1} weeks after arrival").format(bench, first)
			unit.append({"stage": "Ready for Dispatch", "weeks": 0, "loss_pct": 0.0})
		out.append({
			"route": route, "entry": names[0] if names else None,
			"stages": unit, "share_pct": flt(way.share_pct) if way else 100.0,
			"lifts": lifts, "note": note,
		})
		if mother:
			# What is cut off the motherstock is stuck and rooted on its own batch.
			success = flt(way.rooting_success_pct) if way and flt(way.rooting_success_pct) \
				else flt(v.get("rooting_success_pct"))
			out.append({
				"route": CUTTINGS_ROUTE, "source_way": "%s cuttings" % route,
				"entry": "Cuttings (Own)", "share_pct": 0.0, "lifts": [], "note": None,
				"stages": [{"stage": "Rooting", "weeks": cint(v.get("sticking_to_planting_weeks")),
				            "loss_pct": round(100.0 - success, 4) if success else 0.0},
				           {"stage": "Ready for Dispatch", "weeks": 0, "loss_pct": 0.0}],
			})
	return out


def _lifts(v, names):
	try:
		from upande_crop_material_planning.summer_flowers import plan_overview as po

		return po._lifts(v, names) or []
	except Exception:
		return []


def _ensure_stage(name, order):
	if frappe.db.exists("Propagation Stage", name):
		return
	occupies = {"Motherstock": "Pot", "Cooling": ""}.get(name, "Trough")
	frappe.get_doc({"doctype": "Propagation Stage", "stage_name": name, "stage_type": "Growing",
	                "occupies": occupies, "sort_order": order}).insert(ignore_permissions=True)


def _count_activity(row, first, entry):
	"""What is counted to say a batch has reached this stage."""
	stage = row["stage"]
	fixed = {"Ready for Dispatch": "Dispatch Count", "Pot": "Potting Count",
	         "Cutting": "Cutting"}
	if stage in fixed:
		return fixed[stage]
	if first:
		return "Sowing" if entry == "Seeds" else "Sticking"
	name = "%s Count" % stage
	if not frappe.db.exists("Propagation Activity", name):
		frappe.get_doc({"doctype": "Propagation Activity",
		                "activity_name": name}).insert(ignore_permissions=True)
	return name


def ensure_route(way, crop_type):
	"""The Propagation Route for one material route, made the first time it is met."""
	name = way["route"]
	stages = way["stages"]
	order = 81
	for s in stages:
		_ensure_stage(s["stage"], order)
		order += 1
	rows = []
	for i, s in enumerate(stages):
		rows.append({"stage": s["stage"], "weeks": s["weeks"], "loss_pct": s["loss_pct"],
		             "count_activity": _count_activity(s, i == 0, way["entry"]),
		             "can_dispatch": 1 if s["stage"] == "Ready for Dispatch" else 0})
	if frappe.db.exists(ROUTE, name):
		doc = frappe.get_doc(ROUTE, name)
		if doc.crop_type and doc.crop_type != crop_type:
			# Met again for another crop type: the route is shared by both.
			doc.db_set("crop_type", None)
			frappe.clear_document_cache(ROUTE, name)
		if [(r.stage, r.count_activity) for r in doc.stages] == \
				[(r["stage"], r["count_activity"]) for r in rows]:
			return name
		doc.set("stages", rows)
	else:
		doc = frappe.get_doc({"doctype": ROUTE, "route_name": name, "crop_type": crop_type,
		                      "arrives_as": ARRIVES_AS.get(way["entry"]) or "", "stages": rows})
	doc.flags.ignore_permissions = True
	doc.flags.keep_weeks = True
	doc.save()
	return name


def sync_version(version):
	"""Make or refresh the propagation protocols of one crop protocol version.

	Returns one line per way: the protocol it now has, or why it has none.
	"""
	if not available():
		return []
	v = version if hasattr(version, "doctype") else frappe.get_doc(VERSION, version)
	crop_type = CROP_TYPE.get(v.get("crop_class") or "Summer Flower", "Summer Flower")
	if not frappe.db.exists("Crop Type", crop_type):
		frappe.get_doc({"doctype": "Crop Type", "crop_type_name": crop_type}).insert(ignore_permissions=True)
	status = STATUS.get(v.version_status, "Draft")
	done = []
	for way in ways_of(v):
		source_way = way.get("source_way") or way["route"]
		existing = frappe.db.get_value(PROTOCOL, {"source_version": v.name,
		                                          "source_way": source_way}, "name")
		if not way["stages"]:
			if existing:
				frappe.db.set_value(PROTOCOL, existing, "status", "Retired")
			done.append({"way": source_way, "protocol": None,
			             "why": _("goes straight to planting")})
			continue
		route = ensure_route(way, crop_type)
		doc = frappe.get_doc(PROTOCOL, existing) if existing else frappe.new_doc(PROTOCOL)
		doc.update({"variety": v.variety, "crop_type": crop_type, "route": route,
		            "farm": v.get("farm"), "source_version": v.name, "source_way": source_way,
		            "status": status, "effective_from": v.get("effective_from")})
		mine = {s["stage"]: s for s in way["stages"]}
		doc.set("stages", [])
		for r in frappe.get_cached_doc(ROUTE, route).stages:
			s = mine.get(r.stage) or {}
			doc.append("stages", {"stage": r.stage, "weeks": cint(s.get("weeks", r.weeks)),
			                      "loss_pct": flt(s.get("loss_pct", r.loss_pct)),
			                      "count_activity": r.count_activity,
			                      "can_dispatch": r.can_dispatch})
		doc.set("lifts", [{"lift_no": cint(x.get("lift_no")) or i + 1,
		                   "weeks_after_start": cint(x.get("weeks_after")),
		                   "share_pct": flt(x.get("share_pct"))}
		                  for i, x in enumerate(way["lifts"])])
		doc.flags.ignore_permissions = True
		doc.flags.from_crop_protocol = True
		doc.flags.keep_weeks = True
		doc.save()
		done.append({"way": source_way, "protocol": doc.name, "status": doc.status,
		             "note": way.get("note"),
		             "weeks": cint(doc.total_weeks), "survival_pct": flt(doc.survival_pct)})
	return done


def on_version_update(doc, method=None):
	"""Crop Protocol Version hook. A failure here never stops the version saving."""
	if not available():
		return
	try:
		sync_version(doc.name)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Propagation protocol from %s" % doc.name)


@frappe.whitelist()
def sync_all(only_active=1):
	"""Make the propagation protocols of every (active) crop protocol version."""
	frappe.only_for(("System Manager", "Agriculture Manager"))
	if not available():
		return {}
	filters = {"version_status": "Active"} if cint(only_active) else {}
	out = {}
	for name in frappe.get_all(VERSION, filters=filters, pluck="name"):
		try:
			out[name] = sync_version(name)
		except Exception as e:
			frappe.log_error(frappe.get_traceback(), "Propagation protocol from %s" % name)
			out[name] = [{"error": frappe.utils.strip_html(str(e))[:200]}]
	return out
