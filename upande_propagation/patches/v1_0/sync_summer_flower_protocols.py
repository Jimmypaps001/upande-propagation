"""Propagation protocols for every active summer-flower crop protocol version."""

import frappe


def execute():
	from upande_propagation import summer_flowers

	if not summer_flowers.available():
		return
	frappe.flags.in_patch = True
	for name in frappe.get_all("Crop Protocol Version", filters={"version_status": "Active"},
	                           pluck="name"):
		try:
			summer_flowers.sync_version(name)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "Propagation protocol from %s" % name)
