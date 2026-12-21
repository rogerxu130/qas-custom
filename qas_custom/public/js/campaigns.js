frappe.provide("qas_campaigns");

Object.assign(qas_campaigns, {
	constants: {
		target: "QAS Campaign Target",
		statuses: ["Not sent", "Sent", "Responded", "Incentive ready", "Incentive delivered", "Declined", "Not eligible"],
	},

	reasons: {
		no_parent: __("No linked parent"),
		unsubscribed: __("Parent unsubscribed from promotional emails"),
		inactive: __("Inactive parent"),
		invalid_email: __("No valid parent email"),
		sending: __("A campaign email is already in progress"),
		excluded_status: __("Declined or not eligible"),
	},

	async call(method, args) {
		const response = await frappe.call({
			method: `qas_custom.api.campaigns.${method}`,
			args,
		});
		return response.message;
	},

	lines(values) {
		return values.map((value) => $("<div>").text(value).prop("outerHTML")).join("");
	},

	exclusions(counts) {
		return Object.entries(counts).map(([key, count]) => `${this.reasons[key]} ${count}`);
	},

	async submit(dialog, action) {
		const button = dialog.get_primary_btn().prop("disabled", true);
		try {
			await action();
		} finally {
			button.prop("disabled", false);
		}
	},

	async previewExport(args) {
		const preview = await this.call("preview_export", args);
		const lines = [
			__("Email addresses to export: {0}", [preview.emails]),
			__("Excluded targets: {0} · Excluded email addresses: {1}", [
				preview.excluded_targets, preview.excluded_emails,
			]),
			...this.exclusions(preview.exclusions),
		];
		if (preview.previously_sent) {
			lines.push(__("This selection includes {0} targets already past Not sent.", [preview.previously_sent]));
		}
		if (!preview.emails) {
			frappe.msgprint({ title: __("No eligible recipients"), message: this.lines(lines) });
			return;
		}
		frappe.confirm(this.lines(lines), () => {
			open_url_post("/api/method/qas_custom.api.campaigns.export_xlsx", { ...args }).remove();
		});
	},
});
