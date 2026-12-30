# Copyright (c) 2026, Frappe and Contributors
# See LICENSE

import json
from unittest.mock import patch

import frappe

from shopify_integration.shopify.constants import ACCOUNT_DOCTYPE, METAOBJECT_RECORD_DOCTYPE, SYNC_DOCTYPE
from shopify_integration.shopify.metafields import (
	_mapped_field_values,
	_write_field_values,
	apply_metafields,
	fetch_metafields,
	get_all_target_fields,
	get_metafield_mappings,
	sync_metafields_to_doc,
)

from .utils import TEST_SHOPIFY_URL, TestCase, save_metafield_sync

META_ROW_DOCTYPE = "Test Shopify Metaobject Row"

PRODUCT_METAFIELDS = [
	{"namespace": "custom", "key": "fabric", "value": "100% Cotton"},
	{"namespace": "custom", "key": "care_instructions", "value": "Machine wash cold"},
]


def set_metafield_mappings(rows, shopify_account=TEST_SHOPIFY_URL):
	metafield_rows = [r for r in rows if "metaobject_type" not in r]
	metaobject_rows = [r for r in rows if "metaobject_type" in r]
	return save_metafield_sync(shopify_account, metafield_rows, metaobject_rows)


def metaobjects_response(*entries):
	return {"data": {"nodes": list(entries)}}


class TestMetafields(TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# the target fields must exist as real custom fields now that nothing
		# creates them; DDL in setUpClass only, never mid-test
		from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

		if not frappe.db.exists("DocType", META_ROW_DOCTYPE):
			frappe.get_doc(
				{
					"doctype": "DocType",
					"name": META_ROW_DOCTYPE,
					"module": "Shopify",
					"custom": 1,
					"istable": 1,
					"fields": [
						{"fieldname": "field1", "label": "Field 1", "fieldtype": "Data"},
						{"fieldname": "field2", "label": "Field 2", "fieldtype": "Int"},
					],
				}
			).insert(ignore_permissions=True)

		create_custom_fields(
			{
				"Item": [
					{"fieldname": "custom_shopify_fabric", "label": "Fabric", "fieldtype": "Data"},
					{"fieldname": "custom_shopify_care", "label": "Care", "fieldtype": "Data"},
					{"fieldname": "custom_shopify_color", "label": "Color", "fieldtype": "Data"},
					{"fieldname": "custom_shopify_colors", "label": "Colors", "fieldtype": "Data"},
					{"fieldname": "custom_shopify_warranty", "label": "Warranty", "fieldtype": "Data"},
					{"fieldname": "custom_shopify_number", "label": "Number", "fieldtype": "Int"},
					{"fieldname": "custom_shopify_length", "label": "Length", "fieldtype": "Float"},
				],
				"Customer": [
					{
						"fieldname": "custom_shopify_loyalty_tier",
						"label": "Loyalty Tier",
						"fieldtype": "Data",
					},
					{
						"fieldname": "custom_shopify_meta_rows",
						"label": "Meta Rows",
						"fieldtype": "Table",
						"options": META_ROW_DOCTYPE,
					},
				],
				"Sales Order": [
					{"fieldname": "custom_shopify_gift_note", "label": "Gift Note", "fieldtype": "Data"},
					{"fieldname": "custom_shopify_courier", "label": "Courier", "fieldtype": "Data"},
					{"fieldname": "custom_shopify_tracking", "label": "Tracking", "fieldtype": "Data"},
				],
			}
		)

	def test_mappings_are_filtered_by_resource(self):
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "fabric",
					"erpnext_fieldname": "custom_shopify_fabric",
				},
				{
					"shopify_resource": "Order",
					"namespace": "custom",
					"key": "gift_note",
					"erpnext_fieldname": "custom_shopify_gift_note",
				},
			]
		)

		product_mappings = get_metafield_mappings("Product", TEST_SHOPIFY_URL)
		self.assertEqual(len(product_mappings), 1)
		self.assertEqual(product_mappings[0]["key"], "fabric")

		customer_mappings = get_metafield_mappings("Customer", TEST_SHOPIFY_URL)
		self.assertEqual(customer_mappings, [])

	def test_rows_without_a_target_are_ignored(self):
		"""Fetch lists every definition; only rows given an ERPNext field / DocType sync."""
		from shopify_integration.shopify.metafields import get_metaobject_doctypes

		set_metafield_mappings(
			[
				{"shopify_resource": "Product", "namespace": "custom", "key": "fabric"},
				{"metaobject_type": "test_color"},
			]
		)
		self.assertEqual(get_metafield_mappings("Product", TEST_SHOPIFY_URL), [])
		self.assertEqual(get_metaobject_doctypes(TEST_SHOPIFY_URL), {})

	def test_only_mapped_rows_are_stored(self):
		"""The page lists unmapped definitions from Shopify; saving keeps only mappings."""
		sync = save_metafield_sync(
			TEST_SHOPIFY_URL,
			metafield_rows=[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "fabric",
					"erpnext_fieldname": "custom_shopify_fabric",
				},
				{"shopify_resource": "Product", "namespace": "custom", "key": "care_instructions"},
			],
			metaobject_rows=[
				{"metaobject_type": "test_row", "erpnext_doctype": META_ROW_DOCTYPE},
				{"metaobject_type": "test_color"},
			],
			metaobject_field_rows=[
				{"metaobject_type": "test_row", "field_key": "field1", "erpnext_fieldname": "field1"},
				{"metaobject_type": "test_row", "field_key": "field2"},
				{"metaobject_type": "test_color", "field_key": "hex", "erpnext_fieldname": "field1"},
			],
		)
		sync.reload()

		self.assertEqual([row.key for row in sync.metafield_mapping], ["fabric"])
		self.assertEqual([row.metaobject_type for row in sync.metaobject_mapping], ["test_row"])
		self.assertEqual(
			[(row.metaobject_type, row.field_key, row.idx) for row in sync.metaobject_field_mapping],
			[("test_row", "field1", 1)],
		)

	def test_get_metafield_refresh_topics(self):
		from shopify_integration.shopify.metafields import get_metafield_refresh_topics

		rows = [
			frappe._dict(shopify_resource="Order"),
			frappe._dict(shopify_resource="Order"),
			frappe._dict(shopify_resource="Product"),
			frappe._dict(shopify_resource="Metaobject"),
			frappe._dict(shopify_resource="Unknown"),
		]
		self.assertEqual(
			sorted(get_metafield_refresh_topics(rows)),
			[
				"METAOBJECTS_CREATE",
				"METAOBJECTS_DELETE",
				"METAOBJECTS_UPDATE",
				"ORDERS_UPDATED",
				"PRODUCTS_UPDATE",
			],
		)
		self.assertEqual(get_metafield_refresh_topics([]), [])

	def test_get_all_target_fields(self):
		fields = get_all_target_fields()
		self.assertEqual(sorted(fields), ["Customer", "Order", "Product", "Variant"])
		product_fields = [f["fieldname"] for f in fields["Product"]]
		self.assertIn("item_code", product_fields)
		self.assertIn("custom_shopify_fabric", product_fields)

	def test_metaobject_mapping_validation(self):
		from shopify_integration.shopify.metafields import get_metaobject_doctypes

		set_metafield_mappings(
			[
				{
					"metaobject_type": "test_color",
					"erpnext_doctype": "Item Group",
				}
			]
		)
		self.assertEqual(get_metaobject_doctypes(TEST_SHOPIFY_URL), {"test_color": "Item Group"})

		with self.assertRaises(frappe.ValidationError):
			set_metafield_mappings(
				[
					{
						"metaobject_type": "test_color",
						"erpnext_doctype": "Not A Doctype",
					}
				]
			)

	def _map_test_color_metaobject(self):
		set_metafield_mappings(
			[
				{
					"metaobject_type": "test_color",
					"erpnext_doctype": "Item Group",
				}
			]
		)
		self.addCleanup(
			lambda: frappe.db.delete("Item Group", {"item_group_name": ["like", "Test Color #%"]})
		)
		self.addCleanup(
			lambda: frappe.db.delete(METAOBJECT_RECORD_DOCTYPE, {"reference_doctype": "Item Group"})
		)

	def test_sync_metaobject_entries_creates_documents(self):
		from shopify_integration.shopify import metafields as mf
		from shopify_integration.shopify.metafields import sync_metaobject_entries

		self._map_test_color_metaobject()

		def page(names, has_next=False, cursor=None):
			return {
				"data": {
					"metaobjects": {
						"nodes": [
							{"id": f"gid://shopify/Metaobject/{name[-3:]}", "displayName": name}
							for name in names
						],
						"pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
					}
				}
			}

		responses = iter(
			[page(["Test Color #AAA", "Test Color #BBB"], True, "c1"), page(["Test Color #CCC"])]
		)

		class FakeGraphQL:
			def execute(self, query, variables=None):
				return json.dumps(next(responses))

		with patch.object(mf, "GraphQL", FakeGraphQL):
			created = sync_metaobject_entries()

		self.assertEqual(
			sorted(created),
			[
				"Item Group::Test Color #AAA",
				"Item Group::Test Color #BBB",
				"Item Group::Test Color #CCC",
			],
		)
		for name in ("Test Color #AAA", "Test Color #BBB", "Test Color #CCC"):
			self.assertTrue(frappe.db.exists("Item Group", name))

		# a second run must not duplicate anything
		responses = iter([page(["Test Color #AAA", "Test Color #BBB", "Test Color #CCC"])])
		with patch.object(mf, "GraphQL", FakeGraphQL):
			self.assertEqual(sync_metaobject_entries(), [])

	def test_handle_metaobject_saved_upserts_entry(self):
		"""Shopify's webhook payload carries the entry id; the entry itself is read back."""
		from shopify_integration.shopify import metafields as mf
		from shopify_integration.shopify.metafields import handle_metaobject_saved

		self._map_test_color_metaobject()
		entry = metaobjects_response(
			{"id": "gid://shopify/Metaobject/1", "type": "test_color", "displayName": "Test Color #WEBHOOK"}
		)

		class FakeGraphQL:
			calls = 0

			def execute(self, query, variables=None):
				FakeGraphQL.calls += 1
				return json.dumps(entry)

		payload = {"id": "gid://shopify/Metaobject/1", "type": "test_color"}
		with patch.object(mf, "GraphQL", FakeGraphQL):
			handle_metaobject_saved(payload)
			self.assertTrue(frappe.db.exists("Item Group", "Test Color #WEBHOOK"))

			# unmapped types are ignored without asking Shopify; redeliveries change nothing
			handle_metaobject_saved({"id": "gid://shopify/Metaobject/2", "type": "other"})
			self.assertEqual(FakeGraphQL.calls, 1)
			handle_metaobject_saved(payload)
		self.assertEqual(frappe.db.count("Item Group", {"name": "Test Color #WEBHOOK"}), 1)

	def _save_test_color(self, number: int, name: str, shopify_account: str = TEST_SHOPIFY_URL) -> None:
		"""Shopify saved test_color entry `number`, now named `name`."""
		from shopify_integration.shopify import metafields as mf

		gid = f"gid://shopify/Metaobject/{number}"
		self.fake_graphql(metaobjects_response({"id": gid, "type": "test_color", "displayName": name}))
		mf._apply_saved_metaobject({"id": gid, "type": "test_color"}, shopify_account)

	def _record_of(self, number: int, shopify_account: str = TEST_SHOPIFY_URL) -> str | None:
		return frappe.db.get_value(
			METAOBJECT_RECORD_DOCTYPE,
			{"shopify_account": shopify_account, "metaobject_id": f"gid://shopify/Metaobject/{number}"},
			"reference_name",
		)

	def _item_in_group(self, item_code: str, item_group: str) -> None:
		def cleanup():
			if frappe.db.exists("Item", item_code):
				frappe.delete_doc("Item", item_code, force=True, ignore_permissions=True)

		cleanup()
		self.addCleanup(cleanup)
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": item_code,
				"item_name": item_code,
				"item_group": item_group,
				"stock_uom": "Nos",
			}
		)
		item.flags.from_integration = True
		item.insert(ignore_permissions=True)

	def _map_test_color_for_second_store(self) -> str:
		second_store = self._make_second_store()
		set_metafield_mappings(
			[{"metaobject_type": "test_color", "erpnext_doctype": "Item Group"}], shopify_account=second_store
		)
		return second_store

	def test_renamed_metaobject_entry_renames_its_record(self):
		"""The record is found by the entry's Shopify id, which never changes: a renamed entry
		renames its record, and the documents linking to it follow. A record another entry is
		synced into too keeps its name, and the renamed entry gets a record of its own."""
		self._map_test_color_metaobject()
		self._save_test_color(1, "Test Color #OLD")
		self._item_in_group("MO-RENAME-ITEM", "Test Color #OLD")

		self._save_test_color(1, "Test Color #NEW")
		self.assertFalse(frappe.db.exists("Item Group", "Test Color #OLD"))
		self.assertTrue(frappe.db.exists("Item Group", "Test Color #NEW"))
		self.assertEqual(frappe.db.get_value("Item", "MO-RENAME-ITEM", "item_group"), "Test Color #NEW")
		self.assertEqual(self._record_of(1), "Test Color #NEW")

		second_store = self._map_test_color_for_second_store()
		self._save_test_color(7, "Test Color #NEW", second_store)
		self._save_test_color(1, "Test Color #NEWER")
		self.assertTrue(frappe.db.exists("Item Group", "Test Color #NEW"))
		self.assertTrue(frappe.db.exists("Item Group", "Test Color #NEWER"))
		self.assertEqual(self._record_of(7, second_store), "Test Color #NEW")
		self.assertEqual(self._record_of(1), "Test Color #NEWER")

	def test_renamed_entry_takes_the_record_already_named_like_it(self):
		self._map_test_color_metaobject()
		self._save_test_color(1, "Test Color #FIRST")
		self._save_test_color(2, "Test Color #SECOND")

		self._save_test_color(1, "Test Color #SECOND")
		self.assertTrue(frappe.db.exists("Item Group", "Test Color #FIRST"))
		self.assertEqual(self._record_of(1), "Test Color #SECOND")

	def test_deleted_metaobject_entry_deletes_its_record(self):
		"""A record documents link to is kept with a warning when it has no Disabled field,
		and a record another entry is synced into too is kept."""
		from shopify_integration.shopify import metafields as mf

		self._map_test_color_metaobject()
		self._save_test_color(2, "Test Color #GONE")
		mf.handle_metaobject_deleted({"id": "gid://shopify/Metaobject/2", "type": "test_color"})
		self.assertFalse(frappe.db.exists("Item Group", "Test Color #GONE"))
		self.assertIsNone(self._record_of(2))

		self._save_test_color(3, "Test Color #USED")
		self._item_in_group("MO-DELETE-ITEM", "Test Color #USED")
		with patch.object(mf, "create_shopify_log") as log:
			mf._remove_deleted_metaobject("gid://shopify/Metaobject/3", TEST_SHOPIFY_URL)
		self.assertTrue(frappe.db.exists("Item Group", "Test Color #USED"))
		self.assertEqual(frappe.db.get_value("Item", "MO-DELETE-ITEM", "item_group"), "Test Color #USED")
		self.assertIn("Test Color #USED", log.call_args.kwargs["message"])
		self.assertIsNone(self._record_of(3))

		second_store = self._map_test_color_for_second_store()
		self._save_test_color(4, "Test Color #SHARED")
		self._save_test_color(8, "Test Color #SHARED", second_store)
		with patch.object(mf, "create_shopify_log") as log:
			mf._remove_deleted_metaobject("gid://shopify/Metaobject/4", TEST_SHOPIFY_URL)
		log.assert_not_called()
		self.assertTrue(frappe.db.exists("Item Group", "Test Color #SHARED"))
		self.assertEqual(self._record_of(8, second_store), "Test Color #SHARED")

	def test_deleted_metaobject_entry_in_use_disables_its_record(self):
		from shopify_integration.shopify import metafields as mf

		def cleanup():
			for doctype, name in (("Item", "MO-SIZE-TEMPLATE"), ("Item Attribute", "Test Size MO")):
				if frappe.db.exists(doctype, name):
					frappe.delete_doc(doctype, name, force=True, ignore_permissions=True)
			frappe.db.delete(METAOBJECT_RECORD_DOCTYPE, {"reference_doctype": "Item Attribute"})

		cleanup()
		self.addCleanup(cleanup)
		frappe.get_doc(
			{
				"doctype": "Item Attribute",
				"attribute_name": "Test Size MO",
				"item_attribute_values": [{"attribute_value": "Small", "abbr": "S"}],
			}
		).insert(ignore_permissions=True)
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": "MO-SIZE-TEMPLATE",
				"item_name": "MO-SIZE-TEMPLATE",
				"item_group": frappe.db.get_value("Item Group", {"is_group": 0}),
				"stock_uom": "Nos",
				"has_variants": 1,
				"attributes": [{"attribute": "Test Size MO"}],
			}
		)
		item.flags.from_integration = True
		item.insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": METAOBJECT_RECORD_DOCTYPE,
				"shopify_account": TEST_SHOPIFY_URL,
				"metaobject_id": "gid://shopify/Metaobject/5",
				"reference_doctype": "Item Attribute",
				"reference_name": "Test Size MO",
			}
		).insert(ignore_permissions=True)

		mf._remove_deleted_metaobject("gid://shopify/Metaobject/5", TEST_SHOPIFY_URL)
		self.assertEqual(frappe.db.get_value("Item Attribute", "Test Size MO", "disabled"), 1)

	def test_fetch_shopify_definitions_reads_every_metaobject_page(self):
		from shopify_integration.shopify import metafields as mf

		def page(items, has_next=False, cursor=None):
			return {
				"data": {
					"metaobjectDefinitions": {
						"nodes": items,
						"pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
					}
				}
			}

		pages = iter(
			[
				page([{"name": "color", "type": "color"}], True, "cursor1"),
				page([{"name": "fabric", "type": "fabric"}]),
			]
		)

		class FakeGraphQL:
			def execute(self, query, variables=None):
				if "metaobjectDefinitions" in query:
					return json.dumps(next(pages))
				return json.dumps({"data": {"metafieldDefinitions": {"nodes": []}}})

		with patch.object(mf, "GraphQL", FakeGraphQL):
			definitions = mf.fetch_shopify_definitions(TEST_SHOPIFY_URL)

		self.assertEqual([m["type"] for m in definitions["metaobjects"]], ["color", "fabric"])

	def test_fetch_shopify_definitions_handles_graphql_error(self):
		from shopify_integration.shopify import metafields as mf

		class FakeGraphQL:
			def execute(self, query, variables=None):
				return json.dumps({"errors": [{"message": "access denied"}]})

		with patch.object(mf, "GraphQL", FakeGraphQL):
			definitions = mf.fetch_shopify_definitions(TEST_SHOPIFY_URL)
		self.assertEqual((definitions["metafields"], definitions["metaobjects"]), ([], []))

	def test_apply_metafields_on_dict(self):
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "fabric",
					"erpnext_fieldname": "custom_shopify_fabric",
				}
			]
		)

		item_dict = {"item_code": "SHIRT-1"}
		applied = apply_metafields(item_dict, "Product", PRODUCT_METAFIELDS, shopify_account=TEST_SHOPIFY_URL)

		self.assertEqual(applied, ["custom_shopify_fabric"])
		self.assertEqual(item_dict["custom_shopify_fabric"], "100% Cotton")

	def test_apply_metafields_skips_unmapped_metafields(self):
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "warranty",
					"erpnext_fieldname": "custom_shopify_warranty",
				}
			]
		)

		item_dict = {}
		applied = apply_metafields(item_dict, "Product", PRODUCT_METAFIELDS, shopify_account=TEST_SHOPIFY_URL)

		self.assertEqual(applied, [])
		self.assertEqual(item_dict, {})

	def test_apply_metafields_resolves_metaobject_reference(self):
		"""A metaobject_reference value is a raw GID - it must be replaced with
		the referenced entry's display name."""
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "color",
					"erpnext_fieldname": "custom_shopify_color",
				}
			]
		)
		self.fake_graphql(
			metaobjects_response({"id": "gid://shopify/Metaobject/123456", "displayName": "Red"})
		)

		item_dict = {}
		applied = apply_metafields(
			item_dict,
			"Product",
			[
				{
					"namespace": "custom",
					"key": "color",
					"type": "metaobject_reference",
					"value": "gid://shopify/Metaobject/123456",
				}
			],
			shopify_account=TEST_SHOPIFY_URL,
		)

		self.assertEqual(applied, ["custom_shopify_color"])
		self.assertEqual(item_dict["custom_shopify_color"], "Red")

	def test_apply_metafields_resolves_list_metaobject_reference(self):
		"""list.metaobject_reference values are JSON arrays of GIDs - they
		resolve to a comma-separated list of display names."""
		from shopify_integration.shopify import metafields as mf

		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "colors",
					"erpnext_fieldname": "custom_shopify_colors",
				}
			]
		)
		responses = iter(
			[
				metaobjects_response(
					{"id": "gid://shopify/Metaobject/1", "displayName": "Red"},
					{"id": "gid://shopify/Metaobject/2", "displayName": "Blue"},
				)
			]
		)

		class FakeGraphQL:
			def execute(self, query, variables=None):
				return json.dumps(next(responses))

		item_dict = {}
		with patch.object(mf, "GraphQL", FakeGraphQL):
			apply_metafields(
				item_dict,
				"Product",
				[
					{
						"namespace": "custom",
						"key": "colors",
						"type": "list.metaobject_reference",
						"value": '["gid://shopify/Metaobject/1", "gid://shopify/Metaobject/2"]',
					}
				],
				shopify_account=TEST_SHOPIFY_URL,
			)

		self.assertEqual(item_dict["custom_shopify_colors"], "Red, Blue")

	def test_unreadable_reference_leaves_the_field_alone(self):
		"""When the entries cannot be read (missing scope, Shopify down) the field keeps
		its value: the raw GID would overwrite a good name on every refresh."""
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "color",
					"erpnext_fieldname": "custom_shopify_color",
				}
			]
		)
		metafields = [
			{
				"namespace": "custom",
				"key": "color",
				"type": "metaobject_reference",
				"value": "gid://shopify/Metaobject/123456",
			}
		]
		item = frappe.get_all("Item", pluck="name", limit=1)[0]
		frappe.db.set_value("Item", item, "custom_shopify_color", "Red")

		self.fake_graphql({"errors": [{"message": "access denied"}]})
		item_dict = {}
		apply_metafields(item_dict, "Product", metafields, shopify_account=TEST_SHOPIFY_URL)
		self.assertNotIn("custom_shopify_color", item_dict)

		self.fake_graphql({"errors": [{"message": "access denied"}]})
		mappings = get_metafield_mappings("Product", TEST_SHOPIFY_URL)
		field_values = _mapped_field_values(
			"Product", metafields, mappings, TEST_SHOPIFY_URL, clear_missing=True
		)
		_write_field_values("Item", item, field_values)
		self.assertEqual(frappe.db.get_value("Item", item, "custom_shopify_color"), "Red")

	def test_sync_metafields_to_doc_resolves_metaobject_reference(self):
		"""The order/customer fetch path resolves references too (fetch, then
		one query for the referenced entries)."""
		from shopify_integration.shopify import metafields as mf
		from shopify_integration.shopify.metafields import sync_metafields_to_doc

		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "_Test Metaobject Customer",
				"customer_group": "_Test Customer Group 1",
				"territory": "All Territories",
				"customer_type": "Individual",
			}
		).insert(ignore_permissions=True)

		set_metafield_mappings(
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"erpnext_fieldname": "custom_shopify_loyalty_tier",
				}
			]
		)

		responses = iter(
			[
				{
					"data": {
						"customer": {
							"metafields": {
								"nodes": [
									{
										"namespace": "custom",
										"key": "loyalty_tier",
										"type": "metaobject_reference",
										"value": "gid://shopify/Metaobject/777",
									}
								]
							}
						}
					}
				},
				metaobjects_response({"id": "gid://shopify/Metaobject/777", "displayName": "Gold"}),
			]
		)

		class FakeGraphQL:
			def execute(self, query, variables=None):
				return json.dumps(next(responses))

		with patch.object(mf, "GraphQL", FakeGraphQL):
			sync_metafields_to_doc(
				"Customer", customer.name, "Customer", 8899, shopify_account=TEST_SHOPIFY_URL
			)

		self.assertEqual(
			frappe.db.get_value("Customer", customer.name, "custom_shopify_loyalty_tier"), "Gold"
		)

	def test_sync_product_metafields_resolves_metaobject_reference(self):
		"""Regression: the product query's metafield nodes must keep their
		`type` - without it a metaobject reference is stored as a raw GID."""
		import shopify_integration.shopify.product as product_module
		from shopify_integration.shopify import metafields as mf
		from shopify_integration.shopify.metafields import sync_product_metafields

		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "test_color_ref",
					"erpnext_fieldname": "custom_shopify_color",
				}
			]
		)

		def _cleanup():
			for name in frappe.get_all(
				"Ecommerce Item", filters={"integration_item_code": "555777"}, pluck="name"
			):
				frappe.delete_doc("Ecommerce Item", name, force=True, ignore_permissions=True)
			if frappe.db.exists("Item", "METAOBJ-PROD"):
				frappe.delete_doc("Item", "METAOBJ-PROD", force=True, ignore_permissions=True)

		# a prior run may have committed this fixture despite the test rollback
		_cleanup()
		self.addCleanup(_cleanup)

		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": "METAOBJ-PROD",
				"item_name": "Metaobject Product",
				"item_group": frappe.db.get_value("Item Group", {"is_group": 0}),
				"stock_uom": "Nos",
			}
		)
		item.flags.from_integration = True
		item.insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Ecommerce Item",
				"integration": "shopify",
				"erpnext_item_code": "METAOBJ-PROD",
				"integration_item_code": "555777",
				"sku": "MO-1",
				"shopify_account": TEST_SHOPIFY_URL,
			}
		).insert(ignore_permissions=True)

		responses = iter(
			[
				{
					"data": {
						"product": {
							"id": "gid://shopify/Product/555777",
							"title": "Metaobject Product",
							"metafields": {
								"nodes": [
									{
										"namespace": "custom",
										"key": "test_color_ref",
										"type": "metaobject_reference",
										"value": "gid://shopify/Metaobject/709520621843",
									}
								]
							},
							"variants": {"edges": []},
						}
					}
				},
				metaobjects_response({"id": "gid://shopify/Metaobject/709520621843", "displayName": "Red"}),
			]
		)

		class FakeGraphQL:
			def execute(self, query, variables=None):
				return json.dumps(next(responses))

		with patch.object(product_module, "GraphQL", FakeGraphQL), patch.object(mf, "GraphQL", FakeGraphQL):
			sync_product_metafields("555777", shopify_account=TEST_SHOPIFY_URL)

		self.assertEqual(frappe.db.get_value("Item", "METAOBJ-PROD", "custom_shopify_color"), "Red")

	def test_invalid_erpnext_fieldname_is_rejected(self):
		with self.assertRaises(frappe.ValidationError):
			set_metafield_mappings(
				[
					{
						"shopify_resource": "Product",
						"namespace": "custom",
						"key": "fabric",
						"erpnext_fieldname": "fabric field!",
					}
				]
			)

	def test_mapping_to_a_field_erpnext_fills_is_rejected(self):
		"""Syncs write past validation, so the Item's own code (its name), the
		integration's Shopify IDs and a submitted Sales Order's standard fields
		are never targets."""
		for resource, fieldname in (
			("Product", "item_code"),
			("Customer", "shopify_customer_id"),
			("Order", "grand_total"),
		):
			with self.subTest(fieldname=fieldname), self.assertRaises(frappe.ValidationError):
				set_metafield_mappings(
					[
						{
							"shopify_resource": resource,
							"namespace": "custom",
							"key": "fabric",
							"shopify_type": "single_line_text_field",
							"erpnext_fieldname": fieldname,
						}
					]
				)

	def test_standard_field_may_be_a_target(self):
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "subtitle",
					"shopify_type": "single_line_text_field",
					"erpnext_fieldname": "item_name",
				}
			]
		)
		self.assertEqual(
			[m["erpnext_fieldname"] for m in get_metafield_mappings("Product", TEST_SHOPIFY_URL)],
			["item_name"],
		)
		# every field is listed; those a sync may not write say why
		problems = {f["fieldname"]: f["problem"] for f in get_all_target_fields()["Product"]}
		self.assertIsNone(problems["item_name"])
		self.assertTrue(problems["item_code"])

	def test_json_shaped_value_cannot_go_into_a_link_field(self):
		"""A Shopify "link" value is {"text", "url"} JSON: it can never name a Brand."""
		with self.assertRaises(frappe.ValidationError):
			set_metafield_mappings(
				[
					{
						"shopify_resource": "Product",
						"namespace": "custom",
						"key": "category_link",
						"shopify_type": "link",
						"erpnext_fieldname": "brand",
					}
				]
			)

	def test_text_cannot_go_into_a_number_field(self):
		with self.assertRaises(frappe.ValidationError):
			set_metafield_mappings(
				[
					{
						"shopify_resource": "Product",
						"namespace": "custom",
						"key": "label",
						"shopify_type": "single_line_text_field",
						"erpnext_fieldname": "custom_shopify_number",
					}
				]
			)

	def test_keys_shopify_returns_with_their_namespace_still_match(self):
		"""Fetched with `keys`, Shopify answers key "custom.fabric", not "fabric"."""
		mappings = [{"namespace": "custom", "key": "fabric", "erpnext_fieldname": "custom_shopify_fabric"}]
		metafields = [
			{"namespace": "custom", "key": "custom.fabric", "value": "Silk", "type": "single_line_text_field"}
		]
		self.assertEqual(
			_mapped_field_values("Product", metafields, mappings, TEST_SHOPIFY_URL, clear_missing=True),
			{"custom_shopify_fabric": "Silk"},
		)

	def test_writing_to_a_missing_record_fails(self):
		"""Values must never land under a name that is not a record, e.g. a
		Shopify id passed where the Customer's name was due."""
		with self.assertRaises(frappe.DoesNotExistError):
			_write_field_values("Customer", "9794590212371-no-such-customer", {"customer_name": "x"})

	def test_new_customer_gets_its_metafields_under_its_own_name(self):
		from shopify_integration.shopify.customer import ShopifyCustomer

		customer = ShopifyCustomer("4455667788", shopify_account=TEST_SHOPIFY_URL)
		with (
			patch("shopify_integration.shopify.customer.sync_metafields_to_doc") as sync,
			patch.object(ShopifyCustomer, "create_customer_contact"),
		):
			customer.sync_customer({"first_name": "Metafield", "last_name": "Person"})

		docname = frappe.db.get_value("Customer", {"shopify_customer_id": "4455667788"})
		self.assertEqual(sync.call_args.args[:2], ("Customer", docname))

	def test_link_value_is_written_only_when_the_record_exists(self):
		brand = frappe.get_all("Brand", pluck="name", limit=1)
		if not brand:
			brand = [frappe.get_doc({"doctype": "Brand", "brand": "_Test Shopify Brand"}).insert().name]
		item = frappe.get_all("Item", pluck="name", limit=1)[0]
		frappe.db.set_value("Item", item, "brand", None)

		_write_field_values("Item", item, {"brand": "No Such Brand 404"})
		self.assertIsNone(frappe.db.get_value("Item", item, "brand"))

		_write_field_values("Item", item, {"brand": brand[0]})
		self.assertEqual(frappe.db.get_value("Item", item, "brand"), brand[0])

	def test_new_item_skips_a_link_value_naming_no_record(self):
		"""The Item insert validates links, so an unknown brand would stop the product being created."""
		brand = frappe.get_all("Brand", pluck="name", limit=1)
		if not brand:
			brand = [frappe.get_doc({"doctype": "Brand", "brand": "_Test Shopify Brand"}).insert().name]
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "brand",
					"shopify_type": "single_line_text_field",
					"erpnext_fieldname": "brand",
				}
			]
		)

		for value, expected in (("No Such Brand 404", {}), (brand[0], {"brand": brand[0]})):
			item_dict = {}
			metafields = [
				{"namespace": "custom", "key": "brand", "type": "single_line_text_field", "value": value}
			]
			apply_metafields(item_dict, "Product", metafields, shopify_account=TEST_SHOPIFY_URL)
			self.assertEqual(item_dict, expected)

	def test_saving_mappings_registers_only_the_missing_webhooks(self):
		"""A topic Shopify refuses (e.g. a missing scope) is retried on its own,
		never by re-registering the store's other webhooks."""
		from shopify_integration.shopify import connection

		sync = set_metafield_mappings(
			[
				{
					"shopify_resource": "Order",
					"namespace": "custom",
					"key": "gift_note",
					"erpnext_fieldname": "custom_shopify_gift_note",
				},
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"erpnext_fieldname": "custom_shopify_loyalty_tier",
				},
			]
		)
		account = frappe.get_doc(ACCOUNT_DOCTYPE, TEST_SHOPIFY_URL)
		webhook_doctype = account.meta.get_field("webhooks").options
		frappe.db.delete(webhook_doctype, {"parent": TEST_SHOPIFY_URL})
		account.append("webhooks", {"webhook_id": "1", "method": "ORDERS_UPDATED"}).db_insert()
		added = {"id": "gid://shopify/WebhookSubscription/2", "topic": "CUSTOMERS_UPDATE"}

		with (
			patch.object(connection, "unregister_webhooks") as unregister,
			patch.object(connection, "create_webhooks", side_effect=[[], [added]]) as create,
		):
			sync.register_missing_webhooks()
			sync.register_missing_webhooks()
			sync.register_missing_webhooks()

		unregister.assert_not_called()
		self.assertEqual([c.args[2] for c in create.call_args_list], [["CUSTOMERS_UPDATE"]] * 2)
		self.assertEqual(
			sorted(frappe.get_all(webhook_doctype, {"parent": TEST_SHOPIFY_URL}, pluck="method")),
			["CUSTOMERS_UPDATE", "ORDERS_UPDATED"],
		)

	def test_metaobject_webhooks_are_filtered_to_the_mapped_types(self):
		"""Shopify refuses a metaobject webhook that names no type, and only delivers
		the types its filter names: mapping another type widens the existing filter."""
		from shopify_integration.shopify import connection

		account = frappe.get_doc(ACCOUNT_DOCTYPE, TEST_SHOPIFY_URL)
		webhook_doctype = account.meta.get_field("webhooks").options
		frappe.db.delete(webhook_doctype, {"parent": TEST_SHOPIFY_URL})
		sync = set_metafield_mappings([{"metaobject_type": "test_row", "erpnext_doctype": META_ROW_DOCTYPE}])

		def created(shopify_url, password, topics, filters=None):
			return [
				{"id": f"gid://shopify/WebhookSubscription/{i}", "topic": topic, "filter": filters[topic]}
				for i, topic in enumerate(topics, start=10)
			]

		with patch.object(connection, "create_webhooks", side_effect=created) as create:
			sync.register_missing_webhooks()

		self.assertEqual(
			create.call_args.args[3],
			{
				"METAOBJECTS_CREATE": "type:test_row",
				"METAOBJECTS_UPDATE": "type:test_row",
				"METAOBJECTS_DELETE": "type:test_row",
			},
		)

		sync.append("metaobject_mapping", {"metaobject_type": "test_alpha", "erpnext_doctype": "Item Group"})
		with (
			patch.object(connection, "create_webhooks") as create,
			patch.object(connection, "update_webhook_filter", return_value=True) as update,
		):
			sync.register_missing_webhooks()

		create.assert_not_called()
		self.assertEqual(
			sorted((c.args[2], c.args[3]) for c in update.call_args_list),
			[(webhook_id, "type:test_alpha OR type:test_row") for webhook_id in ("10", "11", "12")],
		)
		self.assertEqual(
			set(frappe.get_all(webhook_doctype, {"parent": TEST_SHOPIFY_URL}, pluck="webhook_filter")),
			{"type:test_alpha OR type:test_row"},
		)

	def test_webhook_filter_is_sent_to_shopify(self):
		from shopify_integration.shopify import connection

		calls = []

		class FakeGraphQL:
			def execute(self, query, variables=None):
				calls.append(variables)
				if "webhookSubscriptionUpdate" in query:
					return json.dumps({"data": {"webhookSubscriptionUpdate": {"userErrors": []}}})
				subscription = {"id": "gid://shopify/WebhookSubscription/5", "topic": variables["topic"]}
				return json.dumps(
					{
						"data": {
							"webhookSubscriptionCreate": {
								"webhookSubscription": subscription,
								"userErrors": [],
							}
						}
					}
				)

		with (
			patch.object(connection, "GraphQL", FakeGraphQL),
			patch.object(connection, "get_callback_url", return_value="https://erp.example.com/hook"),
		):
			connection.create_webhooks(
				TEST_SHOPIFY_URL,
				"token",
				["PRODUCTS_UPDATE", "METAOBJECTS_UPDATE"],
				{"METAOBJECTS_UPDATE": "type:test_row"},
			)
			self.assertTrue(connection.update_webhook_filter(TEST_SHOPIFY_URL, "token", "5", "type:a"))

		self.assertEqual([c.get("filter") for c in calls], [None, "type:test_row", "type:a"])
		self.assertEqual(calls[2]["id"], "gid://shopify/WebhookSubscription/5")

	def test_duplicate_mapping_is_rejected(self):
		row = {
			"shopify_resource": "Product",
			"namespace": "custom",
			"key": "fabric",
			"erpnext_fieldname": "custom_shopify_fabric",
		}
		with self.assertRaises(frappe.ValidationError):
			set_metafield_mappings([row, dict(row)])

	def test_duplicate_fieldname_across_rows_is_rejected(self):
		"""Two rows writing the same field would silently last-one-win."""
		with self.assertRaises(frappe.ValidationError):
			set_metafield_mappings(
				[
					{
						"shopify_resource": "Product",
						"namespace": "custom",
						"key": "fabric",
						"erpnext_fieldname": "custom_shopify_fabric",
					},
					{
						"shopify_resource": "Product",
						"namespace": "custom",
						"key": "care_instructions",
						"erpnext_fieldname": "custom_shopify_fabric",
					},
				]
			)

	def test_fetch_metafields(self):
		self.fake_graphql(
			{
				"data": {
					"customer": {
						"metafields": {
							"nodes": [
								{
									"namespace": "custom",
									"key": "loyalty_tier",
									"value": "Gold",
									"type": "single_line_text_field",
								}
							]
						}
					}
				}
			}
		)

		metafields = fetch_metafields("Customer", 8899, shopify_account=TEST_SHOPIFY_URL)

		self.assertEqual(len(metafields), 1)
		self.assertEqual(metafields[0]["key"], "loyalty_tier")

	def test_fetch_metafields_handles_graphql_errors(self):
		self.fake_graphql({"errors": [{"message": "boom"}]})

		# None, not []: an empty list means "no values", which would clear the mapped fields
		self.assertIsNone(fetch_metafields("Order", 450, shopify_account=TEST_SHOPIFY_URL))

	def test_fetch_shopify_metafield_definitions(self):
		"""Definitions of every resource, read page by page."""
		from shopify_integration.shopify import metafields as mf

		def page(nodes, has_next=False, cursor=None):
			return {
				"data": {
					"metafieldDefinitions": {
						"nodes": nodes,
						"pageInfo": {"hasNextPage": has_next, "endCursor": cursor},
					}
				}
			}

		def node(namespace, key):
			return {
				"namespace": namespace,
				"key": key,
				"name": key.replace("_", " "),
				"type": {"name": "single_line_text_field"},
			}

		responses = iter(
			[
				page([node("custom", "fabric"), node("custom", "hsn_code")], True, "c1"),  # Product p1
				page([node("shopify", "color-pattern"), node("custom", "2nd_value")]),  # Product p2
				page([]),  # Variant
				page([node("custom", "gift_note")]),  # Order
				page([]),  # Customer
			]
		)

		class FakeGraphQL:
			def execute(self, query, variables=None):
				if "metaobjectDefinitions" in query:
					return json.dumps({"data": {"metaobjectDefinitions": {"nodes": []}}})
				return json.dumps(next(responses))

		with patch.object(mf, "GraphQL", FakeGraphQL):
			metafields = mf.fetch_shopify_definitions(TEST_SHOPIFY_URL)["metafields"]

		self.assertEqual(
			[(row["shopify_resource"], row["key"]) for row in metafields],
			[
				("Product", "fabric"),
				("Product", "hsn_code"),
				("Product", "color-pattern"),
				("Product", "2nd_value"),
				("Order", "gift_note"),
			],
		)

	def test_fetch_definitions_skips_resource_on_graphql_error(self):
		from shopify_integration.shopify import metafields as mf

		gift_note = {"namespace": "custom", "key": "gift_note", "type": {"name": "single_line_text_field"}}
		responses = iter(
			[
				{"errors": [{"message": "access denied"}]},
				{"data": {"metafieldDefinitions": {"nodes": []}}},
				{"data": {"metafieldDefinitions": {"nodes": [gift_note]}}},
				{"data": {"metafieldDefinitions": {"nodes": []}}},
			]
		)

		class FakeGraphQL:
			def execute(self, query, variables=None):
				if "metaobjectDefinitions" in query:
					return json.dumps({"data": {"metaobjectDefinitions": {"nodes": []}}})
				return json.dumps(next(responses))

		with patch.object(mf, "GraphQL", FakeGraphQL):
			metafields = mf.fetch_shopify_definitions(TEST_SHOPIFY_URL)["metafields"]
		self.assertEqual([row["shopify_resource"] for row in metafields], ["Order"])

	def _make_second_store(self) -> str:
		"""A second (disabled) store, enough to own a mapping and Ecommerce Items."""
		name = "frappetest-second.myshopify.com"
		if not frappe.db.exists(ACCOUNT_DOCTYPE, name):
			frappe.get_doc({"doctype": ACCOUNT_DOCTYPE, "name": name, "shopify_url": name}).db_insert()
		self.addCleanup(frappe.db.delete, SYNC_DOCTYPE, {"name": name})
		# its mapping rows too, or the next run's document would load them back
		for child_doctype in (
			"Shopify Metafield Mapping",
			"Shopify Metaobject Mapping",
			"Shopify Metaobject Field Mapping",
		):
			self.addCleanup(frappe.db.delete, child_doctype, {"parent": name, "parenttype": SYNC_DOCTYPE})
		self.addCleanup(frappe.db.delete, ACCOUNT_DOCTYPE, {"name": name})
		return name

	def test_each_store_has_its_own_mappings(self):
		"""Stores define their own metafields, each under its own namespace and key,
		and one store's rows never apply to another."""
		second_store = self._make_second_store()
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "fabric",
					"erpnext_fieldname": "custom_shopify_fabric",
				}
			]
		)
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "details",
					"key": "material",
					"erpnext_fieldname": "custom_shopify_care",
				}
			],
			shopify_account=second_store,
		)

		self.assertEqual(
			[(m["namespace"], m["key"]) for m in get_metafield_mappings("Product", TEST_SHOPIFY_URL)],
			[("custom", "fabric")],
		)
		self.assertEqual(
			[(m["namespace"], m["key"]) for m in get_metafield_mappings("Product", second_store)],
			[("details", "material")],
		)
		# a store without a mapping page syncs no metafields
		self.assertEqual(get_metafield_mappings("Product", "unmapped.myshopify.com"), [])

		item_dict = {}
		apply_metafields(item_dict, "Product", PRODUCT_METAFIELDS, shopify_account=second_store)
		self.assertEqual(item_dict, {})

	def test_product_update_webhook_only_touches_the_sending_store(self):
		"""The webhook job is called with the sending store (it used to crash on
		that argument); Items linked only to another store are left alone."""
		from shopify_integration.shopify.metafields import handle_product_updated

		second_store = self._make_second_store()
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "fabric",
					"erpnext_fieldname": "custom_shopify_care",
				}
			],
			shopify_account=second_store,
		)

		def _cleanup():
			for name in frappe.get_all(
				"Ecommerce Item", filters={"integration_item_code": "8800900"}, pluck="name"
			):
				frappe.delete_doc("Ecommerce Item", name, force=True, ignore_permissions=True)
			if frappe.db.exists("Item", "WEBHOOK-PROD"):
				frappe.delete_doc("Item", "WEBHOOK-PROD", force=True, ignore_permissions=True)

		_cleanup()
		self.addCleanup(_cleanup)

		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": "WEBHOOK-PROD",
				"item_name": "Webhook Product",
				"item_group": frappe.db.get_value("Item Group", {"is_group": 0}),
				"stock_uom": "Nos",
			}
		)
		item.flags.from_integration = True
		item.insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Ecommerce Item",
				"integration": "shopify",
				"erpnext_item_code": "WEBHOOK-PROD",
				"integration_item_code": "8800900",
				"sku": "WH-1",
				"shopify_account": TEST_SHOPIFY_URL,
			}
		).insert(ignore_permissions=True)

		self.fake_graphql("single_product_gql")
		handle_product_updated({"id": "8800900"}, request_id=None, shopify_account=second_store)

		self.assertIsNone(frappe.db.get_value("Item", "WEBHOOK-PROD", "custom_shopify_care"))

	def test_product_update_webhook_stamps_linked_items(self):
		"""A products/update delivery (fired by any product edit, including
		metafield edits) must re-query the product and stamp its mapped
		metafields onto every synced Item linked to it."""
		from shopify_integration.shopify.metafields import handle_product_updated

		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "fabric",
					"erpnext_fieldname": "custom_shopify_fabric",
				}
			]
		)

		def _cleanup():
			for name in frappe.get_all(
				"Ecommerce Item", filters={"integration_item_code": "8800900"}, pluck="name"
			):
				frappe.delete_doc("Ecommerce Item", name, force=True, ignore_permissions=True)
			if frappe.db.exists("Item", "WEBHOOK-PROD"):
				frappe.delete_doc("Item", "WEBHOOK-PROD", force=True, ignore_permissions=True)

		# a prior run may have committed this fixture despite the test rollback
		_cleanup()
		self.addCleanup(_cleanup)

		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": "WEBHOOK-PROD",
				"item_name": "Webhook Product",
				"item_group": frappe.db.get_value("Item Group", {"is_group": 0}),
				"stock_uom": "Nos",
			}
		)
		# skip the upload-to-Shopify Item hook; this item is "from the integration"
		item.flags.from_integration = True
		item.insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Ecommerce Item",
				"integration": "shopify",
				"erpnext_item_code": "WEBHOOK-PROD",
				"integration_item_code": "8800900",
				"sku": "WH-1",
				"shopify_account": TEST_SHOPIFY_URL,
			}
		).insert(ignore_permissions=True)

		# the delivery itself carries no metafields - the product is re-queried
		self.fake_graphql("single_product_gql")
		handle_product_updated({"id": "8800900"})

		self.assertEqual(frappe.db.get_value("Item", "WEBHOOK-PROD", "custom_shopify_fabric"), "100% Cotton")

	def _link_product(self, product_id: str, item_code: str, variant_id: str | None = None) -> None:
		def cleanup():
			for name in frappe.get_all(
				"Ecommerce Item", filters={"integration_item_code": product_id}, pluck="name"
			):
				frappe.delete_doc("Ecommerce Item", name, force=True, ignore_permissions=True)
			if frappe.db.exists("Item", item_code):
				frappe.delete_doc("Item", item_code, force=True, ignore_permissions=True)

		cleanup()
		self.addCleanup(cleanup)
		item = frappe.get_doc(
			{
				"doctype": "Item",
				"item_code": item_code,
				"item_name": item_code,
				"item_group": frappe.db.get_value("Item Group", {"is_group": 0}),
				"stock_uom": "Nos",
			}
		)
		item.flags.from_integration = True
		item.insert(ignore_permissions=True)
		frappe.get_doc(
			{
				"doctype": "Ecommerce Item",
				"integration": "shopify",
				"erpnext_item_code": item_code,
				"integration_item_code": product_id,
				"variant_id": variant_id,
				"shopify_account": TEST_SHOPIFY_URL,
			}
		).insert(ignore_permissions=True)

	def _map_variant_color(self):
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Variant",
					"namespace": "custom",
					"key": "variant_color",
					"erpnext_fieldname": "custom_shopify_color",
				}
			]
		)

	def _check_products(self, pages, checked_until=None, now="2026-12-08 16:00:00"):
		"""Run the hourly product check against Shopify answering `pages` in turn.
		Returns the GraphQL variables sent."""
		from shopify_integration.shopify import metafields as mf

		frappe.db.set_value(
			SYNC_DOCTYPE, TEST_SHOPIFY_URL, "products_checked_until", checked_until, update_modified=False
		)
		pages = iter(pages)
		sent = []

		class FakeGraphQL:
			def execute(self, query, variables=None):
				sent.append(variables)
				return json.dumps(next(pages))

		with (
			patch.object(mf, "GraphQL", FakeGraphQL),
			patch.object(mf, "now_datetime", return_value=frappe.utils.get_datetime(now)),
			patch.object(mf, "get_enabled_accounts", return_value=[TEST_SHOPIFY_URL]),
		):
			mf.refresh_recently_updated_products()
		return sent

	@staticmethod
	def _products_page(*product_ids, next_cursor=None):
		return {
			"data": {
				"products": {
					"nodes": [{"id": f"gid://shopify/Product/{product_id}"} for product_id in product_ids],
					"pageInfo": {"hasNextPage": bool(next_cursor), "endCursor": next_cursor},
				}
			}
		}

	def test_products_updated_since_the_last_check_are_re_read(self):
		"""Products updated since the last check are re-read: their product metafields onto
		every Item of the product, as a missed products/update would have, and their variant
		metafields onto the variant Items, which no webhook covers. Products not sold through
		this store are skipped, and the check moves on."""
		from shopify_integration.shopify import metafields as mf

		self._map_variant_color()
		self._link_product("8800001", "PRODUCT-CHECK-1", variant_id="9900001")
		self._link_product("8800002", "PRODUCT-CHECK-2", variant_id="9900002")
		self._link_product("8800003", "PRODUCT-CHECK-3")

		with patch.object(mf, "_refresh_documents") as refresh:
			sent = self._check_products(
				[
					self._products_page("8800001", "8800003", next_cursor="c1"),
					self._products_page("8800002", "8800004"),
				],
				checked_until="2026-12-08 15:00:00",
			)

		since = mf._shopify_timestamp(frappe.utils.get_datetime("2026-12-08 14:50:00"))
		self.assertEqual([v["query"] for v in sent], [f"updated_at:>'{since}'"] * 2)
		self.assertEqual([v["after"] for v in sent], [None, "c1"])
		calls = {c.args[1]: sorted(c.args[2]) for c in refresh.call_args_list}
		self.assertEqual(
			calls,
			{
				"Product": [
					("PRODUCT-CHECK-1", "8800001"),
					("PRODUCT-CHECK-2", "8800002"),
					("PRODUCT-CHECK-3", "8800003"),
				],
				"Variant": [("PRODUCT-CHECK-1", "9900001"), ("PRODUCT-CHECK-2", "9900002")],
			},
		)
		self.assertTrue(all(c.args[0] == "Item" for c in refresh.call_args_list))
		self.assertEqual(
			frappe.db.get_value(SYNC_DOCTYPE, TEST_SHOPIFY_URL, "products_checked_until"),
			frappe.utils.get_datetime("2026-12-08 16:00:00"),
		)

	def test_first_product_check_looks_back_one_day(self):
		from shopify_integration.shopify import metafields as mf

		self._map_variant_color()
		with patch.object(mf, "_refresh_documents"):
			sent = self._check_products([self._products_page()])

		since = mf._shopify_timestamp(frappe.utils.get_datetime("2026-12-07 16:00:00"))
		self.assertEqual(sent[0]["query"], f"updated_at:>'{since}'")

	def test_product_check_retries_when_shopify_cannot_list_every_product(self):
		"""A listing cut short by an error would skip the unread products for good."""
		from shopify_integration.shopify import metafields as mf

		self._map_variant_color()
		self._link_product("8800001", "PRODUCT-CHECK-1", variant_id="9900001")
		with (
			patch.object(mf, "_refresh_documents") as refresh,
			patch.object(mf, "create_shopify_log"),
		):
			self._check_products(
				[self._products_page("8800001", next_cursor="c1"), {"errors": [{"message": "throttled"}]}],
				checked_until="2026-12-08 15:00:00",
			)

		refresh.assert_not_called()
		self.assertEqual(
			frappe.db.get_value(SYNC_DOCTYPE, TEST_SHOPIFY_URL, "products_checked_until"),
			frappe.utils.get_datetime("2026-12-08 15:00:00"),
		)

	def test_product_check_runs_for_stores_with_product_or_variant_mappings(self):
		def mapping(resource, key):
			return [
				{
					"shopify_resource": resource,
					"namespace": "custom",
					"key": key,
					"erpnext_fieldname": f"custom_shopify_{key}",
				}
			]

		set_metafield_mappings(mapping("Customer", "loyalty_tier"))
		self.assertEqual(self._check_products([]), [])

		set_metafield_mappings(mapping("Product", "fabric"))
		self.assertEqual(len(self._check_products([self._products_page()])), 1)

	def test_shopify_timestamp_is_utc(self):
		from shopify_integration.shopify import metafields as mf

		with patch.object(mf, "get_system_timezone", return_value="Asia/Kolkata"):
			self.assertEqual(
				mf._shopify_timestamp(frappe.utils.get_datetime("2026-12-08 15:00:00")),
				"2026-12-08T09:30:00Z",
			)

	def test_sync_metafields_to_doc(self):
		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "_Test Metafield Customer",
				"customer_group": "_Test Customer Group 1",
				"territory": "All Territories",
				"customer_type": "Individual",
			}
		).insert(ignore_permissions=True)

		set_metafield_mappings(
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"erpnext_fieldname": "custom_shopify_loyalty_tier",
				}
			]
		)

		self.fake_graphql(
			{
				"data": {
					"customer": {
						"metafields": {
							"nodes": [
								{
									"namespace": "custom",
									"key": "loyalty_tier",
									"value": "Gold",
									"type": "single_line_text_field",
								}
							]
						}
					}
				}
			}
		)

		sync_metafields_to_doc("Customer", customer.name, "Customer", 8899, shopify_account=TEST_SHOPIFY_URL)

		self.assertEqual(
			frappe.db.get_value("Customer", customer.name, "custom_shopify_loyalty_tier"), "Gold"
		)

	def test_sync_metafields_to_doc_skips_unchanged_values(self):
		"""Recurring refreshes (webhook redeliveries, the hourly job) must not
		rewrite - and re-timestamp - documents whose values didn't change."""
		customer = frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": "_Test Metafield Customer",
				"customer_group": "_Test Customer Group 1",
				"territory": "All Territories",
				"customer_type": "Individual",
			}
		).insert(ignore_permissions=True)

		set_metafield_mappings(
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"erpnext_fieldname": "custom_shopify_loyalty_tier",
				}
			]
		)

		def metafields_response(value):
			return {
				"data": {
					"customer": {
						"metafields": {
							"nodes": [
								{
									"namespace": "custom",
									"key": "loyalty_tier",
									"value": value,
									"type": "single_line_text_field",
								}
							]
						}
					}
				}
			}

		self.fake_graphql(metafields_response("Gold"))
		sync_metafields_to_doc("Customer", customer.name, "Customer", 8899, shopify_account=TEST_SHOPIFY_URL)
		self.assertEqual(
			frappe.db.get_value("Customer", customer.name, "custom_shopify_loyalty_tier"), "Gold"
		)

		self.fake_graphql(metafields_response("Gold"))
		with patch("frappe.db.set_value") as mock_set_value:
			sync_metafields_to_doc(
				"Customer", customer.name, "Customer", 8899, shopify_account=TEST_SHOPIFY_URL
			)
		mock_set_value.assert_not_called()

		self.fake_graphql(metafields_response("Platinum"))
		sync_metafields_to_doc("Customer", customer.name, "Customer", 8899, shopify_account=TEST_SHOPIFY_URL)
		self.assertEqual(
			frappe.db.get_value("Customer", customer.name, "custom_shopify_loyalty_tier"), "Platinum"
		)

	def test_value_removed_in_shopify_is_cleared(self):
		"""Only the mapped keys are asked for, so a mapped metafield missing from the
		answer was emptied in Shopify; a failed fetch must not clear anything."""
		customer = self._customer("_Test Cleared Metafield Customer")
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"erpnext_fieldname": "custom_shopify_loyalty_tier",
				}
			]
		)
		frappe.db.set_value("Customer", customer.name, "custom_shopify_loyalty_tier", "Gold")

		self.fake_graphql({"errors": [{"message": "throttled"}]})
		sync_metafields_to_doc("Customer", customer.name, "Customer", 8899, shopify_account=TEST_SHOPIFY_URL)
		self.assertEqual(
			frappe.db.get_value("Customer", customer.name, "custom_shopify_loyalty_tier"), "Gold"
		)

		self.fake_graphql({"data": {"customer": {"metafields": {"nodes": []}}}})
		sync_metafields_to_doc("Customer", customer.name, "Customer", 8899, shopify_account=TEST_SHOPIFY_URL)
		self.assertIsNone(frappe.db.get_value("Customer", customer.name, "custom_shopify_loyalty_tier"))

	def _map_meta_rows(self, metafield_type="metaobject_reference"):
		"""Customer metafield custom.meta_ref -> Table field whose rows are test_row entries."""
		save_metafield_sync(
			TEST_SHOPIFY_URL,
			metafield_rows=[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "meta_ref",
					"shopify_type": metafield_type,
					"erpnext_fieldname": "custom_shopify_meta_rows",
				}
			],
			metaobject_rows=[{"metaobject_type": "test_row", "erpnext_doctype": META_ROW_DOCTYPE}],
			metaobject_field_rows=[
				{"metaobject_type": "test_row", "field_key": key, "erpnext_fieldname": key}
				for key in ("field1", "field2")
			],
		)

	def _customer(self, name):
		return frappe.get_doc(
			{
				"doctype": "Customer",
				"customer_name": name,
				"customer_group": "_Test Customer Group 1",
				"territory": "All Territories",
				"customer_type": "Individual",
			}
		).insert(ignore_permissions=True)

	def test_metaobject_reference_fills_child_table(self):
		"""Each referenced entry becomes a row, its linked fields in the chosen columns."""
		from shopify_integration.shopify import metafields as mf

		self._map_meta_rows("list.metaobject_reference")
		customer = self._customer("_Test Metaobject Rows Customer")

		def entry(number, field1, field2):
			return {
				"id": f"gid://shopify/Metaobject/{number}",
				"type": "test_row",
				"displayName": field1,
				"fields": [{"key": "field1", "value": field1}, {"key": "field2", "value": field2}],
			}

		metafields = {
			"data": {
				"customer": {
					"metafields": {
						"nodes": [
							{
								"namespace": "custom",
								"key": "meta_ref",
								"type": "list.metaobject_reference",
								"value": json.dumps(
									["gid://shopify/Metaobject/1", "gid://shopify/Metaobject/2"]
								),
							}
						]
					}
				}
			}
		}

		def sync(responses):
			responses = iter(responses)

			class FakeGraphQL:
				def execute(self, query, variables=None):
					return json.dumps(next(responses))

			with patch.object(mf, "GraphQL", FakeGraphQL):
				sync_metafields_to_doc(
					"Customer", customer.name, "Customer", 4455, shopify_account=TEST_SHOPIFY_URL
				)
			return frappe.get_all(
				META_ROW_DOCTYPE,
				filters={"parent": customer.name, "parenttype": "Customer"},
				fields=["field1", "field2"],
				order_by="idx asc",
			)

		rows = sync([metafields, metaobjects_response(entry(1, "hello", "10"), entry(2, "world", "20"))])
		self.assertEqual([(r.field1, r.field2) for r in rows], [("hello", 10), ("world", 20)])

		# an edit in Shopify replaces the rows
		rows = sync([metafields, metaobjects_response(entry(1, "hello", "11"), entry(2, "world", "20"))])
		self.assertEqual([(r.field1, r.field2) for r in rows], [("hello", 11), ("world", 20)])

		# a Shopify error keeps the rows instead of wiping them
		rows = sync([metafields, {"errors": [{"message": "throttled"}]}])
		self.assertEqual(len(rows), 2)

	def test_table_target_needs_a_metaobject_reference(self):
		with self.assertRaises(frappe.ValidationError):
			self._map_meta_rows("single_line_text_field")

	def test_table_target_needs_its_metaobject_mapped(self):
		with self.assertRaises(frappe.ValidationError):
			save_metafield_sync(
				TEST_SHOPIFY_URL,
				metafield_rows=[
					{
						"shopify_resource": "Customer",
						"namespace": "custom",
						"key": "meta_ref",
						"shopify_type": "metaobject_reference",
						"erpnext_fieldname": "custom_shopify_meta_rows",
					}
				],
			)

	def test_table_target_needs_a_column(self):
		"""With every column skipped, each sync would empty the table."""
		with self.assertRaises(frappe.ValidationError):
			save_metafield_sync(
				TEST_SHOPIFY_URL,
				metafield_rows=[
					{
						"shopify_resource": "Customer",
						"namespace": "custom",
						"key": "meta_ref",
						"shopify_type": "list.metaobject_reference",
						"metaobject_type": "test_row",
						"erpnext_fieldname": "custom_shopify_meta_rows",
					}
				],
				metaobject_rows=[{"metaobject_type": "test_row", "erpnext_doctype": META_ROW_DOCTYPE}],
			)

	def test_record_doctype_must_take_the_entry_name(self):
		"""A record is found again by the entry's name: a hash-named DocType would get
		a new record for the same entry on every sync."""
		with self.assertRaises(frappe.ValidationError):
			set_metafield_mappings([{"metaobject_type": "test_color", "erpnext_doctype": "ToDo"}])

	def test_entries_of_a_self_naming_doctype_are_never_created(self):
		"""Mappings saved before the check are skipped, not duplicated every hour."""
		from shopify_integration.shopify import metafields as mf

		with self.assertRaises(frappe.ValidationError):
			mf._upsert_metaobject_entry(
				"ToDo",
				{"id": "gid://shopify/Metaobject/9", "display_name": "Test Color #HASH"},
				{},
				shopify_account=TEST_SHOPIFY_URL,
			)

		class FakeGraphQL:
			def execute(self, query, variables=None):
				raise AssertionError("entries of a skipped type must not be read")

		todos = frappe.db.count("ToDo")
		with (
			patch.object(mf, "GraphQL", FakeGraphQL),
			patch.object(mf, "_record_doctypes", return_value={"test_color": "ToDo"}),
			patch.object(mf, "create_shopify_log") as log,
		):
			self.assertEqual(mf.sync_metaobject_entries(TEST_SHOPIFY_URL), [])

		self.assertEqual(frappe.db.count("ToDo"), todos)
		self.assertEqual(log.call_args.kwargs["status"], "Error")

	def test_document_is_locked_while_its_values_are_rewritten(self):
		"""Two syncs of one document (webhook and hourly job) must not both delete
		and re-insert its table rows."""
		from shopify_integration.shopify import metafields as mf

		customer = self._customer("_Test Locked Customer")
		with patch.object(mf.frappe.db, "get_value", wraps=frappe.db.get_value) as get_value:
			mf._write_field_values("Customer", customer.name, {"custom_shopify_loyalty_tier": "Gold"})

		self.assertTrue(get_value.call_args_list[0].kwargs.get("for_update"))
		self.assertEqual(
			frappe.db.get_value("Customer", customer.name, "custom_shopify_loyalty_tier"), "Gold"
		)

	def test_failed_refresh_leaves_no_half_written_document(self):
		"""A document that fails midway is rolled back; the others still refresh."""
		from shopify_integration.shopify import metafields as mf

		set_metafield_mappings(
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"erpnext_fieldname": "custom_shopify_loyalty_tier",
				}
			]
		)
		failing = self._customer("_Test Half Written Customer")
		healthy = self._customer("_Test Healthy Customer")
		response = {
			"data": {
				"nodes": [
					{"id": f"gid://shopify/Customer/{customer_id}", "metafields": {"nodes": []}}
					for customer_id in ("71", "72")
				]
			}
		}

		class FakeGraphQL:
			def execute(self, query, variables=None):
				return json.dumps(response)

		def write(doctype, docname, *args):
			frappe.db.set_value(doctype, docname, "custom_shopify_loyalty_tier", "Written")
			if docname == failing.name:
				raise frappe.ValidationError("table rows could not be written")

		with (
			patch.object(mf, "GraphQL", FakeGraphQL),
			patch.object(mf, "_write_mapped_metafields", side_effect=write),
			patch.object(mf, "create_shopify_log") as log,
		):
			mf._refresh_documents(
				"Customer",
				"Customer",
				[(failing.name, "71"), (healthy.name, "72")],
				shopify_account=TEST_SHOPIFY_URL,
			)

		self.assertIsNone(frappe.db.get_value("Customer", failing.name, "custom_shopify_loyalty_tier"))
		self.assertEqual(
			frappe.db.get_value("Customer", healthy.name, "custom_shopify_loyalty_tier"), "Written"
		)
		self.assertEqual(log.call_count, 1)

	def test_metaobject_field_link_must_be_a_value_field(self):
		self._map_meta_rows()
		sync = frappe.get_doc(SYNC_DOCTYPE, TEST_SHOPIFY_URL)
		sync.metaobject_field_mapping[0].erpnext_fieldname = "not_a_field"
		with self.assertRaises(frappe.ValidationError):
			sync.save(ignore_permissions=True)

	def test_customer_refresh_covers_customers_of_recent_orders(self):
		from shopify_integration.shopify import metafields as mf

		customer = self._customer("_Test Refreshed Customer")
		frappe.db.set_value("Customer", customer.name, "shopify_customer_id", "8899")
		set_metafield_mappings(
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"erpnext_fieldname": "custom_shopify_loyalty_tier",
				}
			]
		)
		recent_order = frappe._dict(name="SO-TEST", customer=customer.name)
		response = {
			"data": {
				"nodes": [
					{
						"id": "gid://shopify/Customer/8899",
						"metafields": {
							"nodes": [{"namespace": "custom", "key": "loyalty_tier", "value": "Silver"}]
						},
					}
				]
			}
		}

		class FakeGraphQL:
			def execute(self, query, variables=None):
				self.__class__.variables = variables
				return json.dumps(response)

		with (
			patch.object(mf, "GraphQL", FakeGraphQL),
			patch.object(mf, "_recent_orders", return_value=[recent_order]),
		):
			mf.refresh_recent_customer_metafields()

		self.assertEqual(FakeGraphQL.variables["keys"], ["custom.loyalty_tier"])
		self.assertEqual(
			frappe.db.get_value("Customer", customer.name, "custom_shopify_loyalty_tier"), "Silver"
		)

	def test_metaobject_edit_refreshes_only_the_documents_referencing_it(self):
		"""Shopify says which resources reference the edited entry; only their
		documents are re-read, not every document with a filled table."""
		from shopify_integration.shopify import metafields as mf

		self._map_meta_rows()
		customers = {}
		for shopify_id in ("4455", "4466"):
			customer = self._customer(f"_Test Metaobject Edit Customer {shopify_id}")
			frappe.db.set_value("Customer", customer.name, "shopify_customer_id", shopify_id)
			frappe.get_doc(
				{
					"doctype": META_ROW_DOCTYPE,
					"parenttype": "Customer",
					"parent": customer.name,
					"parentfield": "custom_shopify_meta_rows",
					"field1": "hello",
					"field2": 10,
				}
			).insert(ignore_permissions=True)
			customers[shopify_id] = customer.name

		referencers = {
			"data": {
				"metaobject": {
					"referencedBy": {
						"nodes": [
							{
								"namespace": "custom",
								"key": "meta_ref",
								"referencer": {"id": "gid://shopify/Customer/4455"},
							},
							{
								"namespace": "custom",
								"key": "unmapped",
								"referencer": {"id": "gid://shopify/Customer/4466"},
							},
						],
						"pageInfo": {"hasNextPage": False},
					}
				}
			}
		}
		customer_metafields = {
			"data": {
				"nodes": [
					{
						"id": "gid://shopify/Customer/4455",
						"metafields": {
							"nodes": [
								{
									"namespace": "custom",
									"key": "meta_ref",
									"type": "metaobject_reference",
									"value": "gid://shopify/Metaobject/1",
								}
							]
						},
					}
				]
			}
		}
		entries = metaobjects_response(
			{
				"id": "gid://shopify/Metaobject/1",
				"type": "test_row",
				"displayName": "hi",
				"fields": [{"key": "field1", "value": "hi"}, {"key": "field2", "value": "10"}],
			}
		)
		responses = iter([referencers, customer_metafields, entries])
		calls = []

		class FakeGraphQL:
			def execute(self, query, variables=None):
				calls.append(variables)
				return json.dumps(next(responses))

		with patch.object(mf, "GraphQL", FakeGraphQL):
			mf.refresh_metaobject_references(TEST_SHOPIFY_URL, "gid://shopify/Metaobject/1")

		self.assertEqual(calls[1]["ids"], ["gid://shopify/Customer/4455"])
		for shopify_id, expected in (("4455", [("hi", 10)]), ("4466", [("hello", 10)])):
			rows = frappe.get_all(
				META_ROW_DOCTYPE, filters={"parent": customers[shopify_id]}, fields=["field1", "field2"]
			)
			self.assertEqual([(r.field1, r.field2) for r in rows], expected)

	def test_table_rows_take_the_documents_docstatus(self):
		"""Rows written under a submitted document must be submitted too."""
		self._map_meta_rows()
		customer = self._customer("_Test Metaobject Docstatus Customer")
		frappe.db.set_value("Customer", customer.name, "docstatus", 1)

		_write_field_values(
			"Customer", customer.name, {"custom_shopify_meta_rows": [{"field1": "a", "field2": 1}]}
		)
		self.assertEqual(
			frappe.get_all(META_ROW_DOCTYPE, filters={"parent": customer.name}, pluck="docstatus"), [1]
		)

	def test_fetch_shopify_definitions_names_the_referenced_metaobject(self):
		"""The page lists metafields and metaobjects from one call; a reference row
		carries the metaobject type its definition points to."""
		from shopify_integration.shopify import metafields as mf

		metaobjects = {
			"data": {
				"metaobjectDefinitions": {
					"nodes": [
						{"id": "gid://shopify/MetaobjectDefinition/7", "name": "Colour", "type": "colour"}
					],
					"pageInfo": {"hasNextPage": False},
				}
			}
		}

		def definitions(nodes):
			return {"data": {"metafieldDefinitions": {"nodes": nodes, "pageInfo": {"hasNextPage": False}}}}

		reference = {
			"namespace": "custom",
			"key": "colour",
			"name": "Colour",
			"type": {"name": "metaobject_reference"},
			"validations": [
				{"name": "metaobject_definition_id", "value": "gid://shopify/MetaobjectDefinition/7"}
			],
		}
		text = {
			"namespace": "custom",
			"key": "note",
			"name": "Note",
			"type": {"name": "single_line_text_field"},
		}
		# Product, Variant, Order, Customer
		responses = iter(
			[metaobjects, definitions([reference]), definitions([]), definitions([text]), definitions([])]
		)

		class FakeGraphQL:
			def execute(self, query, variables=None):
				return json.dumps(next(responses))

		with patch.object(mf, "GraphQL", FakeGraphQL):
			result = mf.fetch_shopify_definitions(TEST_SHOPIFY_URL)

		rows = {row["key"]: row for row in result["metafields"]}
		self.assertEqual(rows["colour"]["shopify_resource"], "Product")
		self.assertEqual(rows["colour"]["metaobject_type"], "colour")
		self.assertIsNone(rows["note"]["metaobject_type"])
		self.assertEqual(result["metaobjects"][0]["type"], "colour")

	def test_number_metafield_may_target_a_number_field(self):
		row = {
			"shopify_resource": "Product",
			"namespace": "custom",
			"key": "pack_size",
			"shopify_type": "number_integer",
			"erpnext_fieldname": "custom_shopify_number",
		}
		set_metafield_mappings([row])
		self.assertEqual(
			get_metafield_mappings("Product", TEST_SHOPIFY_URL)[0]["erpnext_fieldname"],
			"custom_shopify_number",
		)

		# entry names of a metaobject reference are text: a number field cannot take them
		with self.assertRaises(frappe.ValidationError):
			set_metafield_mappings([{**row, "shopify_type": "metaobject_reference"}])

	def test_measurement_in_a_number_field_needs_a_unit(self):
		row = {
			"shopify_resource": "Product",
			"namespace": "custom",
			"key": "length",
			"shopify_type": "dimension",
			"erpnext_fieldname": "custom_shopify_length",
		}
		with self.assertRaises(frappe.ValidationError):
			set_metafield_mappings([row])
		with self.assertRaises(frappe.ValidationError):
			set_metafield_mappings([{**row, "unit": "kg"}])

		set_metafield_mappings([{**row, "unit": "cm"}])
		metafields = [
			{
				"namespace": "custom",
				"key": "length",
				"type": "dimension",
				"value": '{"value": 2, "unit": "m"}',
			}
		]
		self.assertEqual(
			_mapped_field_values(
				"Product", metafields, get_metafield_mappings("Product", TEST_SHOPIFY_URL), TEST_SHOPIFY_URL
			),
			{"custom_shopify_length": 200},
		)

	def test_variant_metafields_go_to_the_variant_item_only(self):
		from shopify_integration.shopify import metafields as mf

		set_metafield_mappings(
			[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "fabric",
					"erpnext_fieldname": "custom_shopify_fabric",
				},
				{
					"shopify_resource": "Variant",
					"namespace": "custom",
					"key": "length",
					"shopify_type": "dimension",
					"erpnext_fieldname": "custom_shopify_length",
					"unit": "cm",
				},
			]
		)
		item_group = frappe.db.get_value("Item Group", {"is_group": 0})
		for item_code, variant_id in (("VARSYNC-TEMPLATE", ""), ("VARSYNC-RED", "901")):
			item = frappe.get_doc(
				{
					"doctype": "Item",
					"item_code": item_code,
					"item_name": item_code,
					"item_group": item_group,
					"stock_uom": "Nos",
				}
			)
			item.flags.from_integration = True
			item.insert(ignore_permissions=True)
			frappe.get_doc(
				{
					"doctype": "Ecommerce Item",
					"integration": "shopify",
					"erpnext_item_code": item_code,
					"integration_item_code": "888",
					"variant_id": variant_id,
					"shopify_account": TEST_SHOPIFY_URL,
				}
			).insert(ignore_permissions=True)

		fabric = {"namespace": "custom", "key": "fabric", "value": "Linen"}
		length = {
			"namespace": "custom",
			"key": "length",
			"type": "dimension",
			"value": '{"value": 3, "unit": "m"}',
		}
		asked = []

		class FakeGraphQL:
			def execute(self, query, variables=None):
				asked.append(variables)
				if "nodes(ids" in query:
					nodes = [{"id": gid, "metafields": {"nodes": [length]}} for gid in variables["ids"]]
					return json.dumps({"data": {"nodes": nodes}})
				return json.dumps({"data": {"product": {"metafields": {"nodes": [fabric]}}}})

		with patch.object(mf, "GraphQL", FakeGraphQL):
			mf.sync_product_metafields("888", shopify_account=TEST_SHOPIFY_URL)

		self.assertIn({"ids": ["gid://shopify/ProductVariant/901"], "keys": ["custom.length"]}, asked)
		for item_code in ("VARSYNC-TEMPLATE", "VARSYNC-RED"):
			self.assertEqual(frappe.db.get_value("Item", item_code, "custom_shopify_fabric"), "Linen")
		self.assertEqual(frappe.db.get_value("Item", "VARSYNC-RED", "custom_shopify_length"), 300)
		self.assertFalse(frappe.db.get_value("Item", "VARSYNC-TEMPLATE", "custom_shopify_length"))

	def _save_shipment_copy(self, **row_changes):
		return save_metafield_sync(
			TEST_SHOPIFY_URL,
			[
				{
					"shopify_resource": "Order",
					"namespace": "custom",
					"key": "shipment",
					"shopify_type": "metaobject_reference",
					"metaobject_type": "shipment_details",
					"copy_fields": 1,
					**row_changes,
				}
			],
			[{"metaobject_type": "shipment_details", "erpnext_doctype": "Sales Order"}],
			[
				{
					"metaobject_type": "shipment_details",
					"field_key": "courier",
					"field_type": "single_line_text_field",
					"erpnext_fieldname": "custom_shopify_courier",
				},
				{
					"metaobject_type": "shipment_details",
					"field_key": "tracking",
					"field_type": "single_line_text_field",
					"erpnext_fieldname": "custom_shopify_tracking",
				},
			],
		)

	def test_single_metaobject_fields_are_copied_into_the_document(self):
		from shopify_integration.shopify import metafields as mf

		self._save_shipment_copy()
		mappings = get_metafield_mappings("Order", TEST_SHOPIFY_URL)
		metafields = [
			{
				"namespace": "custom",
				"key": "shipment",
				"type": "metaobject_reference",
				"value": "gid://shopify/Metaobject/1",
			}
		]
		entry = {
			"type": "shipment_details",
			"display_name": "Shipment #1",
			"fields": {"courier": "DHL", "tracking": None},
			"field_types": {"courier": "single_line_text_field", "tracking": "single_line_text_field"},
		}
		with patch.object(mf, "_fetch_metaobjects", return_value={"gid://shopify/Metaobject/1": entry}):
			values = _mapped_field_values("Order", metafields, mappings, TEST_SHOPIFY_URL)
		# a field the entry leaves empty is cleared
		self.assertEqual(values, {"custom_shopify_courier": "DHL", "custom_shopify_tracking": None})

		# the metafield emptied in Shopify clears every copied field
		self.assertEqual(
			_mapped_field_values("Order", [], mappings, TEST_SHOPIFY_URL, clear_missing=True),
			{"custom_shopify_courier": None, "custom_shopify_tracking": None},
		)
		# its entries are no records of their own: no Sales Order gets created
		self.assertEqual(mf._record_doctypes(TEST_SHOPIFY_URL), {})

	def test_metaobject_field_needs_a_field_of_a_fitting_type(self):
		with self.assertRaises(frappe.ValidationError):
			save_metafield_sync(
				TEST_SHOPIFY_URL,
				[],
				[{"metaobject_type": "shipment_details", "erpnext_doctype": "Sales Order"}],
				[
					{
						"metaobject_type": "shipment_details",
						"field_key": "courier",
						"field_type": "single_line_text_field",
						"erpnext_fieldname": "total_qty",
					}
				],
			)

	def test_copy_fields_needs_a_single_reference_into_its_own_doctype(self):
		with self.assertRaises(frappe.ValidationError):
			self._save_shipment_copy(shopify_type="list.metaobject_reference")
		with self.assertRaises(frappe.ValidationError):
			# copying and storing the reference at once
			self._save_shipment_copy(erpnext_fieldname="custom_shopify_gift_note")
		with self.assertRaises(frappe.ValidationError):
			self._save_shipment_copy(shopify_resource="Customer")

	def mapping(self, key, fieldname, **row):
		return {"namespace": "custom", "key": key, "erpnext_fieldname": fieldname, "copy_fields": 0, **row}

	def test_referenced_records_are_stored_by_label_from_one_call(self):
		from shopify_integration.shopify import metafields as mf

		mappings = [
			self.mapping("photo", "image"),
			self.mapping("related", "custom_shopify_care"),
		]
		metafields = [
			{
				"namespace": "custom",
				"key": "photo",
				"type": "file_reference",
				"value": "gid://shopify/MediaImage/1",
			},
			{
				"namespace": "custom",
				"key": "related",
				"type": "list.product_reference",
				"value": json.dumps(["gid://shopify/Product/2", "gid://shopify/Product/3"]),
			},
		]
		response = {
			"data": {
				"nodes": [
					{"id": "gid://shopify/MediaImage/1", "image": {"url": "https://cdn.shopify.com/a.jpg"}},
					{"id": "gid://shopify/Product/2", "title": "Shirt"},
					None,
				]
			}
		}
		with patch.object(mf, "_execute", return_value=response) as execute:
			values = _mapped_field_values("Product", metafields, mappings, TEST_SHOPIFY_URL)

		execute.assert_called_once()
		query, variables = execute.call_args.args
		self.assertIn("... on MediaImage { image { url } }", query)
		self.assertIn("... on Product { title }", query)
		# only the types present are asked for, so one this API version lacks cannot break the rest
		self.assertNotIn("Page", query)
		self.assertEqual(
			variables["ids"],
			["gid://shopify/MediaImage/1", "gid://shopify/Product/2", "gid://shopify/Product/3"],
		)
		# a deleted product is left out of the list
		self.assertEqual(values, {"image": "https://cdn.shopify.com/a.jpg", "custom_shopify_care": "Shirt"})

	def test_unreadable_referenced_records_keep_the_stored_value(self):
		from shopify_integration.shopify import metafields as mf

		mappings = [self.mapping("photo", "image")]
		metafields = [
			{
				"namespace": "custom",
				"key": "photo",
				"type": "file_reference",
				"value": "gid://shopify/MediaImage/1",
			}
		]
		denied = {
			"data": {"nodes": [None]},
			"errors": [{"message": "Access denied for files field. Required access: `read_files`"}],
		}
		with (
			patch.object(mf, "_execute", return_value=denied),
			patch.object(mf, "create_shopify_log") as log,
		):
			values = _mapped_field_values(
				"Product", metafields, mappings, TEST_SHOPIFY_URL, clear_missing=True
			)

		# never the GID, and nothing cleared: the field keeps what it had
		self.assertEqual(values, {})
		self.assertEqual(log.call_args.kwargs["status"], "Warning")
		self.assertIn("read_files", log.call_args.kwargs["message"])

		with patch.object(
			mf,
			"_execute",
			return_value={"data": {"nodes": [{"id": "gid://shopify/MediaImage/1", "image": None}]}},
		):
			# an image Shopify is still processing has no URL yet
			self.assertEqual(_mapped_field_values("Product", metafields, mappings, TEST_SHOPIFY_URL), {})

	def test_refresh_reads_the_references_of_all_documents_in_one_call(self):
		from shopify_integration.shopify import metafields as mf

		set_metafield_mappings(
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"shopify_type": "page_reference",
					"erpnext_fieldname": "custom_shopify_loyalty_tier",
				}
			]
		)
		fetched = {
			str(i): [
				{
					"namespace": "custom",
					"key": "loyalty_tier",
					"type": "page_reference",
					"value": f"gid://shopify/Page/{i}",
				}
			]
			for i in (1, 2)
		}
		labels = {"gid://shopify/Page/1": "Gold", "gid://shopify/Page/2": "Silver"}
		with (
			patch.object(mf, "_fetch_metafields_bulk", return_value=fetched),
			patch.object(mf, "_fetch_reference_labels", return_value=labels) as fetch_labels,
			patch.object(mf, "_write_field_values") as write,
		):
			mf._refresh_documents(
				"Customer", "Customer", [("C1", "1"), ("C2", "2")], shopify_account=TEST_SHOPIFY_URL
			)

		fetch_labels.assert_called_once()
		self.assertEqual(sorted(fetch_labels.call_args.args[0]), sorted(labels))
		self.assertEqual(
			[c.args for c in write.call_args_list],
			[
				("Customer", "C1", {"custom_shopify_loyalty_tier": "Gold"}),
				("Customer", "C2", {"custom_shopify_loyalty_tier": "Silver"}),
			],
		)

	def test_metaobject_file_fields_are_stored_as_urls(self):
		"""Only mapped fields are looked up: an unmapped file field costs no read and no warning."""
		from shopify_integration.shopify import metafields as mf

		node = {
			"id": "gid://shopify/Metaobject/1",
			"type": "fabric",
			"displayName": "Linen",
			"fields": [
				{"key": "swatch", "type": "file_reference", "value": "gid://shopify/GenericFile/9"},
				{"key": "photo", "type": "file_reference", "value": "gid://shopify/MediaImage/8"},
			],
		}
		labels = {
			"data": {"nodes": [{"id": "gid://shopify/GenericFile/9", "url": "https://cdn.shopify.com/s.pdf"}]}
		}
		with patch.object(mf, "_execute", side_effect=[{"data": {"nodes": [node]}}, labels]) as execute:
			entry = mf._fetch_metaobjects(["gid://shopify/Metaobject/1"], shopify_account=TEST_SHOPIFY_URL)[
				"gid://shopify/Metaobject/1"
			]
			conversion = mf._entry_conversion([entry], {"fabric": {"swatch": "field1"}}, TEST_SHOPIFY_URL)

		self.assertEqual(execute.call_args.args[1], {"ids": ["gid://shopify/GenericFile/9"]})
		values = mf._entry_values(entry, {"swatch": "field1"}, frappe.get_meta(META_ROW_DOCTYPE), conversion)
		self.assertEqual(values, {"field1": "https://cdn.shopify.com/s.pdf"})

	def test_refresh_reads_metaobjects_and_their_labels_once_for_all_documents(self):
		"""Each document used to read its own entries, and each read its labels: two
		calls per document. Now one call reads every entry and one every label."""
		from shopify_integration.shopify import metafields as mf

		self._map_meta_rows("metaobject_reference")
		fetched = {
			str(i): [
				{
					"namespace": "custom",
					"key": "meta_ref",
					"type": "metaobject_reference",
					"value": f"gid://shopify/Metaobject/{i}",
				}
			]
			for i in (1, 2)
		}

		def entry(i):
			return {
				"id": f"gid://shopify/Metaobject/{i}",
				"type": "test_row",
				"displayName": f"Row {i}",
				"fields": [
					{"key": "field1", "type": "file_reference", "value": f"gid://shopify/GenericFile/{i}"},
					{"key": "unmapped", "type": "file_reference", "value": "gid://shopify/GenericFile/99"},
				],
			}

		def label(i):
			return {"id": f"gid://shopify/GenericFile/{i}", "url": f"https://cdn.shopify.com/{i}.pdf"}

		responses = [metaobjects_response(entry(1), entry(2)), {"data": {"nodes": [label(1), label(2)]}}]
		with (
			patch.object(mf, "_fetch_metafields_bulk", return_value=fetched),
			patch.object(mf, "_execute", side_effect=responses) as execute,
			patch.object(mf, "_write_field_values") as write,
		):
			mf._refresh_documents(
				"Customer", "Customer", [("C1", "1"), ("C2", "2")], shopify_account=TEST_SHOPIFY_URL
			)

		self.assertEqual(
			[c.args[1]["ids"] for c in execute.call_args_list],
			[
				["gid://shopify/Metaobject/1", "gid://shopify/Metaobject/2"],
				["gid://shopify/GenericFile/1", "gid://shopify/GenericFile/2"],
			],
		)
		self.assertEqual(
			[c.args for c in write.call_args_list],
			[
				(
					"Customer",
					f"C{i}",
					{
						"custom_shopify_meta_rows": [
							{"field1": f"https://cdn.shopify.com/{i}.pdf", "field2": None}
						]
					},
				)
				for i in (1, 2)
			],
		)

	def test_rejected_label_query_is_asked_again_type_by_type(self):
		"""A query naming a type the API version lacks is rejected whole: the other
		types are read on their own, and only the unknown type keeps its stored value."""
		from shopify_integration.shopify import metafields as mf

		rejected = {"errors": [{"message": "No such type Page, so it can't be a fragment condition"}]}
		product = {"data": {"nodes": [{"id": "gid://shopify/Product/2", "title": "Shirt"}]}}
		with (
			patch.object(mf, "_execute", side_effect=[rejected, rejected, product]) as execute,
			patch.object(mf, "create_shopify_log") as log,
		):
			labels = mf._fetch_reference_labels(
				["gid://shopify/Product/2", "gid://shopify/Page/1"], shopify_account=TEST_SHOPIFY_URL
			)

		self.assertEqual(labels, {"gid://shopify/Product/2": "Shirt"})
		self.assertEqual(
			[c.args[1]["ids"] for c in execute.call_args_list],
			[
				["gid://shopify/Page/1", "gid://shopify/Product/2"],
				["gid://shopify/Page/1"],
				["gid://shopify/Product/2"],
			],
		)
		self.assertNotIn("Product", execute.call_args_list[1].args[0])
		log.assert_called_once()
		self.assertIn("gid://shopify/Page/1", log.call_args.kwargs["message"])

	def test_value_too_long_for_its_field_is_skipped_alone(self):
		"""A 300-character value in a 140-character Data column would make the database
		refuse the document's whole write: that field keeps its value, the others are written."""
		from shopify_integration.shopify import metafields as mf

		mappings = [
			self.mapping("fabric", "custom_shopify_fabric"),
			self.mapping("care", "custom_shopify_care"),
		]
		metafields = [
			{"namespace": "custom", "key": "fabric", "type": "single_line_text_field", "value": "x" * 300},
			{"namespace": "custom", "key": "care", "type": "single_line_text_field", "value": "Hand wash"},
		]
		with patch.object(mf, "create_shopify_log") as log:
			values = _mapped_field_values("Product", metafields, mappings, TEST_SHOPIFY_URL)

		self.assertEqual(values, {"custom_shopify_care": "Hand wash"})
		self.assertEqual(log.call_args.kwargs["status"], "Warning")
		self.assertIn("custom_shopify_fabric", log.call_args.kwargs["message"])
		self.assertIn("300", log.call_args.kwargs["message"])

		exact = [{**metafields[0], "value": "x" * 140}]
		self.assertEqual(
			_mapped_field_values("Product", exact, mappings, TEST_SHOPIFY_URL),
			{"custom_shopify_fabric": "x" * 140},
		)

	def test_mapped_field_deleted_from_the_doctype_is_skipped(self):
		"""Writing a deleted field would fail the document's whole write: it is skipped and
		logged, and the document's other fields still sync."""
		from shopify_integration.shopify import metafields as mf

		mappings = [
			self.mapping("fabric", "custom_shopify_deleted"),
			self.mapping("size", "custom_shopify_deleted_too"),
			self.mapping("care", "custom_shopify_care"),
		]
		metafields = [
			{"namespace": "custom", "key": "fabric", "type": "single_line_text_field", "value": "Linen"},
			{"namespace": "custom", "key": "care", "type": "single_line_text_field", "value": "Hand wash"},
		]
		with patch.object(mf, "create_shopify_log") as log:
			values = _mapped_field_values(
				"Product", metafields, mappings, TEST_SHOPIFY_URL, clear_missing=True
			)

		self.assertEqual(values, {"custom_shopify_care": "Hand wash"})
		messages = [c.kwargs["message"] for c in log.call_args_list]
		self.assertTrue(any("custom_shopify_deleted " in m for m in messages))
		self.assertTrue(any("custom_shopify_deleted_too" in m for m in messages))

		entry = {
			"type": "test_row",
			"display_name": "Row",
			"fields": {"field1": "kept", "gone": "lost"},
			"field_types": {"field1": "single_line_text_field", "gone": "single_line_text_field"},
		}
		with patch.object(mf, "create_shopify_log"):
			row = mf._entry_values(
				entry,
				{"field1": "field1", "gone": "deleted_column"},
				frappe.get_meta(META_ROW_DOCTYPE),
				mf._Conversion(TEST_SHOPIFY_URL),
			)
		self.assertEqual(row, {"field1": "kept"})

	def test_value_of_a_type_changed_in_shopify_is_not_stored(self):
		"""A metafield or metaobject field whose type changed in Shopify after it was mapped
		is skipped and logged, so its field keeps the old value instead of a wrong one."""
		from shopify_integration.shopify import metafields as mf

		mappings = [
			self.mapping("care", "custom_shopify_care", shopify_type="single_line_text_field"),
			self.mapping("fabric", "custom_shopify_fabric", shopify_type="single_line_text_field"),
		]
		metafields = [
			{
				"namespace": "custom",
				"key": "care",
				"type": "list.single_line_text_field",
				"value": json.dumps(["Hand wash"]),
			},
			{"namespace": "custom", "key": "fabric", "type": "single_line_text_field", "value": "Linen"},
		]
		with patch.object(mf, "create_shopify_log") as log:
			values = _mapped_field_values(
				"Product", metafields, mappings, TEST_SHOPIFY_URL, clear_missing=True
			)
		self.assertEqual(values, {"custom_shopify_fabric": "Linen"})
		self.assertIn(
			"custom.care changed from single_line_text_field to list.single_line_text_field",
			log.call_args.kwargs["message"],
		)

		save_metafield_sync(
			TEST_SHOPIFY_URL,
			metafield_rows=[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "meta_ref",
					"shopify_type": "list.metaobject_reference",
					"erpnext_fieldname": "custom_shopify_meta_rows",
				}
			],
			metaobject_rows=[{"metaobject_type": "test_row", "erpnext_doctype": META_ROW_DOCTYPE}],
			metaobject_field_rows=[
				{
					"metaobject_type": "test_row",
					"field_key": "field1",
					"field_type": "single_line_text_field",
					"erpnext_fieldname": "field1",
				},
				{
					"metaobject_type": "test_row",
					"field_key": "field2",
					"field_type": "number_integer",
					"erpnext_fieldname": "field2",
				},
			],
		)
		entry = {
			"type": "test_row",
			"display_name": "Row",
			"fields": {"field1": "7", "field2": "20"},
			"field_types": {"field1": "number_integer", "field2": "number_integer"},
		}
		with patch.object(mf, "create_shopify_log") as log:
			row = mf._entry_values(
				entry,
				{"field1": "field1", "field2": "field2"},
				frappe.get_meta(META_ROW_DOCTYPE),
				mf._Conversion(TEST_SHOPIFY_URL),
			)
		self.assertEqual(list(row), ["field2"])
		self.assertIn("test_row.field1 changed", log.call_args.kwargs["message"])

	def test_item_field_filled_by_another_store_cannot_be_mapped(self):
		"""Two stores writing one Item field would overwrite each other on the Items they share.
		Fields of documents that belong to one store, like Sales Order, can be shared."""
		second_store = self._make_second_store()

		def row(resource, key, fieldname):
			return {
				"shopify_resource": resource,
				"namespace": "custom",
				"key": key,
				"erpnext_fieldname": fieldname,
			}

		set_metafield_mappings([row("Product", "fabric", "custom_shopify_fabric")])
		for resource in ("Product", "Variant"):
			with self.assertRaisesRegex(frappe.ValidationError, "already filled by frappetest.myshopify.com"):
				set_metafield_mappings(
					[row(resource, "material", "custom_shopify_fabric")], shopify_account=second_store
				)

		set_metafield_mappings(
			[
				row("Product", "material", "custom_shopify_care"),
				row("Order", "gift_note", "custom_shopify_gift_note"),
			],
			shopify_account=second_store,
		)
		set_metafield_mappings(
			[
				row("Product", "fabric", "custom_shopify_fabric"),
				row("Order", "gift_note", "custom_shopify_gift_note"),
			]
		)
		with self.assertRaisesRegex(frappe.ValidationError, "already filled by frappetest-second"):
			set_metafield_mappings([row("Product", "fabric", "custom_shopify_care")])

	def test_item_field_copied_from_a_metaobject_counts_as_filled(self):
		second_store = self._make_second_store()
		save_metafield_sync(
			TEST_SHOPIFY_URL,
			metafield_rows=[
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "spec",
					"shopify_type": "metaobject_reference",
					"metaobject_type": "test_spec",
					"copy_fields": 1,
				}
			],
			metaobject_rows=[{"metaobject_type": "test_spec", "erpnext_doctype": "Item"}],
			metaobject_field_rows=[
				{
					"metaobject_type": "test_spec",
					"field_key": "care",
					"erpnext_fieldname": "custom_shopify_care",
				}
			],
		)
		with self.assertRaisesRegex(frappe.ValidationError, "already filled by"):
			set_metafield_mappings(
				[
					{
						"shopify_resource": "Variant",
						"namespace": "custom",
						"key": "care",
						"erpnext_fieldname": "custom_shopify_care",
					}
				],
				shopify_account=second_store,
			)

	def test_item_sold_by_two_stores_keeps_each_stores_values(self):
		"""Each store fills its own fields of an Item they both sell, so neither value is lost."""
		from shopify_integration.shopify import metafields as mf

		second_store = self._make_second_store()

		def fabric_in(fieldname):
			return [
				{
					"shopify_resource": "Product",
					"namespace": "custom",
					"key": "fabric",
					"erpnext_fieldname": fieldname,
				}
			]

		set_metafield_mappings(fabric_in("custom_shopify_fabric"))
		set_metafield_mappings(fabric_in("custom_shopify_care"), shopify_account=second_store)
		self._link_product("8800900", "WEBHOOK-PROD")

		def unlink_second_store():
			for name in frappe.get_all(
				"Ecommerce Item", filters={"integration_item_code": "8800901"}, pluck="name"
			):
				frappe.delete_doc("Ecommerce Item", name, force=True, ignore_permissions=True)

		unlink_second_store()
		self.addCleanup(unlink_second_store)
		frappe.get_doc(
			{
				"doctype": "Ecommerce Item",
				"integration": "shopify",
				"erpnext_item_code": "WEBHOOK-PROD",
				"integration_item_code": "8800901",
				"shopify_account": second_store,
			}
		).insert(ignore_permissions=True)

		self.fake_graphql("single_product_gql")
		mf.handle_product_updated({"id": "8800900"})
		mf.handle_product_updated({"id": "8800901"}, request_id=None, shopify_account=second_store)
		self.assertEqual(
			frappe.db.get_value("Item", "WEBHOOK-PROD", ["custom_shopify_fabric", "custom_shopify_care"]),
			("100% Cotton", "100% Cotton"),
		)

	def test_record_naming_is_checked_only_for_new_mappings(self):
		"""A mapping saved before the check is skipped by the sync; it must not stop the store's other changes."""
		sync = save_metafield_sync(TEST_SHOPIFY_URL)
		sync.append(
			"metaobject_mapping", {"metaobject_type": "test_color", "erpnext_doctype": "ToDo"}
		).db_insert()

		save_metafield_sync(
			TEST_SHOPIFY_URL,
			metafield_rows=[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"erpnext_fieldname": "custom_shopify_loyalty_tier",
				}
			],
			metaobject_rows=[{"metaobject_type": "test_color", "erpnext_doctype": "ToDo"}],
		)
		with self.assertRaisesRegex(frappe.ValidationError, "names its records itself"):
			save_metafield_sync(
				TEST_SHOPIFY_URL,
				metaobject_rows=[
					{"metaobject_type": "test_color", "erpnext_doctype": "ToDo"},
					{"metaobject_type": "test_size", "erpnext_doctype": "Note"},
				],
			)

	def test_money_is_stored_only_in_the_documents_currency(self):
		mappings = [self.mapping("price", "custom_shopify_length")]

		def price(currency_code):
			value = json.dumps({"amount": "12.50", "currency_code": currency_code})
			return [{"namespace": "custom", "key": "price", "type": "money", "value": value}]

		self.assertEqual(
			_mapped_field_values("Product", price("INR"), mappings, TEST_SHOPIFY_URL, currency="INR"),
			{"custom_shopify_length": 12.5},
		)
		# 12.50 USD stored as a rupee amount would be wrong, so the field keeps its value
		with patch("shopify_integration.shopify.metafields.create_shopify_log") as log:
			self.assertEqual(
				_mapped_field_values("Product", price("USD"), mappings, TEST_SHOPIFY_URL, currency="INR"), {}
			)
		# and the Shopify Log says why the field stays empty
		self.assertEqual(log.call_args.kwargs["status"], "Warning")
		self.assertIn("12.50 USD", log.call_args.kwargs["message"])
		self.assertIn("INR", log.call_args.kwargs["message"])

	def test_money_currency_comes_from_the_order_or_the_stores_company(self):
		from shopify_integration.shopify import metafields as mf

		company = frappe.db.get_value(ACCOUNT_DOCTYPE, TEST_SHOPIFY_URL, "company")
		company_currency = frappe.db.get_value("Company", company, "default_currency")
		self.assertTrue(company_currency)
		self.assertEqual(mf._document_currency("Item", "any item", TEST_SHOPIFY_URL), company_currency)
		self.assertEqual(
			mf._document_currency("Customer", "any customer", TEST_SHOPIFY_URL), company_currency
		)
		# an order is in its own currency, not the company's; an unknown one holds no money
		self.assertIsNone(mf._document_currency("Sales Order", "no such order", TEST_SHOPIFY_URL))

		set_metafield_mappings(
			[
				{
					"shopify_resource": "Order",
					"namespace": "custom",
					"key": "deposit",
					"shopify_type": "money",
					"erpnext_fieldname": "custom_shopify_gift_note",
				}
			]
		)
		with patch.object(mf, "_mapped_field_values", return_value={}) as mapped:
			with patch.object(mf, "_document_currency", return_value="EUR") as document_currency:
				mf._write_mapped_metafields("Sales Order", "SO-1", "Order", [], [], TEST_SHOPIFY_URL)
			document_currency.assert_called_once_with("Sales Order", "SO-1", TEST_SHOPIFY_URL)
			self.assertEqual(mapped.call_args.kwargs["currency"], "EUR")
