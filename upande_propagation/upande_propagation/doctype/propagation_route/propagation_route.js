// Copyright (c) 2026, Upande and contributors
// For license information, please see license.txt

frappe.ui.form.on("Propagation Route", {
	setup(frm) {
		frm.set_query("stage", "stages", () => ({ filters: { name: ["!=", "Completed"] } }));
		frm.set_query("count_activity", "stages", () => ({ filters: { disabled: 0, always_allowed: 0 } }));
	},
});

frappe.ui.form.on("Propagation Route Stage", {
	stage(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.stage) return;
		frappe.db.get_value("Propagation Stage", row.stage, ["default_weeks", "default_loss_pct", "can_dispatch"]).then((r) => {
			const s = r.message || {};
			if (!row.weeks) frappe.model.set_value(cdt, cdn, "weeks", s.default_weeks || 0);
			if (!row.loss_pct) frappe.model.set_value(cdt, cdn, "loss_pct", s.default_loss_pct || 0);
			if (!row.can_dispatch) frappe.model.set_value(cdt, cdn, "can_dispatch", s.can_dispatch || 0);
		});
	},
});
