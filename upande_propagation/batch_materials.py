# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""Materials for a batch, requested and issued the way stores already works.

The same arrangement as an asset repair's materials:

  1. The batch lists what it needs (trays, medium, hormone, plantlets...).
  2. Request Materials raises a Material Request pointed at the batch, for
     what is still outstanding. A batch may raise any number of them.
  3. Stores issues it the ordinary way, Material Request -> Material Issue,
     and that is what moves stock.
  4. What was requested and what was issued are written back onto the
     batch's table from those documents -- an item issued against the batch
     that was never listed is added -- and its material cost follows.

Cancelled requests and issues drop out; deleted ones simply cease to count.
"""

import frappe
from frappe import _
from frappe.utils import flt, nowdate

LINK_FIELD = "custom_propagation_batch"
ISSUE = "Material Issue"


def _requests(batch, submitted_only=False):
	if not frappe.db.has_column("Material Request", LINK_FIELD):
		return []
	filters = {LINK_FIELD: batch, "docstatus": 1 if submitted_only else ["!=", 2]}
	return frappe.get_all("Material Request", filters=filters,
	                      fields=["name", "material_request_type", "status", "docstatus",
	                              "transaction_date"], order_by="creation asc")


def tally(batch):
	"""{item: {requested, issued, amount, warehouse}} from the batch's documents."""
	out = {}
	names = [r.name for r in _requests(batch, submitted_only=True)]
	if not names:
		return out
	for row in frappe.get_all("Material Request Item", filters={"parent": ["in", names]},
	                          fields=["item_code", "qty", "stock_qty", "warehouse"]):
		e = out.setdefault(row.item_code, {"requested": 0.0, "issued": 0.0, "amount": 0.0,
		                                   "warehouse": row.warehouse})
		e["requested"] += flt(row.stock_qty) or flt(row.qty)
	for row in frappe.db.sql("""
			select d.item_code, d.transfer_qty, d.qty, d.basic_amount, d.s_warehouse
			from `tabStock Entry Detail` d join `tabStock Entry` se on se.name = d.parent
			where se.docstatus = 1 and d.material_request in %(names)s
			  and ifnull(d.s_warehouse, '') != ''""", {"names": names}, as_dict=True):
		e = out.setdefault(row.item_code, {"requested": 0.0, "issued": 0.0, "amount": 0.0,
		                                   "warehouse": row.s_warehouse})
		e["issued"] += flt(row.transfer_qty) or flt(row.qty)
		e["amount"] += flt(row.basic_amount)
	return out


def refresh(batch):
	"""Write what was requested and issued back onto the batch's materials."""
	if not batch or not frappe.db.exists("Propagation Batch", batch):
		return
	doc = frappe.get_doc("Propagation Batch", batch)
	got = tally(batch)
	seen = set()
	for row in doc.get("materials") or []:
		e = got.get(row.item_code) if row.item_code not in seen else None
		seen.add(row.item_code)
		row.requested_qty = flt(e["requested"]) if e else 0
		row.issued_qty = flt(e["issued"]) if e else 0
		row.amount = flt(e["amount"]) if e else 0
		row.rate = flt(row.amount / row.issued_qty) if row.issued_qty else 0
	for item, e in got.items():
		if item in seen:
			continue
		# Issued against the batch without being listed: it is on the record anyway.
		doc.append("materials", {
			"item_code": item, "warehouse": e["warehouse"], "qty": e["requested"] or e["issued"],
			"requested_qty": e["requested"], "issued_qty": e["issued"], "amount": e["amount"],
			"rate": flt(e["amount"] / e["issued"]) if e["issued"] else 0,
		})
	issued_cost = sum(flt(r.amount) for r in doc.get("materials") or [])
	if issued_cost or doc.get("materials"):
		doc.material_cost = issued_cost
	doc.flags.ignore_permissions = True
	doc.flags.ignore_validate_update_after_submit = True
	doc.save()


# ------------------------------------------------------------------- hooks
def on_request_change(doc, method=None):
	"""Material Request submitted, cancelled or deleted."""
	if doc.get(LINK_FIELD):
		refresh(doc.get(LINK_FIELD))


def on_stock_entry_change(doc, method=None):
	"""A Stock Entry issuing against a batch's request."""
	requests = {i.material_request for i in doc.get("items") or [] if i.get("material_request")}
	if not requests or not frappe.db.has_column("Material Request", LINK_FIELD):
		return
	for batch in {frappe.db.get_value("Material Request", r, LINK_FIELD) for r in requests}:
		if batch:
			refresh(batch)


# ------------------------------------------------------------- the form
@frappe.whitelist()
def materials(batch):
	"""The batch's requests and what is still to request."""
	doc = frappe.get_doc("Propagation Batch", batch)
	doc.check_permission("read")
	return {
		"requests": _requests(batch),
		"outstanding": [
			{"item_code": r.item_code, "item_name": r.item_name, "uom": r.uom,
			 "warehouse": r.warehouse, "qty": flt(r.qty) - flt(r.requested_qty)}
			for r in doc.get("materials") or [] if flt(r.qty) - flt(r.requested_qty) > 0],
	}


def _expense_account(item_code, company):
	"""The account an issue to this batch is expensed to: the item's, else the company's."""
	from upande_propagation import prop_settings as ps

	account = frappe.db.get_value("Item Default", {"parent": item_code, "company": company},
	                              "expense_account")
	return (account or ps.value("default_expense_account")
	        or frappe.get_cached_value("Company", company, "default_expense_account"))


@frappe.whitelist()
def make_material_request(batch, request_type=None):
	"""A new request pointed at the batch, prefilled with what is still to request."""
	doc = frappe.get_doc("Propagation Batch", batch)
	doc.check_permission("read")
	mr = frappe.new_doc("Material Request")
	from upande_propagation import prop_settings as ps

	mr.material_request_type = request_type or ps.value("default_request_type") or ISSUE
	mr.company = doc.company
	mr.transaction_date = nowdate()
	mr.schedule_date = nowdate()
	mr.set(LINK_FIELD, doc.name)
	for r in materials(batch)["outstanding"]:
		mr.append("items", {"item_code": r["item_code"], "item_name": r["item_name"],
		                    "qty": r["qty"], "uom": r["uom"], "stock_uom": r["uom"],
		                    "conversion_factor": 1,
		                    "warehouse": r["warehouse"] or ps.value("default_issue_warehouse"),
		                    "schedule_date": nowdate()})
	for row in mr.items:
		row.expense_account = row.get("expense_account") or _expense_account(row.item_code, doc.company)
	if not mr.get("items"):
		frappe.throw(_("Everything listed under Materials has been requested. Add what else "
		               "the batch needs to the table first."))
	return mr.as_dict()
