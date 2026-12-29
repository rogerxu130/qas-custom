(() => {
	const assets = "/assets/qas_custom/js/campaigns.js";

	frappe.ui.form.on("QAS Campaign", {
		refresh(frm) {
			if (frm.is_new()) return;

			showStatusCounts(frm);
			frm.add_custom_button(__("View targets"), () => {
				frappe.route_options = { campaign: frm.doc.name };
				frappe.set_route("List", "QAS Campaign Target");
			});
			frm.add_custom_button(__("Send emails"), () => frappe.set_route("qas-campaign-send", frm.doc.name));
			frm.add_custom_button(__("Export batch"), () => frappe.require(assets, () => exportBatch(frm)));

			if (frm.doc.status !== "Closed") {
				frm.add_custom_button(__("Add students"), () => frappe.require(assets, () => importStudents(frm)));
				frm.add_custom_button(__("Add one student"), () => frappe.require(assets, () => addOne(frm)));
			}
		},
	});

	async function showStatusCounts(frm) {
		const campaign = frm.doc.name;
		const request = (frm.campaign_counts_request = (frm.campaign_counts_request || 0) + 1);
		const response = await frappe.call({ method: "qas_custom.api.campaigns.overview", args: { campaign } });
		// Ignore a slow answer for a campaign or refresh that is no longer on screen.
		if (frm.doc.name !== campaign || frm.campaign_counts_request !== request) return;
		const row = response.message[0];
		if (!row) return;

		const targetsUrl = (filters) => `/app/qas-campaign-target?${new URLSearchParams({ campaign, ...filters })}`;
		const body = $("<div>", { class: "d-flex flex-wrap" });
		const addCount = (label, count, filters) => {
			const link = $("<a>", { href: targetsUrl(filters), class: "mr-5 mb-2" }).appendTo(body);
			$("<div>", { class: "h4 mb-0" }).text(count).appendTo(link);
			$("<div>", { class: "small text-muted" }).text(label).appendTo(link);
		};
		addCount(__("All targets"), row.total, {});
		for (const { status, count } of row.counts) addCount(__(status), count, { status });
		frm.dashboard.add_section(body, __("Targets by status"));
		frm.dashboard.show();
	}

	function multiSelect(fieldname, label, values, reqd = 0) {
		return {
			fieldname, label, fieldtype: "MultiSelectList", reqd, placeholder: __("Select"),
			get_data: () => values.map((value) => ({
				value, label: frappe.utils.escape_html(value), description: "",
			})),
		};
	}

	function referenceTerm(term) {
		return term
			? __("Currently enrolled uses the end-of-term roster for {0}. This does not confirm re-enrolment for a later term.", [term])
			: __("No started term has an end-of-term roster.");
	}

	async function importStudents(frm) {
		const campaign = frm.doc.name;
		const options = await qas_campaigns.call("roster_options", { campaign });
		const dialog = new frappe.ui.Dialog({
			title: __("Add students"),
			fields: [
				multiSelect("terms", __("Terms"), options.terms, 1),
				multiSelect("campuses", __("Campuses"), options.campuses),
				multiSelect("courses", __("Courses"), options.courses),
				{ fieldname: "only_current", label: __("Only currently enrolled"), fieldtype: "Check" },
				{ fieldname: "reference", fieldtype: "HTML" },
			],
			primary_action_label: __("Preview"),
			primary_action(values) {
				qas_campaigns.submit(dialog, async () => {
					const filters = { ...values, campaign };
					const preview = await qas_campaigns.call("preview_import", filters);
					showImportPreview(dialog, filters, preview);
				});
			},
		});
		dialog.fields_dict.reference.$wrapper.text(referenceTerm(options.reference_term));
		dialog.show();
	}

	function showImportPreview(filtersDialog, filters, preview) {
		const lines = [
			__("Matched: {0} students · {1} eligible family email addresses", [
				preview.matched_students, preview.matched_emails,
			]),
			__("Currently enrolled: {0}", [preview.current_students]),
			referenceTerm(preview.reference_term),
			...Object.entries(preview.per_term).map(([term, count]) =>
				__("{0} end-of-term students: {1}", [term, count])
			),
			__("Already in the campaign: {0}", [preview.existing]),
			__("Unsubscribed from promotional emails: {0} family email addresses", [preview.unsubscribed_emails]),
			...qas_campaigns.exclusions(preview.exclusions),
		];
		if (!preview.to_add) {
			frappe.msgprint({ title: __("No new students"), message: qas_campaigns.lines(lines) });
			return;
		}
		const confirm = new frappe.ui.Dialog({
			title: __("Import preview"),
			fields: [{ fieldname: "summary", fieldtype: "HTML", options: qas_campaigns.lines(lines) }],
			primary_action_label: __("Add {0} students", [preview.to_add]),
			primary_action() {
				qas_campaigns.submit(confirm, async () => {
					const result = await qas_campaigns.call("import_students", filters);
					confirm.hide();
					filtersDialog.hide();
					frappe.msgprint(qas_campaigns.lines([
						__("Added {0} students · {1} already in the campaign", [result.added, result.skipped]),
						...qas_campaigns.exclusions(result.exclusions),
					]));
				});
			},
		});
		confirm.show();
	}

	async function addOne(frm) {
		const campaign = frm.doc.name;
		const dialog = new frappe.ui.Dialog({
			title: __("Add one student"),
			fields: [
				{ fieldname: "text", label: __("Student or parent name"), fieldtype: "Data", reqd: 1 },
				{ fieldname: "results", fieldtype: "HTML" },
			],
			primary_action_label: __("Search"),
			primary_action({ text }) {
				qas_campaigns.submit(dialog, async () => {
					const results = dialog.fields_dict.results.$wrapper.empty();
					if (text.trim().length < 2) {
						results.text(__("Enter at least two characters."));
						return;
					}
					const matches = await qas_campaigns.call("search_students", { campaign, text });
					if (!matches.length) results.text(__("No students found."));
					for (const match of matches) {
						const button = $("<button>", { type: "button", class: "btn btn-default d-block mb-2" })
							.text([match.student_name, match.parent_name].filter(Boolean).join(" · "))
							.appendTo(results);
						button.on("click", () => {
							frappe.confirm(__("Add {0} to this campaign?", [frappe.utils.escape_html(match.student_name)]),
								async () => {
									const added = await qas_campaigns.call("add_student", { campaign, student: match.student });
									dialog.hide();
									if (!added.has_roster) {
										frappe.msgprint(__("Student added without an end-of-term roster. Term, campus and course are blank."));
									} else {
										frappe.show_alert({ message: __("Student added"), indicator: "green" });
									}
								});
						});
					}
				});
			},
		});
		dialog.show();
	}

	async function exportBatch(frm) {
		const campaign = frm.doc.name;
		const options = await qas_campaigns.call("batch_options", { campaign });
		if (!options.batches.length) {
			frappe.msgprint(__("There are no batches with Not sent targets."));
			return;
		}
		const dialog = new frappe.ui.Dialog({
			title: __("Export batch"),
			fields: [
				{ fieldname: "batch", label: __("Batch"), fieldtype: "Select", options: ["", ...options.batches], reqd: 1 },
				{ fieldname: "campus", label: __("Campus"), fieldtype: "Select", options: ["", ...options.campuses] },
			],
			primary_action_label: __("Preview export"),
			primary_action(values) {
				qas_campaigns.submit(dialog, () => qas_campaigns.previewExport({ ...values, campaign }));
			},
		});
		dialog.show();
	}
})();
