import frappe
from frappe.query_builder import DocType
from frappe.query_builder.functions import IfNull

from shopify_integration.shopify.constants import ACCOUNT_DOCTYPE, ORDER_ACCOUNT_FIELD, ORDER_ID_FIELD


def execute():
	"""Record the store on existing Shopify Sales Orders.

	Only a site with a single Shopify Account can tell this for certain; with
	several, older orders stay blank and the per-store metafield refresh skips them.
	The custom fields are created first: otherwise only saving an account creates them."""
	from shopify_integration.shopify.doctype.shopify_account.shopify_account import setup_custom_fields

	if frappe.db.exists(ACCOUNT_DOCTYPE, {"enable_shopify": 1}):
		setup_custom_fields()

	accounts = frappe.get_all(ACCOUNT_DOCTYPE, pluck="name", limit=2)
	if len(accounts) != 1 or not frappe.db.has_column("Sales Order", ORDER_ACCOUNT_FIELD):
		return

	sales_order = DocType("Sales Order")
	frappe.qb.update(sales_order).set(sales_order[ORDER_ACCOUNT_FIELD], accounts[0]).where(
		(IfNull(sales_order[ORDER_ID_FIELD], "") != "") & (IfNull(sales_order[ORDER_ACCOUNT_FIELD], "") == "")
	).run()
