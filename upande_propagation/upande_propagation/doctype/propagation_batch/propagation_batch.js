// Copyright (c) 2026, Upande and contributors
// For license information, please see license.txt

const BATCH_METHODS = "upande_propagation.upande_propagation.doctype.propagation_batch.propagation_batch";

function iso_week_year(date_str) {
	// ISO-8601: the Thursday of the current week decides week and year.
	const date = frappe.datetime.str_to_obj(date_str);
	const target = new Date(Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()));
	const day_number = (target.getUTCDay() + 6) % 7;
	target.setUTCDate(target.getUTCDate() - day_number + 3);
	const iso_year = target.getUTCFullYear();
	const first_thursday = new Date(Date.UTC(iso_year, 0, 4));
	const first_day_number = (first_thursday.getUTCDay() + 6) % 7;
	first_thursday.setUTCDate(first_thursday.getUTCDate() - first_day_number + 3);
	const iso_week = 1 + Math.round((target - first_thursday) / (7 * 24 * 3600 * 1000));
	return { iso_week, iso_year };
}

frappe.ui.form.on("Propagation Batch", {
	setup(frm) {
		frm.set_query("mother_block", () => {
			const filters = { status: "Active" };
			if (frm.doc.variety) {
				filters.variety = frm.doc.variety;
			}
			return { filters };
		});

		frm.set_query("propagation_method", () => ({ filters: { disabled: 0 } }));
		frm.set_query("propagation_plan", () => ({
			filters: { variety: frm.doc.variety || "", docstatus: ["<", 2] },
		}));
		frm.set_query("propagation_protocol", () => ({
			filters: { variety: frm.doc.variety || "", status: "Active" },
		}));
		frm.set_query("current_stage", () => ({ filters: { stage_type: ["!=", "Finished"] } }));

		frm.set_query("seedling_request", () => ({
			filters: { docstatus: 1, status: ["not in", ["Fulfilled", "Cancelled"]] },
		}));
	},

	// Tissue culture kept as motherstock: the lifts into pots, and this
	// week's cutting against what the protocol expects.
	show_motherstock(frm) {
		frappe.call({
			method: "upande_propagation.mobile.api.motherstock",
			args: { batch: frm.doc.name },
		}).then((r) => {
			const m = r.message;
			if (!m) return;
			const n = (x) => format_number(x || 0, null, 0);
			const lifts = m.lifts
				.map((l) => __("Lift {0} on {1}: {2} plants, {3} a pot, {4} pots",
					[l.lift, frappe.datetime.str_to_user(l.date), n(l.plants), l.plants_per_pot, n(l.pots)]))
				.join("<br>");
			const w = m.this_week;
			const html = `<div class="small">
				<b>${__("Motherstock")}: ${m.state}</b> ·
				${__("{0} put in trays, {1} still in trays, {2} mother plants in {3} pots",
					[n(m.put_in), n(m.in_trays), n(m.mother_plants), n(m.pots)])}<br>
				${lifts || __("Not lifted into pots yet.")}<br>
				${m.first_cut_due ? __("First cut due {0}, cut until {1}. Full cutting {2} a week.",
					[frappe.datetime.str_to_user(m.first_cut_due), m.ends_on ? frappe.datetime.str_to_user(m.ends_on) : "-", n(m.full_week)]) : ""}
				${w ? "<br>" + __("This week {0} cut of {1} expected.", [n(w.cut), n(w.expected)]) : ""}
				${m.cut_to_date ? "<br>" + __("So far {0} cut of {1} expected, {2} stuck.", [n(m.cut_to_date), n(m.expected_to_date), n(m.stuck)]) : ""}
			</div>`;
			frm.dashboard.add_section(html, __("Motherstock"));
		});
	},

	refresh(frm) {
		frm.trigger("propagation_method");
		frm.trigger("follow_settings");
		frm.trigger("show_indicators");

		if (frm.doc.docstatus !== 1) {
			return;
		}
		frm.trigger("show_motherstock");

		if (frm.doc.current_stage !== "Completed") {
			frm.add_custom_button(__("Advance Stage"), () => frm.trigger("advance_stage"), __("Stage"));
			frm.add_custom_button(__("Complete Batch"), () => frm.trigger("complete_batch"), __("Stage"));

			frm.add_custom_button(
				__("Daily Log"),
				() => frappe.new_doc("Daily Propagation Log", { propagation_batch: frm.doc.name }),
				__("Create")
			);
		}

		if (frm.doc.available_to_dispatch > 0) {
			frm.add_custom_button(
				__("Seedling Dispatch"),
				() =>
					frappe.new_doc("Seedling Dispatch", {
						propagation_batch: frm.doc.name,
						seedling_request: frm.doc.seedling_request,
						qty_dispatched: frm.doc.available_to_dispatch,
						target_greenhouse: frm.doc.propagation_unit,
						company: frm.doc.company,
					}),
				__("Create")
			);
		}

		frm.add_custom_button(__("Request Materials"), () => frm.trigger("request_materials"), __("Materials"));
		frm.add_custom_button(__("Purchase Request"), () => frm.trigger("request_purchase"), __("Materials"));

		frm.add_custom_button(__("Recalculate Totals"), () => {
			frappe.call({
				method: `${BATCH_METHODS}.recalculate`,
				args: { batch: frm.doc.name },
				freeze: true,
				callback: () => frm.reload_doc(),
			});
		});
	},

	show_indicators(frm) {
		if (frm.doc.docstatus !== 1 || !frm.doc.current_stage) {
			return;
		}
		frm.dashboard.add_indicator(
			__("Stage: {0}", [__(frm.doc.current_stage)]),
			frm.doc.current_stage === "Completed" ? "green" : "blue"
		);
		if (frm.doc.available_to_dispatch > 0) {
			frm.dashboard.add_indicator(
				__("{0} ready to dispatch", [frm.doc.available_to_dispatch]),
				"orange"
			);
		}
	},

	start_date(frm) {
		if (!frm.doc.start_date) {
			return;
		}
		const { iso_week, iso_year } = iso_week_year(frm.doc.start_date);
		frm.set_value("iso_week", iso_week);
		frm.set_value("iso_year", iso_year);
	},

	variety(frm) {
		if (frm.doc.docstatus !== 0 || !frm.doc.variety) return;
		frappe.call({
			method: "upande_propagation.methods.default_for_batch",
			args: { variety: frm.doc.variety, plant_consignment: frm.doc.plant_consignment },
		}).then((r) => {
			const m = r.message || {};
			frm.set_value("propagation_protocol", m.protocol || "");
			if (m.route) frm.set_value("propagation_method", m.route);
			if (m.first_stage) frm.set_value("current_stage", m.first_stage);
		});
	},

	request_materials(frm, type) {
		const go = () => frappe.call({
			method: "upande_propagation.batch_materials.make_material_request",
			args: { batch: frm.doc.name, request_type: type || null },
		}).then((r) => {
			const doc = frappe.model.sync(r.message)[0];
			frappe.set_route("Form", doc.doctype, doc.name);
		});
		if (frm.is_dirty()) frm.save("Update").then(go);
		else go();
	},

	request_purchase(frm) {
		frm.events.request_materials(frm, "Purchase");
	},

	follow_settings(frm) {
		// Propagation Settings decides which parts of the batch are used here.
		frappe.call({ method: "upande_propagation.mobile.api.settings" }).then((r) => {
			const st = r.message || {};
			frm.toggle_display(["plants_wanted", "stems_needed"],
				!!st.use_plants_wanted && (frm.doc.docstatus === 0 || !!frm.doc.plants_wanted));
			if (frm.is_new()) {
				if (!frm.doc.company && st.default_company) frm.set_value("company", st.default_company);
				if (!frm.doc.propagation_unit && st.default_propagation_unit) frm.set_value("propagation_unit", st.default_propagation_unit);
			}
		});
	},

	raised_for(frm) {
		if (frm.doc.raised_for !== "Propagation Plan") frm.set_value("propagation_plan", "");
	},

	plants_wanted(frm) {
		const plan = frm.doc.propagation_protocol || frm.doc.propagation_method;
		if (!plan || !frm.doc.plants_wanted) return;
		frappe.call({
			method: "upande_propagation.methods.material_needed",
			args: { plan, plants: frm.doc.plants_wanted },
		}).then((r) => {
			const m = r.message || {};
			frm.set_value("stems_needed", m.stems || 0);
			if (frm.doc.docstatus === 0 && m.put_in) frm.set_value("total_cuttings_planned", m.put_in);
		});
	},

	propagation_protocol(frm) {
		if (frm.doc.docstatus !== 0 || !frm.doc.propagation_protocol) return;
		frappe.db.get_value("Propagation Protocol", frm.doc.propagation_protocol,
			["route", "rootstock_variety", "rooting_hormone", "hormone_concentration", "rooting_medium"]).then((r) => {
			const p = r.message || {};
			if (p.route) frm.set_value("propagation_method", p.route);
			["rootstock_variety", "rooting_hormone", "hormone_concentration", "rooting_medium"].forEach((f) => {
				if (p[f] && !frm.doc[f]) frm.set_value(f, p[f]);
			});
		});
	},

	propagation_method(frm) {
		if (!frm.doc.propagation_method) {
			frm.toggle_reqd("rootstock_variety", false);
			return;
		}
		frappe.db.get_value("Propagation Route", frm.doc.propagation_method, "needs_rootstock").then((r) => {
			frm.toggle_reqd("rootstock_variety", !!(r.message && r.message.needs_rootstock));
		});
	},

	async advance_stage(frm) {
		const r = await frappe.call({
			method: "upande_propagation.methods.stages_after",
			args: { batch: frm.doc.name },
		});
		const options = r.message || [];
		if (!options.length) {
			frappe.msgprint(__("Batch is at the last stage. Use Complete Batch to close it."));
			return;
		}

		frappe.prompt(
			[
				{
					fieldname: "stage",
					label: __("Move To"),
					fieldtype: "Select",
					options: options.join("\n"),
					default: options[0],
					reqd: 1,
				},
				{
					fieldname: "qty",
					label: __("Qty Moving"),
					fieldtype: "Int",
					default: frm.doc.total_survived || frm.doc.total_cuttings_actual,
					description: __("Seedlings entering the new stage"),
				},
				{ fieldname: "notes", label: __("Notes"), fieldtype: "Small Text" },
			],
			(values) => {
				frappe.call({
					method: `${BATCH_METHODS}.advance_stage`,
					args: { batch: frm.doc.name, ...values },
					freeze: true,
					callback: () => frm.reload_doc(),
				});
			},
			__("Advance Stage"),
			__("Move")
		);
	},

	complete_batch(frm) {
		frappe.confirm(__("Close this batch? No further logs or dispatches will be accepted."), () => {
			frappe.call({
				method: `${BATCH_METHODS}.complete_batch`,
				args: { batch: frm.doc.name },
				freeze: true,
				callback: () => frm.reload_doc(),
			});
		});
	},
});
