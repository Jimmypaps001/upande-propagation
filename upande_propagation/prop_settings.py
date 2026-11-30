# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""Propagation Settings, read the same way by the desk and the phone.

A switch nobody has saved yet reads as its default, so a site upgraded to a
version with new switches behaves as it did until someone turns one off.
"""

import frappe
from frappe.utils import cint

DOCTYPE = "Propagation Settings"

ON = {
	"use_plants_wanted": 1,
	"allow_refills": 1,
	"next_stage_count_moves": 1,
	"link_consignments_to_plans": 1,
	"materials_from_bom": 1,
	"require_protocol": 0,
	"allow_previous_stage_logs": 0,
	"app_new_consignment": 1,
	"app_new_batch": 1,
	"app_move_batches": 1,
	"app_stick_cuttings": 1,
	"app_request_materials": 1,
	"app_dispatch": 1,
}

VALUES = ("plan_source", "default_company", "default_propagation_unit", "default_route", "default_request_type",
          "default_issue_warehouse", "default_expense_account", "max_backdate_days",
          "add_on_window_days")

APP = {
	"app_new_consignment": "record deliveries",
	"app_new_batch": "start batches",
	"app_move_batches": "move batches",
	"app_stick_cuttings": "stick cuttings",
	"app_request_materials": "request materials",
	"app_dispatch": "dispatch to farms",
}


def _raw(field):
	try:
		return frappe.db.get_single_value(DOCTYPE, field, cache=True)
	except Exception:
		return None


def on(field):
	"""A switch: its saved value, or its default if it was never saved."""
	rows = frappe.db.sql("select value from `tabSingles` where doctype=%s and field=%s",
	                     (DOCTYPE, field))
	saved = rows[0][0] if rows else None
	if saved is None:
		return bool(ON.get(field, 0))
	return bool(cint(saved))


def value(field, default=None):
	v = _raw(field)
	return v if v not in (None, "") else default


def app_allows(field):
	"""Refuse a phone call for something switched off in Propagation Settings."""
	if not on(field):
		frappe.throw(frappe._("The app cannot {0} here: it is switched off in Propagation "
		                      "Settings.").format(APP.get(field, field)),
		             frappe.PermissionError)


def uses_production_planning():
	return (value("plan_source") or "Both") in ("Both", "Production Planning")


def uses_seedling_requests():
	return (value("plan_source") or "Both") in ("Both", "Seedling Requests")


def add_on_window_days():
	"""Days after a batch starts that more can be put into it. 0: no limit."""
	v = _raw("add_on_window_days")
	return 7 if v in (None, "") else cint(v)


def everything():
	"""What the phone needs to know to show only what is switched on."""
	out = {f: on(f) for f in ON}
	out.update({f: value(f) for f in VALUES})
	out["max_backdate_days"] = cint(out["max_backdate_days"])
	out["add_on_window_days"] = add_on_window_days()
	return out


def write_defaults():
	"""Save every switch nobody has saved yet, at its default.

	Otherwise the form shows an unsaved switch unticked while the code treats it
	as on -- and saving the form as it stands would switch it off."""
	for field, default in list(ON.items()) + [("default_request_type", "Material Issue"),
	                                          ("plan_source", "Both"), ("add_on_window_days", 7)]:
		exists = frappe.db.sql("select 1 from `tabSingles` where doctype=%s and field=%s",
		                       (DOCTYPE, field))
		if not exists:
			frappe.db.set_single_value(DOCTYPE, field, default)
