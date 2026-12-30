// Copyright (c) 2026, Frappe and contributors
// For license information, please see LICENSE

const RESOURCES = [
	{
		resource: "Product",
		title: __("Products"),
		doctype: "Item",
		description: __("Shopify product metafields are saved on every Item of the product."),
	},
	{
		resource: "Variant",
		title: __("Product Variants"),
		doctype: "Item",
		description: __("Shopify variant metafields are saved on the Item of each variant."),
	},
	{
		resource: "Order",
		title: __("Orders"),
		doctype: "Sales Order",
		description: __("Shopify order metafields are saved on the Sales Order."),
	},
	{
		resource: "Customer",
		title: __("Customers"),
		doctype: "Customer",
		description: __("Shopify customer metafields are saved on the Customer."),
	},
];
const REFERENCE_TYPES = ["metaobject_reference", "list.metaobject_reference"];
const SHOPIFY_TYPE_LABELS = {
	single_line_text_field: __("Single line text"),
	multi_line_text_field: __("Multi-line text"),
	rich_text_field: __("Rich text"),
	number_integer: __("Integer"),
	number_decimal: __("Decimal"),
	boolean: __("True or false"),
	date: __("Date"),
	date_time: __("Date and time"),
	money: __("Money"),
	dimension: __("Dimension"),
	weight: __("Weight"),
	volume: __("Volume"),
	rating: __("Rating"),
	url: __("URL"),
	link: __("Link"),
	color: __("Color"),
	id: __("ID"),
	json: __("JSON"),
	file_reference: __("File"),
	product_reference: __("Product"),
	variant_reference: __("Product variant"),
	collection_reference: __("Collection"),
	customer_reference: __("Customer"),
	order_reference: __("Order"),
	page_reference: __("Page"),
	mixed_reference: __("Mixed reference"),
	product_taxonomy_value_reference: __("Category value"),
};
const NO_DEFINITIONS = { metafields: [], metaobjects: [], field_rules: {} };
const NO_RULE = {
	field_types: [],
	metaobject_field_types: [],
	units: [],
	unit_field_types: [],
	created_field_type: "Data",
	created_unit_field_type: null,
};
const FIELD_METHODS = "shopify_integration.shopify.metafield_fields";
const LIST_COLUMNS =
	"grid-template-columns: 20px minmax(0, 2fr) minmax(0, 1.6fr) minmax(0, 2fr) 64px";
const TABLE_ONLY_TYPES = ["list.metaobject_reference"];

const state = {
	definitions: {},
	target_fields: null,
	search: "",
	only_synced: false,
	selected: new Set(),
	tab: RESOURCES[0].resource,
};

const SYNC_DOCTYPE = "Shopify Metafield Sync";
const CHILD_DOCTYPES = {
	metafield_mapping: "Shopify Metafield Mapping",
	metaobject_mapping: "Shopify Metaobject Mapping",
	metaobject_field_mapping: "Shopify Metaobject Field Mapping",
};

frappe.ui.form.on("Shopify Account", {
	refresh(frm) {
		show_metafield_mapping(frm);
	},

	on_tab_change(frm) {
		show_metafield_mapping(frm);
	},
});

class MetafieldMapping {
	constructor(account_frm) {
		this.account = account_frm.doc.name;
		this.wrapper = account_frm.get_field("metafields_html").$wrapper;
		this.doc = null;
	}

	load() {
		return frappe.db
			.exists(SYNC_DOCTYPE, this.account)
			.then((exists) =>
				exists ? frappe.db.get_doc(SYNC_DOCTYPE, this.account) : this.new_doc()
			)
			.then((doc) => {
				this.doc = doc;
			});
	}

	new_doc() {
		const doc = { doctype: SYNC_DOCTYPE, shopify_account: this.account };
		for (const table of Object.keys(CHILD_DOCTYPES)) doc[table] = [];
		return doc;
	}

	is_new() {
		return !this.doc.name;
	}

	add_child(table, values) {
		const rows = (this.doc[table] = this.doc[table] || []);
		const row = { doctype: CHILD_DOCTYPES[table], ...values, idx: rows.length + 1 };
		rows.push(row);
		return row;
	}

	save() {
		return frappe.xcall("frappe.client.save", { doc: this.doc }).then(
			(doc) => {
				this.doc = doc;
			},
			(error) => this.load().then(() => Promise.reject(error))
		);
	}
}

function show_metafield_mapping(frm) {
	if (frm.is_new() || frm.get_active_tab()?.df?.fieldname !== "metafields_tab") return;
	const wrapper = frm.get_field("metafields_html").$wrapper;
	if (!frm.doc.enable_shopify) {
		wrapper.html(empty_state(__("Enable this Shopify Account to map its metafields.")));
		return;
	}
	if (!frm.metafield_mapping || frm.metafield_mapping.account !== frm.doc.name) {
		frm.metafield_mapping = new MetafieldMapping(frm);
	}
	const mapping = frm.metafield_mapping;
	mapping.wrapper = wrapper;
	with_target_fields(() =>
		mapping.load().then(() => {
			render(mapping);
			if (!state.definitions[mapping.account]) load_definitions(mapping, { quiet: true });
		})
	);
}

function load_definitions(mapping, { update_saved = false, quiet = false } = {}) {
	return frappe
		.xcall(
			"shopify_integration.shopify.metafields.fetch_shopify_definitions",
			{ shopify_account: mapping.doc.shopify_account },
			"GET",
			quiet
				? {}
				: { freeze: true, freeze_message: __("Reading definitions from Shopify...") }
		)
		.then((definitions) => {
			state.definitions[mapping.doc.shopify_account] = definitions;
			if (!update_saved || mapping.is_new() || !update_saved_rows(mapping, definitions))
				return null;
			return mapping.save();
		})
		.then(() => render(mapping));
}

function with_definitions(mapping, callback) {
	if (state.definitions[mapping.doc.shopify_account]) return callback();
	load_definitions(mapping).then(callback);
}

function store_definitions(mapping) {
	return state.definitions[mapping.doc.shopify_account] || NO_DEFINITIONS;
}

function field_rule(mapping, shopify_type) {
	return store_definitions(mapping).field_rules[shopify_type || ""] || NO_RULE;
}

function update_saved_rows(mapping, definitions) {
	let changed = false;
	const update = (row, values) => {
		for (const [field, value] of Object.entries(values)) {
			if (value && row[field] !== value) {
				row[field] = value;
				changed = true;
			}
		}
	};

	const metafields = {};
	for (const d of definitions.metafields) metafields[metafield_id(d)] = d;
	for (const row of mapping.doc.metafield_mapping || []) {
		const d = metafields[metafield_id(row)];
		if (d) update(row, { definition_name: d.definition_name, shopify_type: d.shopify_type });
	}

	const metaobjects = {};
	for (const d of definitions.metaobjects) metaobjects[d.type] = d;
	for (const row of mapping.doc.metaobject_mapping || []) {
		const d = metaobjects[row.metaobject_type];
		if (d) update(row, { definition_name: d.name });
	}
	for (const row of mapping.doc.metaobject_field_mapping || []) {
		const d = metaobjects[row.metaobject_type];
		const field = d && (d.fields || []).find((f) => f.key === row.field_key);
		if (field)
			update(row, {
				metaobject_name: d.name,
				field_name: field.name,
				field_type: field.type,
			});
	}
	return changed;
}

function metafield_list(mapping) {
	const saved = mapping.doc.metafield_mapping || [];
	const by_id = {};
	for (const row of saved) by_id[metafield_id(row)] = row;
	const list = store_definitions(mapping).metafields.map(
		(d) => by_id[metafield_id(d)] || { ...d }
	);
	const listed = new Set(list.map(metafield_id));
	return [...list, ...saved.filter((row) => !listed.has(metafield_id(row)))];
}

function saved_row(mapping, row) {
	if (row.doctype) return row;
	return mapping.add_child("metafield_mapping", {
		shopify_resource: row.shopify_resource,
		definition_name: row.definition_name,
		namespace: row.namespace,
		key: row.key,
		shopify_type: row.shopify_type,
		metaobject_type: row.metaobject_type,
	});
}

function with_target_fields(callback) {
	if (state.target_fields) return callback();
	frappe
		.xcall("shopify_integration.shopify.metafields.get_all_target_fields", {}, "GET")
		.then((fields) => {
			state.target_fields = fields || {};
			callback();
		});
}

function metafield_id(row) {
	return [row.shopify_resource, row.namespace, row.key].join("::");
}

function metaobject_type_of(mapping, row) {
	if (row.metaobject_type) return row.metaobject_type;
	const match = store_definitions(mapping).metafields.find(
		(d) => metafield_id(d) === metafield_id(row)
	);
	return match ? match.metaobject_type : null;
}

function metaobject_definition(mapping, type) {
	return store_definitions(mapping).metaobjects.find((m) => m.type === type);
}

function metaobject_row(mapping, type) {
	return (mapping.doc.metaobject_mapping || []).find((r) => r.metaobject_type === type);
}

function resource_doctype(resource) {
	return RESOURCES.find((g) => g.resource === resource).doctype;
}

function is_synced(row) {
	return Boolean(row.erpnext_fieldname || row.copy_fields);
}

function render(mapping) {
	if (!state.target_fields) return;
	if (!mapping.doc) return;
	const wrapper = mapping.wrapper;

	const rows = metafield_list(mapping);
	const search = state.search.toLowerCase();
	const group = RESOURCES.find((g) => g.resource === state.tab);
	const group_rows = rows.filter((r) => r.shopify_resource === group.resource);
	const shown = group_rows.filter(
		(r) =>
			(!state.only_synced || is_synced(r)) &&
			(!search ||
				`${r.definition_name} ${r.namespace}.${r.key}`.toLowerCase().includes(search))
	);
	const selectable = shown.filter((r) => !is_synced(r)).map(metafield_id);
	const selected = selected_rows(group_rows);
	const list = shown.length
		? list_html(
				shown.map((r) => ({
					id: metafield_id(r),
					title: r.definition_name || r.key,
					shopify_type: type_label(mapping, r),
					target: row_target_label(mapping, r),
					fieldname: r.erpnext_fieldname,
					selectable: !is_synced(r),
				})),
				selectable
		  )
		: empty_state(empty_reason(mapping, group_rows, group_rows.filter(is_synced).length));
	const html =
		tabs_html(rows) +
		summary_html(mapping, group, group_rows) +
		toolbar_html(selected.length) +
		list;
	wrapper.html(html);
	bind_toolbar(mapping, wrapper);
	wrapper.find("[data-resource-tab]").on("click", function (e) {
		e.preventDefault();
		state.tab = $(this).attr("data-resource-tab");
		state.selected.clear();
		render(mapping);
	});
	wrapper.find("[data-select]").on("change", function () {
		const id = $(this).attr("data-select");
		if ($(this).is(":checked")) state.selected.add(id);
		else state.selected.delete(id);
		render(mapping);
	});
	wrapper.find(".metafield-select-all").on("change", function () {
		const checked = $(this).is(":checked");
		for (const id of selectable) {
			if (checked) state.selected.add(id);
			else state.selected.delete(id);
		}
		render(mapping);
	});
	wrapper
		.find(".metafield-auto-create")
		.on("click", () => auto_create_fields(mapping, selected));
	wrapper.find("[data-metafield]").on("click", function () {
		const row = rows.find((r) => metafield_id(r) === $(this).attr("data-metafield"));
		if (row) open_metafield_dialog(mapping, row);
	});
}

function tabs_html(rows) {
	const tabs = RESOURCES.map((group) => {
		const count = rows.filter((r) => r.shopify_resource === group.resource).length;
		const active = group.resource === state.tab;
		const style = active
			? "color: var(--text-color); font-weight: 600; border-bottom: 2px solid var(--text-color)"
			: "color: var(--text-muted); border-bottom: 2px solid transparent";
		return `
			<a href="#" data-resource-tab="${group.resource}"
				style="${style}; padding: var(--padding-sm) 0; white-space: nowrap; text-decoration: none">
				${group.title}
				<span class="badge badge-pill badge-light" style="margin-left: 4px">${count}</span>
			</a>`;
	});
	return `
		<div style="display: flex; align-items: center; gap: var(--margin-xl); overflow-x: auto;
			border-bottom: 1px solid var(--border-color); margin-bottom: var(--margin-md)">
			${tabs.join("")}
			<button class="btn btn-xs btn-default metafield-fetch" style="margin-left: auto"
				title="${__("Read the metafield definitions of all resources from Shopify again")}">
				${__("Refresh from Shopify")}</button>
		</div>`;
}

function summary_html(mapping, group, group_rows) {
	const synced = group_rows.filter(is_synced).length;
	let progress = __("Reading from Shopify...");
	if (state.definitions[mapping.doc.shopify_account]) {
		progress = group_rows.length
			? __("{0} of {1} metafields synced", [synced, group_rows.length])
			: __("No metafields defined in Shopify");
	}
	return `
		<div class="flex justify-between align-center small" style="gap: var(--margin-md);
			margin-bottom: var(--margin-md)">
			<span class="text-muted">${group.description}</span>
			<span class="indicator-pill ${synced ? "green" : "gray"}" style="white-space: nowrap">
				${progress}</span>
		</div>`;
}

function selected_rows(group_rows) {
	return group_rows.filter((r) => !is_synced(r) && state.selected.has(metafield_id(r)));
}

function auto_create_fields(mapping, rows) {
	if (!rows.length) return;
	const metafields = rows.map((r) => ({
		resource: r.shopify_resource,
		namespace: r.namespace,
		key: r.key,
		definition_name: r.definition_name || "",
		shopify_type: r.shopify_type || "",
		metaobject_type: metaobject_type_of(mapping, r) || "",
	}));
	frappe
		.xcall(
			`${FIELD_METHODS}.auto_create_fields`,
			{
				shopify_account: mapping.doc.shopify_account,
				metafields: JSON.stringify(metafields),
			},
			"POST",
			{ freeze: true, freeze_message: __("Creating fields...") }
		)
		.then((result) => {
			for (const doctype of result.tables) delete locals.DocType[doctype];
			state.selected.clear();
			state.target_fields = null;
			show_created_summary(result);
			with_target_fields(() => mapping.load().then(() => render(mapping)));
		});
}

function show_created_summary({ created, skipped }) {
	const esc = frappe.utils.escape_html;
	if (created.length) {
		frappe.show_alert({
			message: __("Created and mapped {0} fields", [created.length]),
			indicator: "green",
		});
	}
	if (!skipped.length) return;
	const items = skipped.map((s) => `<li><b>${esc(s.label)}</b>: ${esc(s.reason)}</li>`);
	frappe.msgprint({
		title: __("{0} Metafields Need Manual Mapping", [skipped.length]),
		indicator: "orange",
		message: `<p>${__(
			"A field could not be created for these. Click Map on each row to finish:"
		)}</p><ul>${items.join("")}</ul>`,
	});
}

function toolbar_html(selected_count) {
	const search = frappe.utils.escape_html(state.search);
	return `
		<div class="flex align-center" style="gap: var(--margin-md); margin-bottom: var(--margin-md)">
			<input type="search" class="form-control metafield-search" style="max-width: 280px"
				placeholder="${__("Search metafields")}" value="${search}">
			<label class="small text-muted" style="margin: 0">
				<input type="checkbox" class="metafield-only-synced"
					${state.only_synced ? "checked" : ""}> ${__("Only synced")}
			</label>
			<button class="btn btn-xs btn-primary metafield-auto-create" style="margin-left: auto"
				title="${__("Create a read-only field for each selected metafield and map it")}"
				${selected_count ? "" : "disabled"}>
				${__("Auto Create Fields ({0})", [selected_count])}</button>
		</div>`;
}

function bind_toolbar(mapping, wrapper) {
	wrapper.find(".metafield-search").on(
		"input",
		frappe.utils.debounce(function () {
			state.search = $(this).val();
			render(mapping);
			const input = mapping.wrapper.find(".metafield-search");
			input.trigger("focus");
			input[0].setSelectionRange(state.search.length, state.search.length);
		}, 300)
	);
	wrapper.find(".metafield-only-synced").on("change", function () {
		state.only_synced = $(this).is(":checked");
		render(mapping);
	});
	wrapper
		.find(".metafield-fetch")
		.on("click", () => load_definitions(mapping, { update_saved: true }));
}

function list_html(items, selectable) {
	const esc = frappe.utils.escape_html;
	const all_selected = selectable.length && selectable.every((id) => state.selected.has(id));
	const select_all = selectable.length
		? `<input type="checkbox" class="metafield-select-all" title="${__("Select all")}"
			${all_selected ? "checked" : ""}>`
		: "";
	const cell = "min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap";
	const header = `
		<div class="text-muted small" style="display: grid; ${LIST_COLUMNS}; gap: var(--margin-md);
			padding: var(--padding-xs) var(--padding-md); border-bottom: 1px solid var(--border-color)">
			<div>${select_all}</div>
			<div>${__("Metafield")}</div>
			<div>${__("Shopify type")}</div>
			<div>${__("ERPNext Field")}</div>
			<div></div>
		</div>`;
	const rows = items.map((item) => {
		const target = item.target
			? `<span title="${esc(item.fieldname || "")}">${esc(item.target)}</span>`
			: `<span class="text-muted">—</span>`;
		const checkbox = item.selectable
			? `<input type="checkbox" data-select="${esc(item.id)}"
				${state.selected.has(item.id) ? "checked" : ""}>`
			: "";
		return `
			<div style="display: grid; ${LIST_COLUMNS}; gap: var(--margin-md); align-items: center;
				padding: var(--padding-sm) var(--padding-md); border-bottom: 1px solid var(--border-color)">
				<div>${checkbox}</div>
				<div style="${cell}"><b>${esc(item.title)}</b></div>
				<div class="small" style="${cell}" title="${esc(item.shopify_type)}">${esc(
			item.shopify_type
		)}</div>
				<div style="${cell}">${target}</div>
				<div class="text-right">
					<button class="btn btn-xs btn-default" data-metafield="${esc(item.id)}">
						${item.target ? __("Edit") : __("Map")}</button>
				</div>
			</div>`;
	});
	return `<div class="frappe-card" style="padding: 0; overflow: hidden">${header}${rows.join(
		""
	)}</div>`;
}

function empty_reason(mapping, group_rows, synced) {
	if (!group_rows.length && !state.definitions[mapping.doc.shopify_account]) {
		return __("Reading metafields from Shopify...");
	}
	if (!group_rows.length) return __("No metafields.");
	if (state.only_synced && !synced) return __("None synced yet.");
	return __("No match.");
}

function empty_state(message) {
	return `<div class="text-muted small" style="padding: var(--padding-md) 0">${message}</div>`;
}

function row_target_label(mapping, row) {
	if (row.copy_fields) {
		const count = copied_fieldnames(mapping, metaobject_type_of(mapping, row)).length;
		return __("{0} fields copied", [count]);
	}
	if (!row.erpnext_fieldname) return "";
	const df = (state.target_fields[row.shopify_resource] || []).find(
		(f) => f.fieldname === row.erpnext_fieldname
	);
	let label = df
		? __(df.label || df.fieldname)
		: __("{0} (field missing)", [row.erpnext_fieldname]);
	if (df && df.fieldtype === "Table") label += ` ${__("(table)")}`;
	return row.unit ? `${label} (${row.unit})` : label;
}

function copied_fieldnames(mapping, metaobject_type) {
	return (mapping.doc.metaobject_field_mapping || [])
		.filter((r) => r.metaobject_type === metaobject_type && r.erpnext_fieldname)
		.map((r) => r.erpnext_fieldname);
}

function open_metafield_dialog(mapping, row, preset = {}) {
	with_definitions(mapping, () => {
		state.target_fields = null;
		with_target_fields(() => show_metafield_dialog(mapping, row, preset));
	});
}

function show_metafield_dialog(mapping, row, preset) {
	const esc = frappe.utils.escape_html;
	const group = RESOURCES.find((g) => g.resource === row.shopify_resource);
	const metaobject_type = REFERENCE_TYPES.includes(row.shopify_type)
		? metaobject_type_of(mapping, row)
		: null;
	const metaobject = metaobject_type ? metaobject_definition(mapping, metaobject_type) : null;
	const metaobject_fields = (metaobject && metaobject.fields) || [];
	const can_copy = row.shopify_type === "metaobject_reference" && metaobject_fields.length > 0;
	const rule = field_rule(mapping, row.shopify_type);
	const in_use = fields_in_use(mapping, row);
	const targets = target_choices(mapping, row, rule, in_use);

	const dialog = new frappe.ui.Dialog({
		title: `${esc(row.definition_name || row.key)} → ${__(group.doctype)}`,
		size: metaobject_fields.length ? "large" : "small",
		fields: [
			{
				fieldtype: "HTML",
				fieldname: "intro",
				options: `<p class="text-muted">${__("Where should {0} be saved on the {1}?", [
					`<b>${esc(row.definition_name || row.key)}</b>`,
					__(group.doctype),
				])}</p>`,
			},
			...(can_copy
				? [
						{
							fieldtype: "Check",
							fieldname: "copy_fields",
							label: __("Copy each field into its own {0} field", [
								__(group.doctype),
							]),
							default:
								"copy_fields" in preset
									? preset.copy_fields
									: row.copy_fields || 0,
							onchange: () => show_columns(),
						},
				  ]
				: []),
			{
				fieldtype: "Autocomplete",
				fieldname: "erpnext_fieldname",
				label: __("Select ERPNext {0} field", [__(group.doctype)]),
				placeholder: __("Search all {0} fields", [__(group.doctype)]),
				options: targets.options,
				max_items: targets.options.length,
				default: preset.erpnext_fieldname ?? (row.erpnext_fieldname || ""),
				description: field_hint(group, targets),
				onchange: () => show_columns(),
			},
			...(rule.units.length
				? [
						{
							fieldtype: "Select",
							fieldname: "unit",
							label: __("Unit"),
							options: [
								{ value: "", label: __("As entered in Shopify") },
								...rule.units.map((unit) => ({ value: unit, label: unit })),
							],
							default: preset.unit ?? (row.unit || ""),
							description: __("Needed for number fields"),
							onchange: () => show_create_button(),
						},
				  ]
				: []),
			{ fieldtype: "HTML", fieldname: "create_field" },
			...column_dialog_fields(metaobject_fields),
		],
		primary_action_label: __("Save"),
		primary_action: (values) => (values.copy_fields ? save_copy(values) : save_field(values)),
		secondary_action_label: is_synced(row) ? __("Stop syncing") : null,
		secondary_action: is_synced(row)
			? () => {
					set_metafield_target(mapping, row, "");
					dialog.hide();
					save_and_render(mapping);
			  }
			: null,
	});

	function save_field(values) {
		const picked = targets.all.find((f) => f.fieldname === values.erpnext_fieldname);
		if (values.erpnext_fieldname && !picked) {
			frappe.msgprint(__("Pick a field from the list."));
			return;
		}
		if (picked && picked.reason) {
			frappe.msgprint(
				__("{0} can't be used: {1}.", [
					`<b>${esc(plain_label(picked, targets.all))}</b>`,
					esc(picked.reason),
				])
			);
			return;
		}
		if (picked && rule.unit_field_types.includes(picked.fieldtype) && !values.unit) {
			frappe.msgprint(
				__("Pick the unit {0} stores this measurement in.", [
					`<b>${esc(plain_label(picked, targets.all))}</b>`,
				])
			);
			return;
		}
		const filled = metaobject && filled_doctype(picked);
		if (filled) {
			const columns = dialog_columns(dialog, metaobject_fields);
			if (picked.fieldtype === "Table" && !Object.values(columns).some(Boolean)) {
				frappe.msgprint(__("Pick a column for at least one field."));
				return;
			}
			if (!link_metaobject_to_doctype(mapping, metaobject, filled, columns, row)) return;
		}
		const target = saved_row(mapping, row);
		if (metaobject_type) target.metaobject_type = metaobject_type;
		target.unit = (picked && values.unit) || "";
		set_metafield_target(mapping, target, values.erpnext_fieldname || "");
		dialog.hide();
		save_and_render(mapping);
	}

	function save_copy(values) {
		const columns = dialog_columns(dialog, metaobject_fields);
		if (!Object.values(columns).some(Boolean)) {
			frappe.msgprint(__("Pick a {0} field for at least one field.", [__(group.doctype)]));
			return;
		}
		if (!link_metaobject_to_doctype(mapping, metaobject, group.doctype, columns, row)) return;
		const target = saved_row(mapping, row);
		target.metaobject_type = metaobject_type;
		target.unit = "";
		set_metafield_target(mapping, target, "", true);
		dialog.hide();
		save_and_render(mapping);
	}

	function create_offer(copying) {
		if (copying) {
			return {
				button: __("Create fields for the skipped ones"),
				note: __("Adds a read-only {0} field for each skipped field", [__(group.doctype)]),
			};
		}
		const picked = dialog.get_value("erpnext_fieldname");
		if (picked && targets.all.some((f) => f.fieldname === picked)) return null;
		if (REFERENCE_TYPES.includes(row.shopify_type)) {
			if (!metaobject_fields.length) return null;
			return {
				button: __("Create a table for me"),
				note: __("Adds a {0} table to {1}", [esc(metaobject.name), __(group.doctype)]),
			};
		}
		const unit_type = dialog.get_value("unit") && rule.created_unit_field_type;
		return {
			button: __("Create a field for me"),
			note: __("Adds a read-only {0} field to {1}", [
				__(unit_type || rule.created_field_type),
				__(group.doctype),
			]),
		};
	}

	function show_create_button() {
		const copying = Boolean(can_copy && dialog.get_value("copy_fields"));
		const offer = create_offer(copying);
		const wrapper = dialog.get_field("create_field").$wrapper;
		dialog
			.get_field("erpnext_fieldname")
			.set_description(offer ? "" : field_hint(group, targets));
		if (!offer) {
			wrapper.empty();
			return;
		}
		const divider = copying
			? ""
			: `<div class="text-muted small" style="display: flex; align-items: center; gap: var(--margin-sm); margin-top: var(--margin-sm)">
				<span style="flex: 1; border-top: 1px solid var(--border-color)"></span>
				<span>${__("or")}</span>
				<span style="flex: 1; border-top: 1px solid var(--border-color)"></span>
			</div>`;
		wrapper.html(`
			${divider}
			<div class="text-center" style="margin: var(--margin-md) 0">
				<button class="btn btn-sm btn-primary-light">+ ${esc(offer.button)}</button>
				<div class="text-muted small" style="margin-top: var(--margin-xs)">${offer.note}</div>
			</div>`);
		wrapper.find("button").on("click", () => (copying ? create_copied() : create_target()));
	}

	function reopen(field_preset) {
		dialog.hide();
		open_metafield_dialog(mapping, row, field_preset);
	}

	function create_target() {
		const unit = dialog.get_value("unit") || "";
		const args = metaobject_type
			? { method: "create_metaobject_table", metaobject_type: metaobject_type }
			: { method: "create_metafield_field", shopify_type: row.shopify_type, unit: unit };
		const { method, ...params } = args;
		frappe
			.xcall(
				`${FIELD_METHODS}.${method}`,
				{
					resource: row.shopify_resource,
					namespace: row.namespace,
					key: row.key,
					label: row.definition_name || row.key,
					shopify_account: mapping.doc.shopify_account,
					...params,
				},
				"POST",
				{ freeze: true, freeze_message: __("Adding the field...") }
			)
			.then((field) => {
				if (field.fieldtype === "Table") delete locals.DocType[field.options];
				show_field_ready(field.label);
				reopen({ erpnext_fieldname: field.fieldname, unit: unit, columns: field.columns });
			});
	}

	function create_copied() {
		const columns = dialog_columns(dialog, metaobject_fields);
		const skipped = metaobject_fields.filter((f) => !columns[f.key]).map((f) => f.key);
		if (!skipped.length) {
			frappe.msgprint(
				__("Every field of {0} already has a {1} field.", [
					esc(metaobject.name),
					__(group.doctype),
				])
			);
			return;
		}
		frappe
			.xcall(
				`${FIELD_METHODS}.create_copied_fields`,
				{
					shopify_account: mapping.doc.shopify_account,
					resource: row.shopify_resource,
					metaobject_type: metaobject_type,
					field_keys: JSON.stringify(skipped),
				},
				"POST",
				{ freeze: true, freeze_message: __("Adding the fields...") }
			)
			.then((created) => {
				show_field_ready(Object.keys(created).length);
				reopen({ copy_fields: 1, columns: { ...columns, ...created } });
			});
	}

	function show_field_ready(what) {
		frappe.show_alert({
			message:
				typeof what === "number"
					? __("{0} fields are ready on {1}. Press Save to sync into them.", [
							what,
							__(group.doctype),
					  ])
					: __("{0} is ready on {1}. Press Save to sync into it.", [
							esc(what),
							__(group.doctype),
					  ]),
			indicator: "green",
		});
	}

	function show_columns() {
		const copying = Boolean(can_copy && dialog.get_value("copy_fields"));
		dialog.set_df_property("erpnext_fieldname", "hidden", copying ? 1 : 0);
		show_create_button();
		if (!metaobject_fields.length) return;

		const df = copying
			? null
			: targets.usable.find((f) => f.fieldname === dialog.get_value("erpnext_fieldname"));
		const doctype = copying ? group.doctype : filled_doctype(df);
		toggle_columns(dialog, Boolean(doctype));
		if (!doctype) return;

		const note = columns_note(copying, df, metaobject.name, doctype);
		dialog
			.get_field("columns_note")
			.$wrapper.html(note ? `<p class="text-muted small">${note}</p>` : "");
		if (copying) {
			const candidates = (state.target_fields[row.shopify_resource] || []).filter(
				(f) => !f.problem && !in_use[f.fieldname]
			);
			fill_column_fields(
				mapping,
				dialog,
				metaobject,
				doctype,
				candidates,
				preset.columns,
				true
			);
		} else {
			frappe.model.with_doctype(doctype, () => {
				const candidates = frappe
					.get_meta(doctype)
					.fields.filter((f) => f.fieldname !== "amended_from");
				fill_column_fields(
					mapping,
					dialog,
					metaobject,
					doctype,
					candidates,
					preset.columns
				);
			});
		}
	}

	dialog.show();
	show_columns();
}

function field_hint(group, targets) {
	const esc = frappe.utils.escape_html;
	const customize = `<a href="#" class="open-customize-form" data-doctype="${esc(
		group.doctype
	)}">${__("Add it in Customize Form")}</a>`;
	if (!targets.usable.length) {
		return `<span class="text-warning">${__("No {0} field can hold this yet.", [
			__(group.doctype),
		])}</span> ${customize}`;
	}
	return __("Not listed? {0}", [customize]);
}

function columns_note(copying, df, metaobject_name, doctype) {
	const name = frappe.utils.escape_html(metaobject_name);
	if (copying) {
		return __("Match each Shopify field to a {0} field", [__(doctype)]);
	}
	if (df.fieldtype === "Table") return "";
	return __("Each {0} becomes a {1} record. Also copy its fields (optional)", [
		name,
		__(doctype),
	]);
}

function fields_in_use(mapping, row) {
	const doctype = resource_doctype(row.shopify_resource);
	const used = {};
	for (const other of mapping.doc.metafield_mapping || []) {
		if (other === row || resource_doctype(other.shopify_resource) !== doctype) continue;
		const name = other.definition_name || other.key;
		if (other.erpnext_fieldname) used[other.erpnext_fieldname] = name;
		if (other.copy_fields) {
			for (const fieldname of copied_fieldnames(
				mapping,
				metaobject_type_of(mapping, other)
			)) {
				used[fieldname] = name;
			}
		}
	}
	return used;
}

function target_choices(mapping, row, rule, in_use) {
	const by_label = (a, b) =>
		__(a.label || a.fieldname).localeCompare(__(b.label || b.fieldname));
	const table_only = TABLE_ONLY_TYPES.includes(row.shopify_type);
	const fields = (state.target_fields[row.shopify_resource] || []).filter(
		(f) => !table_only || f.fieldtype === "Table"
	);
	const all = fields.map((f) => {
		let reason = f.problem;
		if (!reason && in_use[f.fieldname]) reason = __("used by {0}", [in_use[f.fieldname]]);
		if (!reason && !rule.field_types.includes(f.fieldtype)) {
			reason = __("can't hold {0}", [type_label(mapping, row)]);
		}
		return { ...f, reason };
	});
	const usable = all.filter((f) => !f.reason).sort(by_label);
	const unusable = all.filter((f) => f.reason).sort(by_label);
	const options = [...usable, ...unusable].map((f) => ({
		value: f.fieldname,
		label: plain_label(f, all),
		description: f.reason ? __("Can't use: {0}", [f.reason]) : field_kind(f),
	}));
	return { usable, all, options };
}

function field_label(f, siblings) {
	const label = __(f.label || f.fieldname);
	return siblings.some((o) => o !== f && o.label === f.label)
		? `${label} (${f.fieldname})`
		: label;
}

function plain_label(f, siblings) {
	return field_label(f, siblings).replace(/[<>]/g, "");
}

function field_kind(f) {
	if (f.fieldtype === "Table") return __("Table of {0}", [f.options]);
	if (f.fieldtype === "Link") return __("Link to {0}", [f.options]);
	return __(f.fieldtype);
}

function type_label(mapping, row) {
	const type = row.shopify_type || "";
	const is_list = type.startsWith("list.");
	if (REFERENCE_TYPES.includes(type)) {
		const metaobject = metaobject_definition(mapping, metaobject_type_of(mapping, row));
		const name = metaobject ? metaobject.name : __("metaobject");
		return is_list ? __("List of {0}", [name]) : __("{0} entry", [name]);
	}
	const base = type.replace(/^list\./, "");
	const label = SHOPIFY_TYPE_LABELS[base] || base || __("unknown type");
	return is_list ? __("List of {0}", [label]) : label;
}

function filled_doctype(df) {
	return df && ["Table", "Link"].includes(df.fieldtype) ? df.options : null;
}

$(document).on("click", ".open-customize-form", function (e) {
	e.preventDefault();
	frappe.route_options = { doc_type: $(this).attr("data-doctype") };
	frappe.set_route("Form", "Customize Form");
});

function column_dialog_fields(metaobject_fields) {
	if (!metaobject_fields.length) return [];
	return [
		{
			fieldtype: "Section Break",
			fieldname: "columns_section",
			hidden: 1,
		},
		{ fieldtype: "HTML", fieldname: "columns_note" },
		{ fieldtype: "HTML", fieldname: "columns_table" },
	];
}

function toggle_columns(dialog, show) {
	dialog.set_df_property("columns_section", "hidden", show ? 0 : 1);
}

function dialog_columns(dialog, metaobject_fields) {
	const picked = {};
	dialog
		.get_field("columns_table")
		.$wrapper.find("select[data-field-key]")
		.each(function () {
			picked[$(this).attr("data-field-key")] = $(this).val() || "";
		});
	const columns = {};
	for (const field of metaobject_fields) columns[field.key] = picked[field.key] || "";
	return columns;
}

function fill_column_fields(
	mapping,
	dialog,
	metaobject,
	doctype,
	candidates,
	preset_columns,
	always_open = false
) {
	const esc = frappe.utils.escape_html;
	const linked = current_links(mapping, metaobject.type, doctype);
	const rows = metaobject.fields.map((field) => {
		const fits = field_rule(mapping, field.type).metaobject_field_types;
		const fields = candidates.filter((f) => fits.includes(f.fieldtype));
		const saved = (linked || {})[field.key] || "";
		const keep_saved = linked && (!saved || fields.some((f) => f.fieldname === saved));
		const preset = (preset_columns || {})[field.key];
		let selected = keep_saved ? saved : guess_column(field, fields);
		if (preset && fields.some((f) => f.fieldname === preset)) selected = preset;
		const options = [{ fieldname: "", label: __("Skip") }, ...fields].map((f) => {
			const label = f.fieldname ? field_label(f, fields) : f.label;
			const is_selected = f.fieldname === selected ? "selected" : "";
			return `<option value="${esc(f.fieldname)}" ${is_selected}>${esc(label)}</option>`;
		});
		return `
			<tr>
				<td style="vertical-align: middle" title="${esc(field.key)}">${esc(field.name || field.key)}</td>
				<td class="text-muted small" style="vertical-align: middle">${esc(
					type_label(mapping, { shopify_type: field.type })
				)}</td>
				<td><select class="form-control input-xs" data-field-key="${esc(field.key)}">
					${options.join("")}</select></td>
			</tr>`;
	});
	const wrapper = dialog.get_field("columns_table").$wrapper;
	const open = always_open || wrapper.find("details").prop("open");
	wrapper.html(`
		<details ${open ? "open" : ""}>
		<summary class="bold" style="cursor: pointer">${__("Columns")}</summary>
		<table class="table table-bordered" style="margin: var(--margin-sm) 0 var(--margin-xs)">
			<thead class="text-muted small">
				<tr>
					<th style="width: 35%">${__("Shopify field")}</th>
					<th style="width: 20%">${__("Type")}</th>
					<th>${__("{0} field", [__(doctype)])}</th>
				</tr>
			</thead>
			<tbody>${rows.join("")}</tbody>
		</table>
		</details>`);
}

function guess_column(field, fields) {
	const label = (field.name || "").toLowerCase();
	const match =
		fields.find((f) => f.fieldname === field.key || f.fieldname === `custom_${field.key}`) ||
		fields.find((f) => (f.label || "").toLowerCase() === label);
	return match ? match.fieldname : "";
}

function current_links(mapping, metaobject_type, doctype) {
	const link = metaobject_row(mapping, metaobject_type);
	if (!link || link.erpnext_doctype !== doctype) return null;
	const links = {};
	for (const row of mapping.doc.metaobject_field_mapping || []) {
		if (row.metaobject_type === metaobject_type)
			links[row.field_key] = row.erpnext_fieldname || "";
	}
	return links;
}

function link_metaobject_to_doctype(mapping, metaobject, doctype, columns, row) {
	let link = metaobject_row(mapping, metaobject.type);
	const current = link && link.erpnext_doctype;
	if (current && current !== doctype) {
		const in_use = (mapping.doc.metafield_mapping || []).some(
			(r) =>
				r !== row &&
				metaobject_type_of(mapping, r) === metaobject.type &&
				fills(r, current)
		);
		if (in_use) {
			frappe.msgprint(
				__("{0} already fills {1}. A metaobject can fill one DocType; stop that first.", [
					frappe.utils.escape_html(metaobject.name),
					frappe.utils.escape_html(current),
				])
			);
			return false;
		}
	}
	if (!link) {
		link = mapping.add_child("metaobject_mapping", {
			definition_name: metaobject.name,
			metaobject_type: metaobject.type,
		});
	}
	link.erpnext_doctype = doctype;
	set_field_links(mapping, metaobject, columns);
	return true;
}

function fills(metafield_row, doctype) {
	if (!REFERENCE_TYPES.includes(metafield_row.shopify_type)) return false;
	if (metafield_row.copy_fields) {
		return resource_doctype(metafield_row.shopify_resource) === doctype;
	}
	if (!metafield_row.erpnext_fieldname) return false;
	const df = (state.target_fields[metafield_row.shopify_resource] || []).find(
		(f) => f.fieldname === metafield_row.erpnext_fieldname
	);
	return filled_doctype(df) === doctype;
}

function set_metafield_target(mapping, row, fieldname, copy_fields = false) {
	const was_synced = is_synced(row);
	row.erpnext_fieldname = fieldname;
	row.copy_fields = copy_fields ? 1 : 0;
	if (!was_synced || !REFERENCE_TYPES.includes(row.shopify_type)) return;

	const type = metaobject_type_of(mapping, row);
	const link = type && metaobject_row(mapping, type);
	const doctype = link && link.erpnext_doctype;
	if (!doctype) return;
	const still_used = (mapping.doc.metafield_mapping || []).some(
		(r) => metaobject_type_of(mapping, r) === type && fills(r, doctype)
	);
	if (!still_used) {
		link.erpnext_doctype = "";
		remove_field_links(mapping, type);
	}
}

function add_field_link(mapping, metaobject, field, erpnext_fieldname) {
	mapping.add_child("metaobject_field_mapping", {
		metaobject_name: metaobject.name,
		metaobject_type: metaobject.type,
		field_name: field.name,
		field_key: field.key,
		field_type: field.type,
		erpnext_fieldname: erpnext_fieldname,
	});
}

function set_field_links(mapping, metaobject, columns) {
	remove_field_links(mapping, metaobject.type);
	for (const field of metaobject.fields || []) {
		if (columns[field.key]) add_field_link(mapping, metaobject, field, columns[field.key]);
	}
}

function remove_field_links(mapping, metaobject_type) {
	mapping.doc.metaobject_field_mapping = (mapping.doc.metaobject_field_mapping || []).filter(
		(r) => r.metaobject_type !== metaobject_type
	);
	mapping.doc.metaobject_field_mapping.forEach((r, i) => (r.idx = i + 1));
}

function save_and_render(mapping) {
	mapping.save().then(
		() => render(mapping),
		() => render(mapping)
	);
}
