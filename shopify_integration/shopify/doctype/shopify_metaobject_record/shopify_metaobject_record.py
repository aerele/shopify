# Copyright (c) 2026, Frappe and Contributors
# See LICENSE

from frappe.model.document import Document


class ShopifyMetaobjectRecord(Document):
	"""The ERPNext record a store's metaobject entry is synced into. The entry is found again
	by its Shopify id, which never changes, so a renamed entry renames its record."""

	def autoname(self):
		self.name = f"{self.shopify_account}::{self.metaobject_id}"
