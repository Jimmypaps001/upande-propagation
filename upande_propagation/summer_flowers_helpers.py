# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""What the Summer Flower propagation and motherstock doctypes this app took over from upande_summer_flowers
(summer_flowers_adoption.DOCTYPES) need from that app's code.

The controllers are live's (upande_summer_flowers, branch live), with every import of that app replaced:

* the small pure helpers they import at the top (ISO weeks, the season year, the ramp ratio) are copied here, so
  the controllers always import: a controller that fails to import makes migrate's remove_orphan_doctypes delete
  the DocType;
* the planning code they call on the way (sourcing, root_line, tc_supply, plan_overview, delivery_edit,
  propagation_solver, propagation_actuals, planning_api) is found where it has been ported to, through
  planning_code(). It is the Production Plan's supply section, so it belongs to upande_crop_material_planning (or
  production, where some of it already is); what no installed app ships yet raises PlanningCodeMissing. A plan
  then saves with the rows it has (the controllers catch it where they rebuild on save), and a button that needs
  the missing code says so.

Never imports upande_summer_flowers: these controllers only run once that app is on its way out.
"""

import datetime
import importlib
import re

import frappe
from frappe import _

# Where the Summer Flowers planning modules have been ported to, in the order they are looked for.
HOMES = (
	"upande_crop_material_planning.summer_flowers",
	"upande_production.summer_flowers",
	"upande_production.summer_flowers.upstream",
)


class PlanningCodeMissing(frappe.ValidationError):
	pass


def planning_code(module, *needs):
	"""The ported Summer Flowers module `module` that has every attribute in `needs`.

	Raises PlanningCodeMissing (with a message) when no installed app ships one."""
	installed = set(frappe.get_installed_apps())
	for home in HOMES:
		if home.split(".", 1)[0] not in installed:
			continue
		try:
			mod = importlib.import_module(f"{home}.{module}")
		except ImportError:
			continue
		if all(hasattr(mod, n) for n in needs):
			return mod
	frappe.throw(
		_("This needs the Summer Flowers planning code ({0}), which no installed app ships yet.").format(
			", ".join(f"{module}.{n}" for n in needs) or module
		),
		exc=PlanningCodeMissing,
		title=_("Not available yet"),
	)


@frappe.whitelist()
def app_actuals(plan):
	"""Summer Flower Propagation Plan > Actuals tab (live called upande_summer_flowers' propagation_actuals)."""
	frappe.has_permission("Summer Flower Propagation Plan", "read", plan, throw=True)
	try:
		pa = planning_code("propagation_actuals", "app_actuals")
	except PlanningCodeMissing:
		frappe.clear_last_message()
		return {"installed": True, "missing": True, "totals": {}, "weeks": []}
	return pa.app_actuals(plan=plan)


# ------------------------------------------------------------------ copied from live, verbatim

# upande_summer_flowers.summer_flowers.planning
def season_year(value, default=0):
	"""The year a season starts in, however the site writes it down."""
	if value in (None, ""):
		return default
	if isinstance(value, int):
		return value
	m = re.match(r"\s*(\d{4})", str(value))
	return int(m.group(1)) if m else default


def iso_monday(year, week):
	"""Date of the Monday starting ISO `week` of ISO `year`."""
	return datetime.date.fromisocalendar(int(year), int(week), 1)


def iso_year_week(date):
	"""(iso_year, iso_week) for a date, string or datetime."""
	if isinstance(date, str):
		date = frappe.utils.getdate(date)
	if isinstance(date, datetime.datetime):
		date = date.date()
	cal = date.isocalendar()
	return cal[0], cal[1]


# upande_summer_flowers.summer_flowers.lifecycle_sim
def ramp_ratio(week_in_pool, ramp):
	if week_in_pool < 0:
		return 0.0
	return ramp[week_in_pool] if week_in_pool < len(ramp) else ramp[-1]
