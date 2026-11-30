# Copyright (c) 2026, Upande and contributors
# For license information, please see license.txt

"""How batches actually go, set against their protocol, stage by stage.

For a batch, each stage it has been through or is in:

	days      from the stage row's start to its end (today, while it is in it),
	          against the weeks the protocol gives the stage
	losses    the mortality logged while the batch was in the stage, as a share
	          of what entered it, against the loss the protocol expects there
	refilled  plants put back in the stage

Across the unit the same is averaged per stage, and per variety the survival
achieved is set against what the protocol expected.
"""

import frappe
from frappe.utils import add_days, cint, date_diff, flt, getdate, today

from upande_propagation import methods as pm

DONE = pm.COMPLETED


def _expected(plan):
	"""{stage: (days, loss %)} from the protocol or route the batch follows."""
	days = pm.expected_days(plan)
	out = {}
	for r in pm._rows(plan):
		out[r.stage] = (cint(days.get(r.stage)), flt(r.loss_pct))
	for stage, d in days.items():
		out.setdefault(stage, (cint(d), 0.0))
	return out


def batch_performance(batch):
	"""One batch: every stage so far, actual against expected."""
	doc = frappe.get_doc("Propagation Batch", batch)
	plan = pm.plan_of(doc)
	expected = _expected(plan)
	adds = {a.name for a in pm.activities() if cint(a.get("adds_plants"))}
	logs = frappe.get_all("Daily Propagation Log", filters={"propagation_batch": batch},
	                      fields=["log_date", "activity_type", "qty_done_today", "mortality_today"])
	on = getdate(today())
	rows = []
	for r in doc.stages or []:
		start = getdate(r.start_date) if r.start_date else None
		end = getdate(r.end_date) if r.end_date else None
		if not start:
			continue
		until = end or on
		# A log on the day a batch moved belongs to the stage it moved into.
		inside = [lg for lg in logs if start <= getdate(lg.log_date) and
		          (getdate(lg.log_date) < until or (not end and getdate(lg.log_date) <= until))]
		died = sum(cint(lg.mortality_today) for lg in inside)
		refilled = sum(cint(lg.qty_done_today) for lg in inside if lg.activity_type in adds)
		entered = cint(r.qty_entered)
		exp_days, exp_loss = expected.get(r.stage, (0, 0.0))
		days = max(0, date_diff(until, start))
		loss = round(died * 100.0 / entered, 1) if entered else 0.0
		rows.append({
			"stage": r.stage, "current": not end and doc.current_stage == r.stage,
			"start": str(start), "end": str(end) if end else None,
			"days": days, "expected_days": exp_days,
			"days_over": days - exp_days if exp_days and days > exp_days else 0,
			"entered": entered, "exited": cint(r.qty_exited), "died": died, "refilled": refilled,
			"loss_pct": loss, "expected_loss_pct": exp_loss,
			"loss_over": round(loss - exp_loss, 1) if loss > exp_loss else 0,
		})
	put_in = cint(doc.total_cuttings_actual) or cint(doc.total_cuttings_planned)
	# What the protocol expected to be standing by now: its losses for the
	# stages the batch has been through.
	keep = 1.0
	for row in rows:
		keep *= (100.0 - row["expected_loss_pct"]) / 100.0
	return {
		"batch": doc.name, "variety": doc.variety, "plan": plan,
		"stages": rows,
		"put_in": put_in, "standing": cint(doc.total_survived),
		"survival_pct": round(cint(doc.total_survived) * 100.0 / put_in, 1) if put_in else None,
		"expected_survival_pct": round(keep * 100.0, 1) if rows else None,
		"days_so_far": date_diff(on, getdate(doc.start_date)) if doc.start_date else 0,
	}


def _crops():
	"""{(doctype, name): crop type} for protocols, routes, and varieties by their protocol."""
	out = {}
	for dt in ("Propagation Protocol", "Propagation Route"):
		for r in frappe.get_all(dt, fields=["name", "crop_type"]):
			out[(dt, r.name)] = r.crop_type
	for r in frappe.get_all("Propagation Protocol", filters={"crop_type": ["is", "set"]},
	                        fields=["variety", "crop_type"], order_by="modified asc"):
		out[("Item", r.variety)] = r.crop_type
	return out


def _batches(unit=None, from_date=None, to_date=None, months=6, raised_for=None, state=None):
	filters = {"docstatus": 1}
	since = getdate(from_date) if from_date else getdate(add_days(today(), -30 * cint(months or 6)))
	filters["start_date"] = ["between", [since, getdate(to_date or today())]]
	if unit:
		filters["propagation_unit"] = unit
	if raised_for:
		filters["raised_for"] = raised_for
	if state == "Running":
		filters["current_stage"] = ["!=", DONE]
	elif state == "Finished":
		filters["current_stage"] = DONE
	rows = frappe.get_all("Propagation Batch", filters=filters,
	                      fields=["name", "variety", "propagation_protocol", "propagation_method"],
	                      order_by="start_date desc", limit=500)
	crops = _crops()
	for r in rows:
		r.crop = (crops.get(("Propagation Protocol", r.propagation_protocol))
		          or crops.get(("Propagation Route", r.propagation_method))
		          or crops.get(("Item", r.variety)) or "")
		r.route = r.propagation_method or ""
	return since, rows


def unit_performance(unit=None, months=6, limit=300, from_date=None, to_date=None, crop=None,
                     variety=None, route=None, stage=None, raised_for=None, state=None):
	"""Across the unit's batches: per stage, per crop, per variety, and who is running late.

	Filters: the start-date window (from/to, else the last `months`), crop type,
	variety, route, what the batch was raised for, running or finished, and a
	stage (only that stage's figures and late batches)."""
	since, rows = _batches(unit, from_date, to_date, months, raised_for, state)
	options = {
		"crops": sorted({r.crop for r in rows if r.crop}),
		"varieties": sorted({r.variety for r in rows if r.variety}),
		"routes": sorted({r.route for r in rows if r.route}),
	}
	rows = [r for r in rows if (not crop or r.crop == crop) and (not variety or r.variety == variety)
	        and (not route or r.route == route)][: cint(limit) or 300]
	names = [r.name for r in rows]
	crop_of = {r.name: r.crop for r in rows}
	stages, varieties, crops, late = {}, {}, {}, []
	order = pm.display_order()
	seen_stages = set()
	for name in names:
		try:
			p = batch_performance(name)
		except Exception:
			frappe.log_error(frappe.get_traceback(), "batch performance %s" % name)
			continue
		for r in p["stages"]:
			seen_stages.add(r["stage"])
			if stage and r["stage"] != stage:
				continue
			s = stages.setdefault(r["stage"], {"stage": r["stage"], "batches": 0, "days": 0,
			                                   "expected_days": 0, "entered": 0, "died": 0,
			                                   "expected_loss": 0.0, "closed": 0})
			s["batches"] += 1
			s["entered"] += r["entered"]
			s["died"] += r["died"]
			s["expected_loss"] += r["entered"] * r["expected_loss_pct"] / 100.0
			if r["end"]:
				s["closed"] += 1
				s["days"] += r["days"]
				s["expected_days"] += r["expected_days"]
			if r["current"] and r["days_over"] > 0:
				late.append({"batch": name, "variety": p["variety"], "stage": r["stage"],
				             "days": r["days"], "expected_days": r["expected_days"],
				             "days_over": r["days_over"]})
		for key, bucket in ((p["variety"], varieties), (crop_of.get(name) or "—", crops)):
			v = bucket.setdefault(key, {"name": key, "batches": 0, "put_in": 0,
			                            "standing": 0, "expected_standing": 0.0})
			v["batches"] += 1
			v["put_in"] += p["put_in"]
			v["standing"] += p["standing"]
			v["expected_standing"] += p["put_in"] * (p["expected_survival_pct"] or 100.0) / 100.0
	options["stages"] = [s for s in order if s in seen_stages] + sorted(seen_stages - set(order))
	stage_rows = []
	for s in sorted(stages.values(), key=lambda x: order.index(x["stage"]) if x["stage"] in order else 999):
		stage_rows.append({
			"stage": s["stage"], "batches": s["batches"],
			"avg_days": round(s["days"] / s["closed"], 1) if s["closed"] else None,
			"expected_days": round(s["expected_days"] / s["closed"], 1) if s["closed"] else None,
			"loss_pct": round(s["died"] * 100.0 / s["entered"], 1) if s["entered"] else 0.0,
			"expected_loss_pct": round(s["expected_loss"] * 100.0 / s["entered"], 1) if s["entered"] else 0.0,
			"died": s["died"],
		})

	def survival(bucket, key):
		return sorted(({
			key: v["name"], "batches": v["batches"], "put_in": v["put_in"], "standing": v["standing"],
			"survival_pct": round(v["standing"] * 100.0 / v["put_in"], 1) if v["put_in"] else None,
			"expected_survival_pct": round(v["expected_standing"] * 100.0 / v["put_in"], 1) if v["put_in"] else None,
			"expected_standing": round(v["expected_standing"]),
		} for v in bucket.values()), key=lambda x: -(x["put_in"] or 0))

	variety_rows = survival(varieties, "variety")
	crop_rows = survival(crops, "crop")
	put_in = sum(v["put_in"] for v in variety_rows)
	standing = sum(v["standing"] for v in variety_rows)
	return {
		"batches": len(names), "since": str(since), "to": str(getdate(to_date or today())),
		"put_in": put_in, "standing": standing,
		"expected_standing": sum(v["expected_standing"] for v in variety_rows),
		"expected_survival_pct": round(sum(v["expected_standing"] for v in variety_rows) * 100.0 / put_in, 1) if put_in else None,
		"expected_died": round(sum(s["expected_loss"] for s in stages.values())),
		"died": sum(s["died"] for s in stage_rows),
		"survival_pct": round(standing * 100.0 / put_in, 1) if put_in else None,
		"stages": stage_rows, "varieties": variety_rows, "crops": crop_rows, "options": options,
		"late": sorted(late, key=lambda x: -x["days_over"]),
	}
