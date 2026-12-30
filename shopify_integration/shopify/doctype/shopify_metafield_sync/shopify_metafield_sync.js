// Copyright (c) 2026, Frappe and contributors
// For license information, please see LICENSE

frappe.ui.form.on("Shopify Metafield Sync", {
	refresh(frm) {
		if (frm.doc.shopify_account) {
			frappe.set_route("Form", "Shopify Account", frm.doc.shopify_account);
		}
	},
});
