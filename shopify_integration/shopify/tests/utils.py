import json
import os
import sys
from unittest.mock import patch

import frappe
import shopify
from erpnext import get_default_cost_center
from erpnext.accounts.doctype.account.test_account import create_account
from erpnext.stock.doctype.warehouse.test_warehouse import create_warehouse
from frappe.tests import IntegrationTestCase
from pyactiveresource.activeresource import ActiveResource
from pyactiveresource.testing import http_fake

from shopify_integration.shopify.constants import ACCOUNT_DOCTYPE, API_VERSION, SYNC_DOCTYPE

TEST_SHOPIFY_URL = "frappetest.myshopify.com"


def save_metafield_sync(
	shopify_account: str, metafield_rows=(), metaobject_rows=(), metaobject_field_rows=()
):
	"""Replace a store's metafield / metaobject / metaobject field mapping rows.
	Webhook registration is patched out (it calls Shopify): every missing topic is taken as added."""
	if frappe.db.exists(SYNC_DOCTYPE, shopify_account):
		sync = frappe.get_doc(SYNC_DOCTYPE, shopify_account)
	else:
		sync = frappe.new_doc(SYNC_DOCTYPE)
		sync.shopify_account = shopify_account

	sync.metafield_mapping = []
	sync.metaobject_mapping = []
	sync.metaobject_field_mapping = []
	for table, rows in (("metafield_mapping", metafield_rows), ("metaobject_mapping", metaobject_rows)):
		for row in rows:
			sync.append(table, row)
	for row in metaobject_field_rows:
		sync.append("metaobject_field_mapping", row)

	with (
		patch(
			"shopify_integration.shopify.doctype.shopify_account.shopify_account.ShopifyAccount.add_webhooks",
			lambda self, topics, filters=None: topics,
		),
		patch(
			"shopify_integration.shopify.doctype.shopify_account.shopify_account.ShopifyAccount.update_webhook_filters",
			lambda self, filters: [],
		),
	):
		sync.save(ignore_permissions=True)
	return sync


# Following code is adapted from Shopify python api under MIT license with minor changes.

# Copyright (c) 2011 "JadedPixel inc."

# Permission is hereby granted, free of charge, to any person obtaining
# a copy of this software and associated documentation files (the
# "Software"), to deal in the Software without restriction, including
# without limitation the rights to use, copy, modify, merge, publish,
# distribute, sublicense, and/or sell copies of the Software, and to
# permit persons to whom the Software is furnished to do so, subject to
# the following conditions:

# The above copyright notice and this permission notice shall be
# included in all copies or substantial portions of the Software.

# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
# EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
# LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
# OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
# WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.


class TestCase(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		# Call parent first to auto-generate standard test records like _Test Company
		super().setUpClass()

		cls.ensure_test_fixtures()

		# Now setup a Shopify Account with test data, as the only enabled account
		with patch(
			"shopify_integration.shopify.doctype.shopify_account.shopify_account.ShopifyAccount._handle_webhooks"
		):
			for account in frappe.get_all(
				ACCOUNT_DOCTYPE, {"enable_shopify": 1, "name": ("!=", TEST_SHOPIFY_URL)}
			):
				frappe.db.set_value(ACCOUNT_DOCTYPE, account.name, "enable_shopify", 0)

			if frappe.db.exists(ACCOUNT_DOCTYPE, TEST_SHOPIFY_URL):
				setting = frappe.get_doc(ACCOUNT_DOCTYPE, TEST_SHOPIFY_URL)
			else:
				setting = frappe.new_doc(ACCOUNT_DOCTYPE)

			setting.update(
				{
					"enable_shopify": 1,
					"shopify_url": TEST_SHOPIFY_URL,
					"password": "supersecret",
					"shared_secret": "supersecret",
					"default_customer": "_Test Customer",
					"customer_group": "_Test Customer Group 1",
					"company": "_Test Company",
					"cost_center": get_default_cost_center("_Test Company"),
					"cash_bank_account": "_Test Bank - _TC",
					"price_list": "_Test Price List",
					"warehouse": "_Test Warehouse - _TC",
					"sales_order_series": "SAL-ORD-.YYYY.-",
					"sync_delivery_note": 1,
					"delivery_note_series": "MAT-DN-.YYYY.-",
					"sync_sales_invoice": 1,
					"sales_invoice_series": "SINV-.YY.-",
					"upload_erpnext_items": 1,
					"update_shopify_item_on_update": 1,
					"update_erpnext_stock_levels_to_shopify": 1,
					"is_old_data_migrated": 1,
					"shopify_warehouse_mapping": [
						{
							"shopify_location_id": "62279942297",
							"shopify_location_name": "WH 1",
							"erpnext_warehouse": "_Test Warehouse 1 - _TC",
						},
						{
							"shopify_location_id": "61724295321",
							"shopify_location_name": "WH 2",
							"erpnext_warehouse": "_Test Warehouse 2 - _TC",
						},
					],
				}
			).save(ignore_permissions=True)
			cls.shopify_account = setting.name

	@classmethod
	def ensure_test_fixtures(cls):
		company = "_Test Company"

		if not frappe.db.exists("Customer Group", "_Test Customer Group 1"):
			frappe.get_doc(
				{"doctype": "Customer Group", "customer_group_name": "_Test Customer Group 1"}
			).insert(ignore_permissions=True)

		if not frappe.db.exists("Customer", "_Test Customer"):
			frappe.get_doc(
				{
					"doctype": "Customer",
					"customer_name": "_Test Customer",
					"customer_type": "Individual",
					"customer_group": "_Test Customer Group 1",
				}
			).insert(ignore_permissions=True)

		if not frappe.db.exists("Price List", "_Test Price List"):
			frappe.get_doc(
				{
					"doctype": "Price List",
					"price_list_name": "_Test Price List",
					"currency": "INR",
					"selling": 1,
				}
			).insert(ignore_permissions=True)

		create_account(
			account_name="_Test Bank",
			account_type="Bank",
			company=company,
			parent_account="Bank Accounts - _TC",
		)

		if not frappe.db.exists("Warehouse", "_Test Warehouse Group - _TC"):
			frappe.get_doc(
				{
					"doctype": "Warehouse",
					"warehouse_name": "_Test Warehouse Group",
					"company": company,
					"is_group": 1,
					"parent_warehouse": "All Warehouses - _TC",
				}
			).insert(ignore_permissions=True)

		create_warehouse("_Test Warehouse", company=company)
		create_warehouse("_Test Warehouse 1", company=company)
		create_warehouse("_Test Warehouse 2", company=company)

		frappe.db.set_default("company", company)
		frappe.db.set_default("default_warehouse", "_Test Warehouse - _TC")

	def setUp(self):
		ActiveResource.site = None
		ActiveResource.headers = None

		shopify.ShopifyResource.clear_session()
		shopify.ShopifyResource.site = f"https://frappetest.myshopify.com/admin/api/{API_VERSION}"
		shopify.ShopifyResource.password = None
		shopify.ShopifyResource.user = None

		http_fake.initialize()
		self.http = http_fake.TestHandler
		self.http.set_response(Exception("Bad request"))
		self.http.site = "https://frappetest.myshopify.com"

	def load_fixture(self, name, format="json"):
		with open(os.path.dirname(__file__) + f"/data/{name}.{format}", "rb") as f:
			return f.read()

	def fake_graphql(self, response, **kwargs):
		"""Register a fake response for the single Shopify GraphQL endpoint.

		Unlike REST (one URL per resource), every GraphQL call goes to the
		same URL/method, so only one response can be queued at a time - call
		this again immediately before each subsequent GraphQL-triggering
		action within a test, in the order those calls will actually happen.

		`response` may be a fixture name (its content is loaded from
		`data/<name>.json`) or a dict/JSON string to use as the response
		body directly - either way, the fake is always registered against
		the graphql.json endpoint, not a URL derived from `response`.
		"""
		headers = {"Accept": "application/json", "Content-Type": "application/json"}
		headers.update(kwargs.pop("headers", {}))

		if isinstance(response, dict):
			body = json.dumps(response)
		elif "body" in kwargs:
			body = kwargs.pop("body")
		else:
			body = self.load_fixture(response)

		self.fake("graphql", body=body, method="POST", headers=headers, **kwargs)

	def fake(self, endpoint, **kwargs):
		body = kwargs.pop("body", None) or self.load_fixture(endpoint)
		method = kwargs.pop("method", "GET")
		prefix = kwargs.pop("prefix", f"/admin/api/{API_VERSION}")

		if "extension" in kwargs and not kwargs["extension"]:
			extension = ""
		else:
			extension = ".{}".format(kwargs.pop("extension", "json"))

		url = f"https://frappetest.myshopify.com{prefix}/{endpoint}{extension}"
		try:
			url = kwargs["url"]
		except KeyError:
			pass

		headers = {}
		if kwargs.pop("has_user_agent", True):
			userAgent = "ShopifyPythonAPI/{} Python/{}".format(shopify.VERSION, sys.version.split(" ", 1)[0])
			headers["User-agent"] = userAgent

		try:
			headers.update(kwargs["headers"])
		except KeyError:
			pass

		code = kwargs.pop("code", 200)

		self.http.respond_to(
			method,
			url,
			headers,
			body=body,
			code=code,
			response_headers=kwargs.pop("response_headers", None),
		)
