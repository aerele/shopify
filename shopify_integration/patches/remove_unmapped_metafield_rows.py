import frappe
from frappe.query_builder import DocType
from frappe.query_builder.functions import IfNull

from shopify_integration.shopify.constants import SYNC_DOCTYPE


def execute():
	"""The mapping page stored a row per Shopify definition; only mapped rows are kept now."""
	metafield = DocType("Shopify Metafield Mapping")
	frappe.qb.from_(metafield).delete().where(
		(metafield.parenttype == SYNC_DOCTYPE)
		& (IfNull(metafield.erpnext_fieldname, "") == "")
		& (IfNull(metafield.copy_fields, 0) == 0)
	).run()

	metaobject = DocType("Shopify Metaobject Mapping")
	frappe.qb.from_(metaobject).delete().where(
		(metaobject.parenttype == SYNC_DOCTYPE) & (IfNull(metaobject.erpnext_doctype, "") == "")
	).run()

	field = DocType("Shopify Metaobject Field Mapping")
	frappe.qb.from_(field).delete().where(
		(field.parenttype == SYNC_DOCTYPE) & (IfNull(field.erpnext_fieldname, "") == "")
	).run()
