# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt
"""Material Request -> Propagation Batch, so a batch can ask stores for what it needs."""

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields


def execute():
	create_custom_fields({
		"Material Request": [{
			"fieldname": "custom_propagation_batch",
			"fieldtype": "Link",
			"label": "Propagation batch",
			"options": "Propagation Batch",
			"insert_after": "material_request_type",
			"search_index": 1,
			"no_copy": 1,
		}],
	}, update=True)
	frappe.clear_cache(doctype="Material Request")
