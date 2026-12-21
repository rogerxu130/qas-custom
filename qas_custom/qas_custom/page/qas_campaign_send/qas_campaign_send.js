(() => {
	const pageName = "qas-campaign-send";
	const languages = ["English", "Chinese"];

	frappe.pages[pageName].on_page_load = (wrapper) => {
		wrapper.campaignMail = new SendPage(wrapper);
	};
	frappe.pages[pageName].on_page_show = (wrapper) => {
		wrapper.campaignMail.open(frappe.get_route()[1]);
	};

	class SendPage {
		constructor(wrapper) {
			this.page = frappe.ui.make_app_page({ parent: wrapper, title: __("Send campaign emails"), single_column: true });
			this.main = $(this.page.main);
			this.version = 0;
		}

		async call(action, args = {}) {
			const response = await frappe.call({
				method: `qas_custom.api.campaigns.${action}`,
				args: { campaign: this.campaign, ...args },
			});
			return response.message;
		}

		async open(campaign) {
			const version = ++this.version;
			this.campaign = campaign;
			clearTimeout(this.deliveryTimer);
			this.selectionOverrides = new Map();
			this.rowId = null;
			this.rows = [];
			this.main.empty();
			this.page.clear_primary_action();
			if (!campaign) {
				this.main.text(__("Open a Campaign to select its recipients."));
				return;
			}
			const options = await this.call("email_options");
			if (version !== this.version) return;

			this.page.set_title(__("Send emails · {0}", [campaign]));
			this.page.set_secondary_action(__("Campaign"), () => frappe.set_route("Form", "QAS Campaign", campaign));
			this.config = $("<div class='row mt-3'></div>").appendTo(this.main);
			const refresh = () => this.loadRows();
			const changeScope = () => this.loadRows(true);
			this.emailType = this.select(this.config, __("Email type"), options.email_types, refresh);
			this.batch = this.select(this.config, __("Batch"), options.batches, changeScope);
			this.campus = this.select(this.config, __("Campus"), options.campuses, changeScope, __("All campuses"));
			this.templates = Object.fromEntries(languages.map((language) => [
				language,
				this.select(this.config, __("{0} template", [__(language)]),
					options.templates.filter((template) => template.language === language)
						.map((template) => [template.name, template.title]), refresh),
			]));
			this.account = this.select(this.config, __("Outgoing email account"),
				options.accounts.map((account) => [account.name, `${account.name} · ${account.email_id}`]), async () => {
					this.setBusy(true);
					try {
						this.account.val(await this.call("select_email_account", { account: this.account.val() || "" }));
						this.savedAccount = this.account.val();
					} catch (error) {
						this.account.val(this.savedAccount);
						throw error;
					} finally {
						this.setBusy(false);
						await this.loadRows();
					}
				});
			this.account.val(options.account || "");
			this.savedAccount = this.account.val();
			this.testTo = options.test_to;

			const toolbar = $("<div class='d-flex align-items-center flex-wrap mb-3'></div>").appendTo(this.main);
			const filter = $("<label class='mr-3 mb-0'></label>").appendTo(toolbar);
			this.onlyChecks = $("<input type='checkbox' class='mr-2'>").appendTo(filter).on("change", () => this.renderRows());
			filter.append(document.createTextNode(__("Only rows to check")));
			const resendLabel = $("<label class='mr-3 mb-0'></label>").appendTo(toolbar);
			this.resend = $("<input type='checkbox' class='mr-2'>").appendTo(resendLabel)
				.on("change", refresh);
			resendLabel.append(document.createTextNode(__("Allow resend")));
			$("<button type='button' class='btn btn-default mr-2'></button>")
				.text(__("Refresh roster")).appendTo(toolbar).on("click", () => this.loadRows());

			this.languageBulk = this.select(toolbar, __("Language for selected rows"), languages);
			this.languageBulk.on("change", async () => {
				const value = this.languageBulk.val();
				const ids = this.checked().map((row) => row.id);
				this.languageBulk.val("");
				if (value && ids.length) await this.edit(ids, "language", value);
			});
			this.testButton = $("<button type='button' class='btn btn-default ml-2'></button>")
				.text(__("Send test")).appendTo(toolbar).on("click", () => this.testDialog());
			this.sendButton = $("<button type='button' class='btn btn-primary ml-2'></button>")
				.appendTo(toolbar).on("click", () => this.confirmSend());
			this.delivery = $("<div class='border rounded p-3 mb-3' role='region'></div>")
				.attr("aria-label", __("Campaign delivery status")).appendTo(this.main);
			this.problem = $("<p class='text-muted' role='status'></p>").appendTo(this.main);
			this.columns = $("<div class='row'></div>").appendTo(this.main);
			this.tableArea = $("<div class='col-lg-8' style='overflow:auto'></div>").appendTo(this.columns);
			this.previewArea = $("<div class='col-lg-4'></div>").appendTo(this.columns);
			await this.loadRows();
			this.pollDelivery();
		}

		select(container, label, items, onChange, placeholder = __("Select…")) {
			const id = frappe.dom.get_unique_id();
			const group = $("<div class='form-group col-md-4'></div>").appendTo(container);
			$("<label class='control-label'></label>").attr("for", id).text(label).appendTo(group);
			const select = $("<select class='form-control'></select>").attr("id", id).appendTo(group);
			$("<option value=''></option>").text(placeholder).appendTo(select);
			for (const item of items) {
				const [value, text] = Array.isArray(item) ? item : [item, item];
				$("<option></option>").val(value).text(text).appendTo(select);
			}
			if (onChange) select.on("change", onChange);
			return select;
		}

		selection() {
			return {
				batch: this.batch.val(),
				campus: this.campus.val(),
				email_type: this.emailType.val(),
				resend: this.resend.prop("checked") ? 1 : 0,
				templates: Object.fromEntries(languages.map((language) => [language, this.templates[language].val()])),
			};
		}

		async loadRows(reset = false) {
			const version = ++this.version;
			this.setBusy(true);
			try {
				const result = await this.call("email_review", this.selection());
				if (version === this.version) this.applyRows(result, reset);
			} finally {
				if (version === this.version) this.setBusy(false);
			}
		}

		setBusy(busy) {
			this.busy = busy;
			this.config.find(":input").prop("disabled", busy);
			this.tableArea?.find(":input:not([data-blocked])").prop("disabled", busy);
			this.updateButtons();
		}

		applyRows(result, reset = false) {
			this.rows = result.rows;
			this.blocked = result.problem;
			this.problem.text(result.problem);
			if (reset) this.selectionOverrides.clear();
			for (const row of this.rows) {
				if (row.errors.length && this.selectionOverrides.get(row.id) === true) {
					this.selectionOverrides.delete(row.id);
				}
			}
			if (!this.rows.some((row) => row.id === this.rowId)) this.rowId = null;
			this.renderRows();
		}

		isChecked(row) {
			return !row.errors.length && (this.selectionOverrides.get(row.id) ?? row.checked);
		}

		checked() {
			return this.rows.filter((row) => this.isChecked(row));
		}

		updateButtons() {
			const visible = this.visibleRows();
			const row = visible.find((item) => item.id === this.rowId) || visible[0];
			this.testButton?.prop("disabled", Boolean(this.busy || this.blocked || !row?.preview
				|| row.preview.blanks.length || !row.preview.subject));
			const count = this.checked().length;
			this.languageBulk?.prop("disabled", this.busy || !count);
			this.sendButton?.text(__("Send {0} emails", [count]))
				.prop("disabled", Boolean(this.busy || this.blocked || !count));

		}

		async edit(ids, field, value, student) {
			const version = this.version;
			this.setBusy(true);
			try {
				const result = await this.call("edit_email_rows", { selection: this.selection(), ids, field, value, student });
				if (version === this.version) this.applyRows(result);
			} catch (error) {
				if (version === this.version) this.renderRows();
				throw error;
			} finally {
				if (version === this.version) this.setBusy(false);
			}
		}

		visibleRows() {
			return this.onlyChecks.prop("checked")
				? this.rows.filter((row) => row.warnings.length || row.errors.length)
				: this.rows;
		}

		renderRows() {
			const visible = this.visibleRows();
			this.tableArea.empty();
			if (!visible.length) {
				this.tableArea.text(__("No matching rows."));
				this.renderPreview();
				return;
			}
			const table = $("<table class='table table-bordered table-sm'></table>").appendTo(this.tableArea);
			const header = $("<tr></tr>").appendTo($("<thead></thead>").appendTo(table));
			for (const label of ["Select", "Greeting", "Children", "Email", "Campus", "Language", "Classes", "Currently enrolled", "Checks"]) {
				$("<th scope='col'></th>").text(__(label)).appendTo(header);
			}
			const body = $("<tbody></tbody>").appendTo(table);
			for (const row of visible) this.renderRow(body, row);
			this.renderPreview();
		}

		renderRow(body, row) {
			const tr = $("<tr></tr>").appendTo(body);
			if (row.errors.length) tr.addClass("table-danger");
			else if (row.warnings.length) tr.addClass("table-warning");
			const cell = () => $("<td></td>").appendTo(tr);
			const toggle = cell();
			$("<input type='checkbox'>").attr("aria-label", __("Select email for {0}", [row.greeting.original]))
				.prop({ checked: this.isChecked(row), disabled: Boolean(row.errors.length) })
				.appendTo(toggle).on("change", (event) => {
					if (event.target.checked && row.checked) this.selectionOverrides.delete(row.id);
					else this.selectionOverrides.set(row.id, event.target.checked);
					this.updateButtons();
				});
			if (row.errors.length) toggle.find("input").attr("data-blocked", "");
			tr.on("click focusin", () => this.showRow(row.id));
			const name = (parent, details, field, label, student) => {
				$("<input class='form-control input-xs' type='text' maxlength='60'>")
					.attr("aria-label", label).val(details.value).appendTo(parent)
					.on("change", (event) => this.edit([row.id], field, event.target.value, student));
				$("<small class='text-muted d-block'></small>").text(details.original).appendTo(parent);
			};
			name(cell(), row.greeting, "greeting", __("Greeting"));
			const childCell = cell();
			for (const child of row.children) name(childCell, child, "child", __("Child name"), child.student);
			$("<small class='d-block'></small>").text(row.child_names).appendTo(childCell);
			const address = cell();
			$("<button type='button' class='btn btn-link btn-xs p-0'></button>")
				.text(row.email || __("No email")).appendTo(address).on("click", () => this.showRow(row.id));
			const campus = cell();
			if (row.campuses.length > 1) {
				this.rowSelect(campus, __("Campus"), row.campuses, row.campus, (value) => this.edit([row.id], "campus", value), true);
			} else campus.text(row.campus || "");
			this.rowSelect(cell(), __("Language"), languages, row.language, (value) => this.edit([row.id], "language", value));
			cell().text(row.classes.join(", "));
			cell().text(row.enrolment.length > 1 ? __("Mixed") : row.enrolment[0] ? __("Yes") : __("No"));
			const checks = cell();
			for (const message of [...row.errors, ...row.warnings]) $("<div></div>").text(message).appendTo(checks);
		}

		rowSelect(cell, label, choices, value, onChange, empty = false) {
			const select = $("<select class='form-control input-xs'></select>").attr("aria-label", label).appendTo(cell);
			if (empty) $("<option value=''></option>").text(__("Choose…")).appendTo(select);
			for (const choice of choices) $("<option></option>").val(choice).text(choice).appendTo(select);
			select.val(value || "").on("change", () => onChange(select.val()));
		}

		showRow(id) {
			if (this.rowId === id) return;
			this.rowId = id;
			this.renderPreview();
		}

		renderPreview() {
			const visible = this.visibleRows();
			const index = Math.max(0, visible.findIndex((row) => row.id === this.rowId));
			const row = visible[index];
			this.previewArea.empty();
			this.rowId = row?.id || null;
			this.updateButtons();
			if (!row) return;
			const nav = $("<div class='d-flex justify-content-between mb-2'></div>").appendTo(this.previewArea);
			for (const [label, offset] of [[__("Previous email"), -1], [__("Next email"), 1]]) {
				const other = visible[index + offset];
				$("<button type='button' class='btn btn-default btn-xs'></button>").text(label)
					.prop("disabled", !other).appendTo(nav).on("click", () => this.showRow(other.id));
			}
			const preview = row.preview;
			if (!preview) return;
			for (const [label, value] of [
				[__("Subject"), preview.subject],
				[__("From"), `${preview.sender_name}${preview.sender_email ? ` <${preview.sender_email}>` : ""}`],
				[__("To"), row.email],
			]) {
				const line = $("<p class='mb-1'></p>").appendTo(this.previewArea);
				$("<strong></strong>").text(label + " ").appendTo(line);
				line.append(document.createTextNode(value));
			}
			$("<iframe class='w-100 border rounded' sandbox style='min-height:420px'></iframe>")
				.attr({ title: __("Email preview"), srcdoc: preview.body_html }).appendTo(this.previewArea);
		}

		confirmSend() {
			const checked = this.checked();
			if (checked.length > 200) {
				frappe.msgprint(__("Select at most 200 emails per send."));
				return;
			}
			const { email_type, templates, batch, campus, resend } = this.selection();
			const message = $("<div></div>").append($("<p></p>").text(
				__("Send {0} campaign emails?", [checked.length])
			));
			if (email_type === "Non-promotional") {
				const optedOut = checked.filter((row) => row.unsubscribed).length;
				message.append(
					$("<p></p>").text(__("This will also go to {0} parents who unsubscribed from promotional emails.", [optedOut])),
					$("<p></p>").text(__("If this email contains a promotion or offer, select Promotional.")),
				);
			}
			frappe.confirm(message.prop("outerHTML"), async () => {
				this.setBusy(true);
				try {
					await this.call("send", {
						kind: "Initial", email_type, selection: { batch, campus }, templates, resend,
						rows: checked.map((row) => ({ id: row.id, preview_hash: row.preview_hash })),
					});
					await this.loadRows();
					await this.refreshDelivery();
				} finally {
					this.setBusy(false);
				}
			});
		}

		async pollDelivery() {
			const campaign = this.campaign;
			try {
				await this.refreshDelivery();
			} finally {
				const route = frappe.get_route();
				if (route[0] === pageName && route[1] === campaign) {
					clearTimeout(this.deliveryTimer);
					this.deliveryTimer = setTimeout(() => this.pollDelivery(), 15000);
				}
			}
		}

		async refreshDelivery() {
			const campaign = this.campaign;
			const result = await this.call("email_delivery_status");
			if (campaign !== this.campaign) return;
			const counts = result.counts;
			this.delivery.empty();
			$("<p class='mb-1'></p>").text(__("Sent {0} · Waiting {1} · Failed {2} · Skipped {3} · Cancelled {4}", [
				counts.Sent, counts.Pending + counts.Queued, counts.Failed, counts.Skipped, counts.Cancelled,
			])).appendTo(this.delivery);
			$("<p class='text-muted mb-1'></p>").text(
				__("You can close this page while emails are sending. Sent means the mail server accepted the message. Bounces return to the outgoing mailbox.")
			).appendTo(this.delivery);
			if (counts.Pending) {
				$("<button type='button' class='btn btn-default btn-xs'></button>").text(__("Cancel pending"))
					.appendTo(this.delivery).on("click", () => frappe.confirm(
						__("Cancel all emails that have not entered Email Queue?"),
						() => this.deliveryAction("cancel_pending_emails"),
					));
			}
			for (const failed of result.failed) {
				const line = $("<div class='d-flex align-items-center mt-1'></div>").appendTo(this.delivery);
				$("<a class='mr-2'></a>").attr("href", `/app/qas-campaign-email/${encodeURIComponent(failed.name)}`)
					.text(failed.name).appendTo(line);
				$("<span class='mr-2'></span>").text(__(failed.error || "")).appendTo(line);
				if (failed.retryable) {
					$("<button type='button' class='btn btn-default btn-xs'></button>").text(__("Retry failed"))
						.appendTo(line).on("click", () => this.deliveryAction("retry_failed_email", { name: failed.name }));
				}
			}
		}

		async deliveryAction(action, args) {
			const result = await this.call(action, args);
			if (result.reason) frappe.msgprint(result.reason);
			await this.loadRows();
			await this.refreshDelivery();
		}

		testDialog() {
			const dialog = new frappe.ui.Dialog({
				title: __("Send test"),
				fields: [{ fieldname: "email", fieldtype: "Data", options: "Email", label: __("Test recipient"),
					reqd: 1, default: this.testTo }],
				primary_action_label: __("Send test"),
				primary_action: async ({ email }) => {
					dialog.get_primary_btn().prop("disabled", true);
					try {
						await this.call("send_test_email", { selection: this.selection(), email, row_id: this.rowId });
						dialog.hide();
						frappe.show_alert({ message: __("Test email sent."), indicator: "green" });
						await this.loadRows();

					} finally {
						dialog.get_primary_btn().prop("disabled", false);
					}
				},
			});
			dialog.show();
		}
	}
})();
