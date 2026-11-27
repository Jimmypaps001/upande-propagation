# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt
"""A write from the phone happens once, however often it is sent.

Greenhouse signal drops, people tap twice, and an app retries what timed out.
Each write the app makes carries a client_id it generated for that one action;
the first time the server sees it, it does the work and keeps the answer, and
every later arrival of the same id gets that answer back and changes nothing.

A call without a client_id is done as before, so older app builds still work.
"""

import functools
import inspect
import json

import frappe

DOCTYPE = "Propagation Client Request"


def declared(fn, kwargs):
	"""Only the arguments fn declares: the app sends its unit with every call, and
	Frappe drops what a method does not declare -- this keeps that true behind a
	wrapper that takes anything."""
	spec = inspect.getfullargspec(fn)
	if spec.varkw:
		return kwargs
	names = set(spec.args) | set(spec.kwonlyargs)
	return {k: v for k, v in kwargs.items() if k in names}


def once(fn):
	@functools.wraps(fn)
	def wrapper(*args, **kwargs):
		client_id = (kwargs.pop("client_id", None) or frappe.form_dict.get("client_id") or "").strip()
		kwargs = declared(fn, kwargs)
		if not client_id or not frappe.db.table_exists(DOCTYPE):
			return fn(*args, **kwargs)
		key = "%s:%s" % (frappe.session.user, client_id[:100])
		seen = frappe.db.get_value(DOCTYPE, {"client_id": key}, "result")
		if seen is not None:
			return json.loads(seen) if seen else None
		result = fn(*args, **kwargs)
		frappe.get_doc({
			"doctype": DOCTYPE, "client_id": key, "method": fn.__name__,
			"user": frappe.session.user,
			"result": json.dumps(result, default=str),
		}).insert(ignore_permissions=True)
		return result

	return wrapper
