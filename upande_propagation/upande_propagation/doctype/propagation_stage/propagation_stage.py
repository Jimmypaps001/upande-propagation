# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class PropagationStage(Document):
	def on_trash(self):
		if self.name == "Completed":
			frappe.throw(_("Completed is where every batch ends and cannot be deleted."))
