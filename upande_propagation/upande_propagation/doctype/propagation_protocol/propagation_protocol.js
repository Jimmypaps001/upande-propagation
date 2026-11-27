// Copyright (c) 2026, Upande and contributors
// For license information, please see license.txt

frappe.ui.form.on("Propagation Protocol", {
	setup(frm) {
		frm.set_query("route", () => ({
			query: "upande_propagation.methods.routes_for_crop",
			filters: { crop_type: frm.doc.crop_type || "" },
		}));
		frm.set_query("count_activity", "stages", () => ({ filters: { disabled: 0, always_allowed: 0 } }));
	},

	refresh(frm) {
		frm.fields_dict.stages.grid.cannot_add_rows = true;
		frm.fields_dict.stages.grid.wrapper.find(".grid-remove-rows").hide();
	},

	crop_type(frm) {
		if (!frm.doc.crop_type) return;
		frappe.call({ method: "upande_propagation.methods.route_for", args: { crop_type: frm.doc.crop_type } })
			.then((r) => { if (r.message) frm.set_value("route", r.message); });
	},

	route(frm) {
		if (!frm.doc.route) return;
		frappe.call({ method: "upande_propagation.methods.route_details", args: { route: frm.doc.route } }).then((r) => {
			const d = r.message || {};
			const had = {};
			(frm.doc.stages || []).forEach((s) => (had[s.stage] = s));
			frm.clear_table("stages");
			(d.stages || []).forEach((s) => {
				const old = had[s.stage] || {};
				const row = frm.add_child("stages");
				row.stage = s.stage;
				row.weeks = old.weeks != null ? old.weeks : s.weeks;
				row.loss_pct = old.loss_pct != null ? old.loss_pct : s.loss_pct;
				row.count_activity = s.counted_by;
				row.can_dispatch = s.can_dispatch;
				row.plants_per_sqm = old.plants_per_sqm || 0;
			});
			frm.refresh_field("stages");
		});
	},
});
