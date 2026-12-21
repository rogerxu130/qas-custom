(() => {
	const assets = "/assets/qas_custom/js/campaigns.js";

	frappe.ui.form.on("QAS Campaign Target", {
		refresh(frm) {
			if (frm.is_new()) return;
			frappe.require(assets, () => setupTarget(frm));
		},

		status(frm) {
			if (frm.doc.status === "Declined") {
				frappe.show_alert(__("If the parent asks to stop promotional emails, use Unsubscribe from promotional emails on this target."), 8);
			}
		},
	});

	async function setupTarget(frm) {
		const docname = frm.doc.name;
		const context = await qas_campaigns.call("target_context", { target: docname });
		if (frm.doc.name !== docname) return;

		const siblings = frm.fields_dict.siblings_html.$wrapper.empty();
		for (const sibling of context.siblings) {
			const item = $("<div>", { class: "mb-2" }).appendTo(siblings);
			const url = `/app/qas-campaign-target/${encodeURIComponent(sibling.name)}`;
			$("<a>", { href: url }).text(sibling.student_name || sibling.name).appendTo(item);
			$("<span>", { class: "text-muted ml-2" }).text([
				sibling.campus, sibling.status_label, sibling.latest_comment,
			].filter(Boolean).join(" · ")).appendTo(item);
		}
		if (!context.siblings.length) siblings.text(__("No other targets in this family."));

		const subscriptionAction = context.unsubscribed
			? __("Allow promotional emails again")
			: __("Unsubscribe from promotional emails");
		frm.add_custom_button(subscriptionAction, () => {
			const message = context.unsubscribed
				? __("Allow future promotional emails for this family? Declined targets will keep their current status.")
				: __("Unsubscribe this family from promotional emails and mark their eligible campaign targets Declined?");
			frappe.confirm(message, async () => {
				await qas_campaigns.call("set_family_subscription", {
					target: docname, unsubscribe: context.unsubscribed ? 0 : 1,
				});
				await frm.reload_doc();
			});
		});

		if (context.closed) {
			frm.disable_save();
			for (const field of ["status", "batch", "sent_date", "reminder_date", "responded_date",
				"incentive_ready_date", "incentive_delivered_date"]) {
				frm.set_df_property(field, "read_only", 1);
			}
			frm.set_intro(__("This campaign is closed. Set it back to Active to make changes."), "orange");
			return;
		}
		frm.enable_save();
		for (const field of ["status", "batch", "sent_date", "reminder_date", "responded_date",
			"incentive_ready_date", "incentive_delivered_date"]) {
			frm.set_df_property(field, "read_only", 0);
		}
		frm.set_intro("");
		frm.add_custom_button(__("Record response"), () => recordResponse(frm));
		if (context.has_incentive && frm.doc.status === "Responded") {
			frm.add_custom_button(__("Mark incentive ready"), () => setStatus(frm, "Incentive ready"));
		}
		if (context.has_incentive && frm.doc.status === "Incentive ready") {
			frm.add_custom_button(__("Mark incentive delivered"), () => setStatus(frm, "Incentive delivered"));
		}
	}

	async function setStatus(frm, status) {
		await frm.set_value("status", status);
		await frm.save();
	}

	function recordResponse(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("Save your changes before recording a response."));
			return;
		}
		const dialog = new frappe.ui.Dialog({
			title: __("Record response"),
			fields: [{ fieldname: "screenshots", fieldtype: "HTML" }],
			primary_action_label: __("Record response"),
			primary_action() {
				const files = Array.from(input.files);
				const submit = () => qas_campaigns.submit(dialog, () => upload(frm, dialog, files));
				if (files.length) submit();
				else frappe.confirm(__("Record the response without any screenshots?"), submit);
			},
		});
		const wrapper = dialog.fields_dict.screenshots.$wrapper;
		const id = `campaign-screenshots-${frm.doc.name}`;
		$("<label>", { for: id }).text(__("Private screenshots")).appendTo(wrapper);
		const input = $("<input>", {
			id, type: "file", accept: "image/png,image/jpeg,image/gif,image/webp", multiple: true, class: "d-block mb-3",
		}).appendTo(wrapper).get(0);
		dialog.show();
	}

	async function upload(frm, dialog, files) {
		const body = new FormData();
		body.append("target", frm.doc.name);
		body.append("confirm_without_screenshots", files.length ? 0 : 1);
		for (const file of files) body.append("screenshots", file);
		try {
			const response = await fetch("/api/method/qas_custom.api.campaigns.record_response", {
				method: "POST", headers: { "X-Frappe-CSRF-Token": frappe.csrf_token }, body,
			});
			if (!response.ok) {
				const error = await response.json().catch(() => ({}));
				if (error._server_messages) frappe.msgprint(JSON.parse(error._server_messages));
				else frappe.msgprint(__("Could not record the response. Check the screenshots and try again."));
				return;
			}
			dialog.hide();
			await frm.reload_doc();
		} catch {
			frappe.msgprint(__("Could not connect to the server to record the response."));
		}
	}
})();
