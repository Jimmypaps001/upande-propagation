// Copyright (c) 2026, Upande and contributors
// For license information, please see license.txt

frappe.ui.form.on("Propagation Protocol", {
	setup(frm) {
		frm.set_query("route", () => ({
			query: "upande_propagation.methods.routes_for_crop",
			filters: { crop_type: frm.doc.crop_type || "" },
		}));
		frm.set_query("count_activity", "stages", () => ({ filters: { disabled: 0, always_allowed: 0 } }));
		frm.set_query("bom", () => ({ filters: { docstatus: 1, is_active: 1 } }));
	},

	order_for(frm) { frm.trigger("show_order"); },
	bom(frm) { if (!frm.is_new()) frm.trigger("show_order"); },
	eyes_per_stem(frm) { if (!frm.is_new()) frm.trigger("show_order"); },

	show_order(frm) {
		const el = frm.fields_dict.order_html && frm.fields_dict.order_html.$wrapper;
		if (!el) return;
		if (frm.is_new()) { el.html(""); return; }
		const plants = frm.doc.order_for || 1000;
		frappe.call({
			method: "upande_propagation.methods.what_to_order",
			args: { protocol: frm.doc.name, plants },
		}).then((r) => {
			const d = r.message || {};
			const n = (v) => (+v || 0).toLocaleString(undefined, { maximumFractionDigits: 3 });
			const e = frappe.utils.escape_html;
			let rows = `<tr><td>${__("Plants to put in")}</td><td class="text-right"><b>${n(d.put_in)}</b></td><td></td></tr>`;
			if (d.stems) rows += `<tr><td>${__("Stems")}</td><td class="text-right"><b>${n(d.stems)}</b></td><td></td></tr>`;
			(d.inputs || []).forEach((i) => {
				rows += `<tr><td>${e(i.item_name || i.item_code)}</td><td class="text-right">${n(i.qty)}</td><td>${e(i.uom || "")}</td></tr>`;
			});
			if (!d.bom) rows += `<tr><td colspan="3" class="text-muted">${__("Set Inputs (BOM) to see the inputs.")}</td></tr>`;
			el.html(`<table class="table table-bordered table-sm" style="max-width:560px;margin-top:4px">
				<thead><tr><th>${__("For {0} plants ready", [n(plants)])}</th><th class="text-right">${__("Qty")}</th><th>${__("UOM")}</th></tr></thead>
				<tbody>${rows}</tbody></table>`);
		});
	},

	refresh(frm) {
		frm.trigger("show_order");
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
