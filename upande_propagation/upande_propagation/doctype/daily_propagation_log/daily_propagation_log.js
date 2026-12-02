// Copyright (c) 2026, Upande and contributors
// For license information, please see license.txt

frappe.ui.form.on("Daily Propagation Log", {
	setup(frm) {
		frm.set_query("propagation_batch", () => ({
			filters: { docstatus: 1, current_stage: ["!=", "Completed"] },
		}));
	},

	activity_type(frm) {
		frm.trigger("show_one_figure");
	},

	// Each activity records one thing: a loss records deaths, scouting what was
	// seen, everything else how many.
	show_one_figure(frm) {
		const act = frm.doc.activity_type;
		if (!act) {
			frm.toggle_display(["qty_done_today", "mortality_today"], false);
			return;
		}
		frappe.db.get_value("Propagation Activity", act, ["records_losses", "is_scouting"]).then((r) => {
			const k = r.message || {};
			const loss = !!k.records_losses;
			const scout = !!k.is_scouting;
			frm.toggle_display("mortality_today", loss);
			frm.toggle_display("qty_done_today", !loss && !scout);
			frm.toggle_display(["plants_per_pot", "pots"], act === "Potting Count");
			if (frm.is_new()) {
				if (!loss) frm.set_value("mortality_today", 0);
				if (loss || scout) frm.set_value("qty_done_today", 0);
			}
		});
	},

	refresh(frm) {
		frm.trigger("show_one_figure");
		if (!frm.doc.propagation_batch) {
			return;
		}
		frm.add_custom_button(__("Open Batch"), () => {
			frappe.set_route("Form", "Propagation Batch", frm.doc.propagation_batch);
		});
		if (frm.doc.activity_type === "Cutting" && !frm.is_new()) {
			if (frm.doc.stuck_into) {
				frm.add_custom_button(__("Open Cuttings Batch"), () =>
					frappe.set_route("Form", "Propagation Batch", frm.doc.stuck_into));
			} else if (frm.doc.qty_done_today > 0) {
				frm.add_custom_button(__("Stick These Cuttings"), () => frm.trigger("stick_cuttings"));
			}
		}
	},

	stick_cuttings(frm) {
		frappe.prompt(
			[
				{ fieldname: "qty", label: __("Cuttings stuck"), fieldtype: "Int", reqd: 1,
				  default: frm.doc.qty_done_today },
				{ fieldname: "start_date", label: __("Stuck on"), fieldtype: "Date", reqd: 1,
				  default: frm.doc.log_date },
				{ fieldname: "propagation_unit", label: __("Propagation unit"), fieldtype: "Link",
				  options: "Warehouse", default: frm.doc.greenhouse },
			],
			(v) => {
				frappe.call({
					method: "upande_propagation.upande_propagation.doctype.daily_propagation_log.daily_propagation_log.stick_cuttings",
					args: { log: frm.doc.name, ...v },
					freeze: true,
				}).then((r) => {
					const m = r.message || {};
					frappe.show_alert({ message: __("{0} cuttings stuck in {1}", [m.stuck, m.batch]), indicator: "green" });
					frm.reload_doc();
				});
			},
			__("Stick These Cuttings"),
			__("Stick")
		);
	},

	propagation_batch(frm) {
		if (!frm.doc.propagation_batch) {
			return;
		}
		frappe.db.get_value(
			"Propagation Batch",
			frm.doc.propagation_batch,
			["current_stage", "total_survived"],
			(value) => {
				if (value) {
					frm.dashboard.clear_headline();
					frm.dashboard.set_headline(
						__("Batch is at {0} with {1} surviving", [
							__(value.current_stage),
							value.total_survived,
						])
					);
				}
			}
		);
	},
});
