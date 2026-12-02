# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""A tissue-culture batch kept as motherstock, from the trays to the last cut.

Plantlets arrive and go into trays or troughs. They are lifted into pots --
in lifts, not all at once -- so many to a pot, and from then on the potted
plants are the motherstock. After their weeks in the pot they are cut, a
few cuttings a plant a week, building up over the first weeks of cutting,
for as long as the motherstock lives. The cuttings are stuck as a batch of
their own.

All of it is on the batch and its logs: a lift is a Potting Count log, a cut
is a Cutting log. This module only reads them back against the crop protocol
the batch was raised on, so what was done stands beside what was expected.

Nothing is whitelisted. The app's HTTP surface is mobile/api.py.
"""

import math

import frappe
from frappe import _
from frappe.utils import add_days, cint, flt, getdate, today

from upande_propagation import methods as pm

POTTING = "Potting Count"
CUTTING = "Cutting"
MORTALITY = "Mortality Count"
VERSION = "Crop Protocol Version"


def _version(batch):
	"""The crop protocol version the batch's propagation protocol was made from."""
	proto = batch.get("propagation_protocol")
	if not proto or not frappe.db.table_exists(VERSION):
		return None
	name = frappe.db.get_value(pm.PROTOCOL, proto, "source_version")
	if not name or not frappe.db.exists(VERSION, name):
		return None
	return frappe.get_cached_doc(VERSION, name)


def is_motherstock(batch):
	"""A batch whose plan goes into pots and is then cut."""
	seq = pm.sequence(pm.plan_of(batch))
	return "Pot" in seq and CUTTING in seq


def routes():
	"""Routes with a Cutting stage; is_motherstock() then asks for the Pot too."""
	return set(frappe.get_all("Propagation Route Stage", filters={"stage": CUTTING},
	                          pluck="parent"))


def plants_per_pot(batch, version=None):
	"""What the protocol puts in a pot. One where it does not say."""
	v = version if version is not None else _version(batch)
	return cint(v.get("plants_per_pot")) if v and cint(v.get("plants_per_pot")) > 0 else 1


def pots_for(plants, per_pot):
	per_pot = cint(per_pot) or 1
	return int(math.ceil(cint(plants) / per_pot)) if cint(plants) > 0 else 0


def _ramp(v):
	"""Percent of full cutting in each early week, e.g. 25, 50, 75, 100."""
	raw = (v.get("ramp_profile") if v else None) or ""
	out = []
	for x in str(raw).split(","):
		try:
			out.append(max(0.0, min(100.0, float(x.strip()))))
		except ValueError:
			continue
	return out


def _logs(batch_name, activity):
	return frappe.get_all(
		"Daily Propagation Log",
		filters={"propagation_batch": batch_name, "activity_type": activity},
		fields=["name", "log_date", "qty_done_today", "mortality_today", "plants_per_pot",
		        "pots", "stuck_into", "observations"],
		order_by="log_date asc, creation asc")


def _monday(d):
	d = getdate(d)
	return add_days(d, -d.weekday())


def _iso(d):
	y, w, _ = getdate(d).isocalendar()
	return "%s-W%02d" % (y, w)


def summary(batch, detail=True):
	"""Trays, pots, cutting: what this batch has done as a motherstock, and what it should."""
	b = batch if hasattr(batch, "doctype") else frappe.get_doc("Propagation Batch", batch)
	v = _version(b)
	on = getdate(today())

	stages = {r.stage: r for r in (b.get("stages") or [])}
	tray = stages.get("Tray")
	put_in = cint(tray.qty_entered) if tray else cint(b.total_cuttings_actual)
	put_in = put_in or cint(b.total_cuttings_received) or cint(b.total_cuttings_planned)

	lifts = []
	for i, r in enumerate(_logs(b.name, POTTING)):
		per = cint(r.plants_per_pot) or plants_per_pot(b, v)
		lifts.append({"lift": i + 1, "date": str(r.log_date), "plants": cint(r.qty_done_today),
		              "plants_per_pot": per,
		              "pots": cint(r.pots) or pots_for(r.qty_done_today, per), "log": r.name})
	potted = sum(x["plants"] for x in lifts)
	pots = sum(x["pots"] for x in lifts)
	first_potted = getdate(lifts[0]["date"]) if lifts else None

	died = _logs(b.name, MORTALITY)
	died_in_trays = sum(cint(r.mortality_today) for r in died
	                    if not first_potted or getdate(r.log_date) < first_potted)
	died_in_pots = sum(cint(r.mortality_today) for r in died
	                   if first_potted and getdate(r.log_date) >= first_potted)
	in_trays = max(0, put_in - potted - died_in_trays)
	mother_plants = max(0, potted - died_in_pots)

	weeks_on_pot = cint(v.get("weeks_on_pot")) if v else 0
	if not weeks_on_pot:
		weeks_on_pot = cint(pm.expected_days(pm.plan_of(b)).get("Pot", 0)) // 7
	life = cint(v.get("motherstock_life_weeks")) if v else 0
	rate = flt(v.get("cuttings_per_plant_per_week")) if v else 0.0
	ramp = _ramp(v)

	first_cut_due = add_days(first_potted, 7 * weeks_on_pot) if first_potted else None
	ends_on = add_days(first_cut_due, 7 * life) if first_cut_due and life else None

	cuts = _logs(b.name, CUTTING)
	cut_total = sum(cint(r.qty_done_today) for r in cuts)
	stuck_total = sum(cint(r.qty_done_today) for r in cuts if r.stuck_into)
	by_week = {}
	for r in cuts:
		k = str(_monday(r.log_date))
		by_week[k] = by_week.get(k, 0) + cint(r.qty_done_today)

	weeks = []
	if first_cut_due:
		start = _monday(first_cut_due)
		stop = _monday(min(on, ends_on) if ends_on else on)
		n = 0
		while start <= stop and n < 120:
			pct = ramp[n] if n < len(ramp) else 100.0
			expected = int(round(mother_plants * rate * pct / 100.0))
			got = by_week.get(str(start), 0)
			weeks.append({"week": _iso(start), "monday": str(start), "pct": pct,
			              "expected": expected, "cut": got, "gap": got - expected})
			start = add_days(start, 7)
			n += 1
	# Cuts logged before the first cut was due still happened.
	early = sum(q for k, q in by_week.items()
	            if first_cut_due and getdate(k) < _monday(first_cut_due))

	this_week = next((w for w in weeks if w["monday"] == str(_monday(on))), None)
	if not lifts:
		state = _("In trays")
	elif ends_on and on >= ends_on:
		state = _("Spent")
	elif first_cut_due and on >= first_cut_due:
		state = _("Cutting")
	else:
		state = _("In pots")

	out = {
		"batch": b.name, "variety": b.variety, "variety_name": b.get("variety_name"),
		"unit": b.propagation_unit, "stage": b.current_stage, "state": state,
		"version": v.name if v else None,
		"put_in": put_in, "in_trays": in_trays, "died_in_trays": died_in_trays,
		"lifts": lifts, "potted": potted, "pots": pots,
		"plants_per_pot": plants_per_pot(b, v), "died_in_pots": died_in_pots,
		# Bench the pots take, at the protocol's pots to the square metre.
		"pots_per_sqm": flt(v.get("pots_per_sqm")) if v else 0.0,
		"bench_sqm": round(pots / flt(v.get("pots_per_sqm")), 1)
		if v and flt(v.get("pots_per_sqm")) else 0.0,
		"troughs": frappe.get_all("Trough Setting", filters={"propagation_batch": b.name,
		                                                     "docstatus": ["<", 2]},
		                          fields=["name", "trough", "plants", "plants_lifted",
		                                  "plants_remaining", "status", "set_date"])
		if frappe.db.table_exists("Trough Setting") else [],
		"mother_plants": mother_plants,
		"first_potted": str(first_potted) if first_potted else None,
		"weeks_on_pot": weeks_on_pot,
		"first_cut_due": str(first_cut_due) if first_cut_due else None,
		"life_weeks": life, "ends_on": str(ends_on) if ends_on else None,
		"cuttings_per_plant_per_week": rate, "ramp": ramp,
		"full_week": int(round(mother_plants * rate)),
		"this_week": this_week,
		"expected_to_date": sum(w["expected"] for w in weeks),
		"cut_to_date": cut_total, "cut_early": early,
		"stuck": stuck_total, "to_stick": cut_total - stuck_total,
	}
	if detail:
		out["weeks"] = weeks
		out["cuts"] = [{"log": r.name, "date": str(r.log_date), "cut": cint(r.qty_done_today),
		                "stuck_into": r.stuck_into} for r in cuts]
	return out


def batches(unit=None, include_spent=0):
	"""Every motherstock batch still standing, with where each one is."""
	plans = routes()
	if not plans:
		return []
	filters = {"docstatus": 1, "current_stage": ["!=", pm.COMPLETED]}
	if unit:
		filters["propagation_unit"] = unit
	rows = frappe.get_all("Propagation Batch", filters=filters,
	                      fields=["name", "propagation_protocol", "propagation_method"],
	                      order_by="start_date asc", limit=300)
	out = []
	for r in rows:
		if r.propagation_method not in plans or not is_motherstock(r):
			continue
		s = summary(r.name, detail=False)
		if s["state"] == _("Spent") and not cint(include_spent):
			continue
		out.append(s)
	return out


def check_potting(log):
	"""A lift into pots: plants per pot, the pots, and no more than the trays held.

	Called from the log's validate. Defaults the plants per pot from the
	protocol, so the unit types only how many it lifted.
	"""
	if log.activity_type != POTTING:
		log.plants_per_pot = 0
		log.pots = 0
		return
	b = frappe.get_doc("Propagation Batch", log.propagation_batch)
	if not cint(log.plants_per_pot):
		log.plants_per_pot = plants_per_pot(b)
	log.pots = pots_for(log.qty_done_today, log.plants_per_pot)
	if not log.is_new() or "Tray" not in pm.sequence(pm.plan_of(b)):
		return
	s = summary(b, detail=False)
	if cint(log.qty_done_today) > s["in_trays"]:
		frappe.throw(_("{0} plants are left in the trays of {1} ({2} put in, {3} lifted, "
		               "{4} died). {5} cannot be lifted.").format(
			f"{s['in_trays']:,}", b.name, f"{s['put_in']:,}", f"{s['potted']:,}",
			f"{s['died_in_trays']:,}", f"{cint(log.qty_done_today):,}"),
			title=_("More than the trays hold"))
