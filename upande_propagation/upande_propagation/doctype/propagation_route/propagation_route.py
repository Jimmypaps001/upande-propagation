# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import cint

from upande_propagation import methods as pm


class PropagationRoute(Document):
	def validate(self):
		pm.check_stage_rows(self)
		if cint(self.is_default):
			self.clear_other_defaults()

	def clear_other_defaults(self):
		"""One default per crop type and arrival form."""
		filters = {"is_default": 1, "name": ["!=", self.name],
		           "crop_type": self.crop_type or ["is", "not set"],
		           "arrives_as": self.arrives_as or ["is", "not set"]}
		for other in frappe.get_all("Propagation Route", filters=filters, pluck="name"):
			frappe.db.set_value("Propagation Route", other, "is_default", 0)

	def on_update(self):
		frappe.clear_document_cache("Propagation Route", self.name)
		# Protocols on this route follow its stages.
		ours = [r.stage for r in self.stages]
		for name in frappe.get_all("Propagation Protocol",
		                           filters={"route": self.name, "status": ["!=", "Retired"]},
		                           pluck="name"):
			doc = frappe.get_doc("Propagation Protocol", name)
			if [r.stage for r in doc.stages] != ours:
				doc.flags.ignore_permissions = True
				doc.save()
