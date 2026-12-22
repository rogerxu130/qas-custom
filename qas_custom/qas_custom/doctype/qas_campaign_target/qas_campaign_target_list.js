(() => {
	const doctype = "QAS Campaign Target";
	const assets = "/assets/qas_custom/js/campaigns.js";

	frappe.listview_settings[doctype] = {
		hide_name_column: true,
		add_fields: ["status", "status_label", "latest_comment"],
		formatters: {
			status_label(value) {
				return frappe.utils.escape_html(value || "");
			},
			latest_comment(value) {
				return frappe.utils.escape_html(value || "");
			},
		},
		onload(list) {
			// Count the subject and Frappe's tag column as well as the seven data columns.
			if (!list.list_view_settings.total_fields) {
				list.list_view_settings.total_fields = 9;
				list.setup_columns();
				list.render_header(true);
			}
			addEmailSearch(list);
			list.can_create = false;
			list.page.clear_primary_action();
			list.page.add_inner_button(__("Open campaign"), () => {
				const filters = list.filter_area.get();
				const campaign = filters.find((filter) => filter[1] === "campaign" && filter[2] === "=");
				if (campaign) {
					frappe.set_route("Form", "QAS Campaign", campaign[3]);
				} else {
					frappe.set_route("List", "QAS Campaign");
				}
			});
			const actions = [
				["batch", __("Set batch")],
				["export", __("Export Excel")],
				["sent", __("Mark as sent")],
				["status", __("Change status")],
			];
			for (const [operation, label] of actions) {
				list.page.add_actions_menu_item(label, () => {
					const names = list.get_checked_items(true);
					if (names.length) frappe.require(assets, () => actionDialog(list, names, operation, label));
				});
			}
		},
	};

	// Targets do not store an address, so match the live Parent email on the server
	// and narrow the list to those parents.
	function addEmailSearch(list) {
		const area = list.filter_area;
		let parents = null;
		let latestSearch = 0;

		const field = list.page.add_field({
			fieldname: "email_search", label: __("Email"), fieldtype: "Data", is_filter: 1,
			async onchange() {
				const search = ++latestSearch;
				const text = (field.get_value() || "").trim();
				// Show nothing, rather than unrelated families, if the search fails.
				let matches = text ? [] : null;
				try {
					if (text) {
						const response = await frappe.call({
							method: "qas_custom.api.campaigns.search_parents_by_email", args: { text },
						});
						matches = response.message;
					}
				} finally {
					if (search === latestSearch) {
						parents = matches;
						area.debounced_refresh_list_view();
					}
				}
			},
		}, area.standard_filters_wrapper);
		field.$wrapper.insertAfter(list.page.fields_dict.student_name.$wrapper);

		// This box is not a DocType field, so keep it out of Frappe's own filters.
		const getStandardFilters = area.get_standard_filters.bind(area);
		area.get_standard_filters = () => getStandardFilters().filter((filter) => filter[1] !== "email_search");

		const getFilters = list.get_filters_for_args.bind(list);
		list.get_filters_for_args = () => {
			const filters = getFilters();
			if (parents) filters.push([doctype, "parent_record", "in", parents.length ? parents : [""]]);
			return filters;
		};

		// Keep addresses and matched parents out of the page URL.
		list.get_search_params = () => {
			const params = new URLSearchParams();
			for (const [filterDoctype, fieldname, operator, value] of getFilters()) {
				params.append(
					filterDoctype === doctype ? fieldname : `${filterDoctype}.${fieldname}`,
					operator === "=" ? value : JSON.stringify([operator, value])
				);
			}
			return params;
		};
	}

	async function actionDialog(list, names, operation, label) {
		const fields = [];
		if (operation !== "status") {
			const summary = await qas_campaigns.call("selection_summary", { names, operation });
			const lines = [
				__("Selected: {0} students · {1} family email addresses", [summary.students, summary.emails]),
			];
			if (summary.siblings) {
				lines.push(__("{0} additional siblings in this campaign can be included.", [summary.siblings]));
			}
			if (summary.previously_sent && operation !== "batch") {
				lines.push(__("{0} selected targets are already past Not sent.", [summary.previously_sent]));
			}
			fields.push({ fieldname: "summary", fieldtype: "HTML", options: qas_campaigns.lines(lines) });
			if (summary.siblings) {
				fields.push({
					fieldname: "include_siblings", fieldtype: "Check",
					label: __("Include siblings in this campaign"), default: 1,
				});
			}
		}
		if (operation === "batch") {
			fields.push({
				fieldname: "batch", label: __("Batch number"), fieldtype: "Data",
				description: __("Leave blank to remove the batch."),
			});
		}
		if (operation === "sent") {
			fields.push(
				{ fieldname: "sent_date", label: __("Sent date"), fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
				{ fieldname: "sent_note", label: __("Note"), fieldtype: "Data" },
				{ fieldname: "update_already_sent", label: __("Also update targets already marked Sent"), fieldtype: "Check" },
			);
		}
		if (operation === "status") {
			fields.push({
				fieldname: "status", label: __("Status"), fieldtype: "Select",
				options: ["", ...qas_campaigns.constants.statuses], reqd: 1,
			});
			fields.push({
				fieldname: "declined_help", fieldtype: "HTML", depends_on: 'eval:doc.status==="Declined"',
				options: qas_campaigns.lines([
					__("If the parent asks to stop promotional emails, open the target and use Unsubscribe from promotional emails."),
				]),
			});
		}

		const dialog = new frappe.ui.Dialog({
			title: label,
			fields,
			primary_action_label: operation === "export" ? __("Preview export") : label,
			primary_action(values) {
				qas_campaigns.submit(dialog, async () => {
					const args = { names, ...values, include_siblings: values.include_siblings || 0 };
					if (operation === "export") {
						await qas_campaigns.previewExport(args);
						return;
					}
					const result = await qas_campaigns.call("bulk_update", { ...args, operation });
					dialog.hide();
					list.refresh();
					showResult(operation, result);
				});
			},
		});
		dialog.show();
	}

	function showResult(operation, result) {
		const lines = [__("Updated {0} targets.", [result.updated])];
		if (operation === "sent") {
			lines.push(__("Skipped {0} targets already past Not sent.", [result.already_sent]));
			for (const item of result.skipped) {
				lines.push(`${item.student_name} (${item.target}) · ${qas_campaigns.reasons[item.reason]}`);
			}
		}
		frappe.msgprint(qas_campaigns.lines(lines));
	}
})();
