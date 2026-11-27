"""Stages, activities and starting routes, so a site works before anyone sets up a crop.

Only what is missing is created; anything already there is left as the farm
has it. The rose ladder the app always had becomes the route "Own-root
Cutting", so batches already on a bench keep the stages they had.
"""

import frappe

# name, type, occupies, can go to the farm, order
STAGES = [
	("Sowing", "Starting material", "Tray", 0, 10),
	("Deflasking", "Starting material", "Tray", 0, 20),
	("Budwood", "Starting material", "", 0, 25),
	("Cutting", "Starting material", "", 0, 30),
	("Sticking", "Growing", "Trough", 0, 40),
	("Germination", "Growing", "Tray", 0, 50),
	("Acclimatisation", "Growing", "Tray", 0, 60),
	("Tray", "Growing", "Tray", 0, 62),
	("Pot", "Growing", "Pot", 0, 64),
	("Callusing", "Growing", "Trough", 0, 70),
	("Rooting", "Growing", "Trough", 0, 80),
	("Rootstock Growing", "Growing", "Pot", 0, 90),
	("Grafting", "Growing", "Pot", 0, 100),
	("Potting", "Growing", "Pot", 0, 110),
	("Nursery", "Growing", "Bed", 0, 120),
	("Hardening", "Growing", "Bed", 1, 130),
	("Ready for Dispatch", "Ready", "Bed", 1, 140),
	("Completed", "Finished", "", 1, 999),
]

# name, counts what is put in, allowed at any stage, records a disease, records losses,
# adds plants
ACTIVITIES = [
	("Cutting", 1, 0, 0, 0),
	("Sticking", 1, 0, 0, 0),
	("Sowing", 1, 0, 0, 0),
	("Deflasking", 1, 0, 0, 0),
	("Germination Count", 0, 0, 0, 0),
	("Grafting Count", 1, 0, 0, 0),
	("Rooting Count", 0, 0, 0, 0),
	("Potting Count", 0, 0, 0, 0),
	("Nursery Count", 0, 0, 0, 0),
	("Hardening Count", 0, 0, 0, 0),
	("Dispatch Count", 0, 0, 0, 0),
	("Mortality Count", 0, 1, 0, 1),
	("Disease / Scouting", 0, 1, 1, 0),
	("Refill", 0, 1, 0, 0, 1),
]

ROSE_LADDER = [
	("Cutting", "Cutting"),
	("Sticking", "Sticking"),
	("Callusing", None),
	("Rooting", "Germination Count"),
	("Nursery", "Nursery Count"),
	("Hardening", "Hardening Count"),
	("Ready for Dispatch", "Dispatch Count"),
]

# name, crop type, arrives as, default, grafted, [(stage, counted by)]
ROUTES = [
	("Own-root Cutting", "", "", 1, 0, ROSE_LADDER),
	("Grafting (T-bud)", "Rose", "", 0, 1, ROSE_LADDER),
	("Grafting (Splice)", "Rose", "", 0, 1, ROSE_LADDER),
	("Stenting", "Rose", "", 0, 1, ROSE_LADDER),
	("Tissue Culture Plantlets", "Summer Flower", "Tissue Culture", 1, 0, [
		("Tray", "Sticking"),
		("Ready for Dispatch", "Dispatch Count"),
	]),
	("Rooted Cuttings Bought In", "Summer Flower", "Rooted Cuttings", 1, 0, [
		("Rooting", "Germination Count"),
		("Nursery", "Nursery Count"),
		("Hardening", "Hardening Count"),
		("Ready for Dispatch", "Dispatch Count"),
	]),
	("Raised from Seed", "", "", 0, 0, [
		("Sowing", "Sowing"),
		("Germination", "Germination Count"),
		("Nursery", "Nursery Count"),
		("Hardening", "Hardening Count"),
		("Ready for Dispatch", "Dispatch Count"),
	]),
	("Rose Budwood Grafting", "Rose", "", 1, 1, [
		("Budwood", None),
		("Grafting", "Grafting Count"),
		("Sticking", "Sticking"),
		("Callusing", None),
		("Rooting", "Rooting Count"),
		("Hardening", "Hardening Count"),
		("Ready for Dispatch", "Dispatch Count"),
	]),
	("Avocado Seed and Graft", "Avocado", "", 1, 1, [
		("Sowing", "Sowing"),
		("Germination", "Germination Count"),
		("Grafting", "Grafting Count"),
		("Hardening", "Hardening Count"),
		("Ready for Dispatch", "Dispatch Count"),
	]),
	("Motherstock Cuttings", "", "", 0, 0, [
		("Rooting", "Sticking"),
		("Ready for Dispatch", "Dispatch Count"),
	]),
	("Grafted on Seedling Rootstock", "", "", 0, 1, [
		("Sowing", "Sowing"),
		("Germination", "Germination Count"),
		("Rootstock Growing", "Potting Count"),
		("Grafting", "Grafting Count"),
		("Hardening", "Hardening Count"),
		("Ready for Dispatch", "Dispatch Count"),
	]),
]


def _settings_days():
	try:
		rows = frappe.get_all("Propagation Stage Duration",
		                      filters={"parenttype": "Propagation Settings"},
		                      fields=["stage", "expected_days"])
	except Exception:
		return {}
	return {r.stage: r.expected_days for r in rows if r.stage}


def execute():
	if not frappe.db.table_exists("Propagation Route"):
		return
	from upande_propagation.patches.v1_0.seed_propagation_settings import DEFAULT_DURATIONS

	days = dict(DEFAULT_DURATIONS)
	days.update(_settings_days())

	for name, kind, occupies, dispatch, order in STAGES:
		if frappe.db.exists("Propagation Stage", name):
			continue
		frappe.get_doc({
			"doctype": "Propagation Stage", "stage_name": name, "stage_type": kind,
			"occupies": occupies, "can_dispatch": dispatch, "sort_order": order,
			"default_weeks": round((days.get(name) or 0) / 7.0),
		}).insert(ignore_permissions=True)

	for name, starts, always, scouting, losses, *more in ACTIVITIES:
		adds = more[0] if more else 0
		if frappe.db.exists("Propagation Activity", name):
			# What an activity does is part of the app, not a preference.
			frappe.db.set_value("Propagation Activity", name, {
				"starts_count": starts, "always_allowed": always, "adds_plants": adds})
			continue
		frappe.get_doc({
			"doctype": "Propagation Activity", "activity_name": name, "starts_count": starts,
			"always_allowed": always, "is_scouting": scouting, "records_losses": losses,
			"adds_plants": adds,
		}).insert(ignore_permissions=True)

	for name in ("Rose", "Spray Rose", "Summer Flower", "Avocado", "Other"):
		if not frappe.db.exists("Crop Type", name):
			frappe.get_doc({"doctype": "Crop Type", "crop_type_name": name}).insert(ignore_permissions=True)

	for name, crop, arrives, default, grafted, ladder in ROUTES:
		if frappe.db.exists("Propagation Route", name):
			continue
		frappe.get_doc({
			"doctype": "Propagation Route", "route_name": name, "crop_type": crop,
			"arrives_as": arrives,
			"is_default": default, "needs_rootstock": grafted,
			"stages": [{"stage": s, "count_activity": a} for s, a in ladder],
		}).insert(ignore_permissions=True)

	# What each route's forms show, worked out from its stages.
	for name in frappe.get_all("Propagation Route", pluck="name"):
		route = frappe.get_doc("Propagation Route", name)
		route.set_flags()
		route.db_update()
		frappe.db.sql("""update `tabPropagation Protocol` set from_stems=%s, has_rooting=%s
			where route=%s""", (route.from_stems, route.has_rooting, name))
		frappe.db.sql("""update `tabPropagation Batch` set from_stems=%s, has_rooting=%s,
			needs_rootstock=%s where propagation_method=%s""",
		              (route.from_stems, route.has_rooting, route.needs_rootstock, name))
