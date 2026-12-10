# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""Take over the Summer Flower propagation and motherstock doctypes from upande_summer_flowers when that app goes.

`bench uninstall-app upande_summer_flowers` deletes every DocType whose module is "Summer Flowers" and drops its
table. On Margin Par these eleven hold real records (the propagation and motherstock plans, their weeks, intake and
sources, the procurement plan's propagation allocation) and no other app ships them: this app ships them now
(live's definitions, module "Upande Propagation"), and the DocType rows have to move into this app's module before
the uninstall, so it finds nothing of ours in "Summer Flowers".

When. Not while upande_summer_flowers is installed: that app re-imports its own JSON on every migrate (its file's
hash differs from the one stored once this app's copy was imported), so a row moved early goes back to "Summer
Flowers" and every migrate imports both copies in turn. So:

* before_app_uninstall: the move, in the uninstall's own transaction (a dry run rolls it back). This is the step
  that matters, whatever order the go-live steps are run in.
* while upande_summer_flowers is installed, this app's files for these doctypes are not imported over a row that
  app still owns (install_guard, from before_install and before_migrate): no import back and forth.
* once upande_summer_flowers is not installed: the pre_model_sync patch (v1_1.adopt_summer_flowers_doctypes) and
  before_migrate move whatever is still in "Summer Flowers" (an app taken off the site without its uninstall), so
  migrate imports this app's JSON onto the existing tables instead of remove_orphan_doctypes deleting the rows.

Ownership only: no record, table or column is created, dropped or renamed here. Idempotent; a no-op where nothing
is in "Summer Flowers" (a fresh site, Mutara). The Production Plan's own child tables (Plan Supply, Consignment,
Arrival, Raiser, Delivery) are planning's: upande_crop_material_planning takes those.
"""

import importlib
import os

import frappe

OLD_APP = "upande_summer_flowers"
OLD_MODULE = "Summer Flowers"
MODULE = "Upande Propagation"
APP = "upande_propagation"

DOCTYPES = (
	"Summer Flower Motherstock Batch",
	"Summer Flower Motherstock Cycle",
	"Summer Flower Motherstock Generation",
	"Summer Flower Motherstock Plan",
	"Summer Flower Motherstock Week",
	"Summer Flower Propagation Actual",
	"Summer Flower Propagation Allocation",
	"Summer Flower Propagation Intake",
	"Summer Flower Propagation Plan",
	"Summer Flower Propagation Source",
	"Summer Flower Propagation Week",
)

# Records of OLD_MODULE that belong to one of DOCTYPES: {record type: the field naming the doctype}.
DEPENDENTS = {
	"Custom Field": "dt",
	"Property Setter": "doc_type",
	"Report": "ref_doctype",
	"Print Format": "doc_type",
	"Client Script": "dt",
	"Server Script": "reference_doctype",
	"Notification": "document_type",
}


def old_app_installed() -> bool:
	return OLD_APP in frappe.get_installed_apps()


def adopt(commit: bool = False, verbose: bool = True) -> dict:
	"""Move DOCTYPES, and their records in OLD_MODULE, into MODULE. Only rows that exist and are still in
	OLD_MODULE; anything another app holds by now is left alone. Returns {record type: [names moved]}."""
	moved = {}
	if not frappe.db.has_table("DocType") or not frappe.db.exists("Module Def", MODULE):
		return moved
	for name in DOCTYPES:
		row = frappe.db.get_value("DocType", name, ["module", "custom"], as_dict=True)
		if not row or row.module != OLD_MODULE:
			continue
		frappe.db.set_value("DocType", name, {"module": MODULE, "custom": 0}, update_modified=False)
		moved.setdefault("DocType", []).append(name)
	for kind, field in DEPENDENTS.items():
		if not frappe.db.has_table(kind) or not frappe.db.has_column(kind, "module"):
			continue
		for name in frappe.get_all(kind, filters={"module": OLD_MODULE, field: ("in", DOCTYPES)}, pluck="name"):
			frappe.db.set_value(kind, name, "module", MODULE, update_modified=False)
			moved.setdefault(kind, []).append(name)
	if moved:
		frappe.clear_cache()
		if verbose:
			print(f"upande_propagation: moved out of module {OLD_MODULE!r}: {moved}")
	if commit:
		frappe.db.commit()
	return moved


# ------------------------------------------------------------------ hooks


def before_app_uninstall(app_name):
	if app_name == OLD_APP:
		adopt(commit=False)


def before_install():
	install_guard()


def before_migrate():
	if old_app_installed():
		install_guard()
	else:
		adopt(commit=False)


# ------------------------------------------------------------------ the sync guard

_MARK = "_upande_propagation_sf_guard"
# Every module that holds its own reference to import_file_by_path (upande_production's coexistence guard wraps the
# same list: the two wrappers chain in either order as long as both replace it everywhere).
IMPORT_NAMESPACES = (
	"frappe.modules.import_file",
	"frappe.model.sync",
	"frappe.core.doctype.data_import.data_import",
	"frappe.utils.dashboard",
	"frappe.desk.doctype.desktop_icon.desktop_icon",
	"frappe.core.doctype.package_import.package_import",
)
_original = {}


def skip_reason(path) -> str | None:
	"""Why this app's file at `path` must not be imported now, or None."""
	if not old_app_installed():
		return None
	try:
		root = os.path.realpath(frappe.get_app_path(APP))
	except Exception:
		return None
	if not os.path.realpath(path or "").startswith(root + os.sep):
		return None
	from frappe.modules.import_file import read_doc_from_file

	try:
		doc = read_doc_from_file(path)
	except Exception:
		return None
	if not isinstance(doc, dict) or doc.get("doctype") != "DocType" or doc.get("name") not in DOCTYPES:
		return None
	if frappe.db.get_value("DocType", doc["name"], "module") == OLD_MODULE:
		return f"{OLD_APP} still owns it"
	return None


def guarded_import_file_by_path(path, *args, **kwargs):
	reason = skip_reason(path)
	if reason:
		print(f"upande_propagation: import of {os.path.basename(path)} left alone ({reason})")
		return False
	return _original["import_file_by_path"](path, *args, **kwargs)


def install_guard() -> bool:
	"""Keep this app's copies of DOCTYPES off the rows upande_summer_flowers still owns, in this process.
	Idempotent; a no-op where that app is not installed."""
	if not old_app_installed():
		return False
	import frappe.modules.import_file as import_file

	if getattr(import_file, _MARK, False):
		return True
	current = import_file.import_file_by_path
	_original["import_file_by_path"] = current
	for name in IMPORT_NAMESPACES:
		try:
			module = importlib.import_module(name)
		except Exception:
			continue
		if getattr(module, "import_file_by_path", None) is current:
			module.import_file_by_path = guarded_import_file_by_path
	setattr(import_file, _MARK, True)
	return True
