# Copyright (c) 2026, Frappe and Contributors
# See LICENSE

import json
from unittest.mock import patch

import frappe
from erpnext.controllers.item_variant import copy_attributes_to_variant

from shopify_integration.shopify import metafield_fields
from shopify_integration.shopify.constants import ACCOUNT_DOCTYPE, METAFIELD_FIELD_PREFIX, SYNC_DOCTYPE
from shopify_integration.shopify.metafield_fields import (
	SECTION_FIELDNAME,
	auto_create_fields,
	create_copied_fields,
	create_metafield_field,
	create_metaobject_table,
)
from shopify_integration.shopify.metafields import (
	apply_metafields,
	created_column_type,
	created_field_type,
	target_field_problem,
)

from .utils import TEST_SHOPIFY_URL, TestCase, save_metafield_sync

TOUCHED_DOCTYPES = ("Customer", "Sales Order", "Item")
SPEC_DEFINITION = {
	"id": "gid://shopify/MetaobjectDefinition/1",
	"name": "Fabric Spec",
	"type": "fabric_spec",
	"fields": [
		{"key": "material", "name": "Material", "type": "single_line_text_field"},
		{"key": "weight", "name": "Weight", "type": "weight"},
		{"key": "threads", "name": "Threads", "type": "number_integer"},
		{"key": "name", "name": "Name", "type": "single_line_text_field"},
	],
}
TEST_USER = "shopify-metafield-reader@example.com"
ACCOUNT_MODULE = "shopify_integration.shopify.doctype.shopify_account.shopify_account.ShopifyAccount"


def definitions(*extra_fields):
	definition = {**SPEC_DEFINITION, "fields": [*SPEC_DEFINITION["fields"], *extra_fields]}
	return patch.object(metafield_fields, "_fetch_metaobject_definitions", return_value=[definition])


def drop_created_fields():
	"""Created fields add columns, which commit; leave the next test a clean schema."""
	for doctype in TOUCHED_DOCTYPES:
		for name in frappe.get_all(
			"Custom Field",
			filters={"dt": doctype, "fieldname": ("like", f"{METAFIELD_FIELD_PREFIX}%")},
			pluck="name",
		):
			frappe.delete_doc("Custom Field", name, ignore_permissions=True, force=True)
		columns = [c for c in frappe.db.get_table_columns(doctype) if c.startswith(METAFIELD_FIELD_PREFIX)]
		if columns:
			frappe.db.drop_columns(doctype, columns)
		frappe.clear_cache(doctype=doctype)
	for doctype in frappe.get_all(
		"DocType", filters={"custom": 1, "name": ("like", "Shopify Fabric Spec%")}, pluck="name"
	):
		frappe.delete_doc("DocType", doctype, ignore_permissions=True, force=True)


class TestMetafieldFields(TestCase):
	def setUp(self):
		super().setUp()
		save_metafield_sync(TEST_SHOPIFY_URL)
		drop_created_fields()
		self.addCleanup(drop_created_fields)

	def create(
		self, resource="Customer", key="loyalty_tier", shopify_type="single_line_text_field", **kwargs
	):
		return create_metafield_field(
			resource=resource,
			namespace=kwargs.pop("namespace", "custom"),
			key=key,
			label=kwargs.pop("label", "Loyalty Tier"),
			shopify_type=shopify_type,
			**kwargs,
		)

	def custom_field(self, doctype, fieldname):
		return frappe.get_doc("Custom Field", {"dt": doctype, "fieldname": fieldname})

	def test_field_types_follow_the_shopify_type(self):
		expected = {
			"single_line_text_field": "Data",
			"color": "Data",
			"product_reference": "Data",
			"multi_line_text_field": "Small Text",
			"list.single_line_text_field": "Small Text",
			"url": "Small Text",
			"json": "Small Text",
			"rich_text_field": "Text Editor",
			"number_integer": "Int",
			"number_decimal": "Float",
			"boolean": "Check",
			"date": "Date",
			"date_time": "Datetime",
			"money": "Currency",
			"rating": "Rating",
			"metaobject_reference": "Table",
			"list.metaobject_reference": "Table",
			None: "Data",
		}
		for shopify_type, fieldtype in expected.items():
			self.assertEqual(created_field_type(shopify_type), fieldtype, shopify_type)

	def test_measurement_is_a_number_only_in_a_chosen_unit(self):
		self.assertEqual(created_field_type("weight", "kg"), "Float")
		self.assertEqual(created_field_type("weight"), "Data")
		self.assertEqual(created_column_type("weight"), "Data")
		self.assertEqual(created_column_type("metaobject_reference"), "Data")

	def test_field_is_created_read_only_in_its_own_section(self):
		field = self.create()

		self.assertEqual(field["fieldname"], "shopify_mf_customer_custom_loyalty_tier")
		self.assertEqual(field["fieldtype"], "Data")
		custom_field = self.custom_field("Customer", field["fieldname"])
		self.assertEqual(custom_field.module, "Shopify")
		self.assertEqual((custom_field.read_only, custom_field.no_copy), (1, 1))
		self.assertEqual(custom_field.insert_after, SECTION_FIELDNAME)
		self.assertIn("custom.loyalty_tier", custom_field.description)
		section = self.custom_field("Customer", SECTION_FIELDNAME)
		self.assertEqual((section.fieldtype, section.collapsible), ("Section Break", 1))

		second = self.create(key="tier_since", label="Tier Since", shopify_type="date")
		self.assertEqual(self.custom_field("Customer", second["fieldname"]).insert_after, field["fieldname"])

	def test_sync_accepts_and_fills_a_created_read_only_field(self):
		field = self.create()
		meta = frappe.get_meta("Customer")
		self.assertIsNone(target_field_problem(meta, meta.get_field(field["fieldname"])))

		save_metafield_sync(
			TEST_SHOPIFY_URL,
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"shopify_type": "single_line_text_field",
					"erpnext_fieldname": field["fieldname"],
				}
			],
		)
		customer = {"customer_name": "Gold"}
		apply_metafields(
			customer,
			"Customer",
			[
				{
					"namespace": "custom",
					"key": "loyalty_tier",
					"value": "Gold",
					"type": "single_line_text_field",
				}
			],
			shopify_account=TEST_SHOPIFY_URL,
		)
		self.assertEqual(customer[field["fieldname"]], "Gold")

	def test_read_only_field_of_the_user_is_still_refused(self):
		meta = frappe.get_meta("Customer")
		self.assertTrue(
			target_field_problem(meta, frappe._dict(fieldname="custom_x", read_only=1, is_custom_field=1))
		)

	def test_sales_order_field_can_change_after_submit(self):
		field = self.create(resource="Order", key="gift_note", label="Gift Note")
		self.assertEqual(self.custom_field("Sales Order", field["fieldname"]).allow_on_submit, 1)

	def test_product_and_variant_metafields_get_separate_item_fields(self):
		product = self.create(resource="Product", key="color", label="Color")
		variant = self.create(resource="Variant", key="color", label="Color")
		self.assertEqual(product["fieldname"], "shopify_mf_product_custom_color")
		self.assertEqual(variant["fieldname"], "shopify_mf_variant_custom_color")

	def test_template_item_never_overwrites_a_variant_value(self):
		field = self.create(resource="Variant", key="color", label="Color")["fieldname"]
		template = frappe.new_doc("Item")
		template.set(field, "Template Red")
		variant = frappe.new_doc("Item")
		variant.set(field, "Variant Green")

		copy_attributes_to_variant(template, variant)

		self.assertEqual(variant.get(field), "Variant Green")

	def test_name_taken_by_a_field_of_the_user_gets_a_suffix(self):
		frappe.get_doc(
			{
				"doctype": "Custom Field",
				"dt": "Customer",
				"fieldname": "shopify_mf_customer_custom_loyalty_tier",
				"label": "Their Tier",
				"fieldtype": "Int",
			}
		).insert(ignore_permissions=True)

		field = self.create()

		self.assertEqual(field["fieldname"], "shopify_mf_customer_custom_loyalty_tier_2")
		theirs = self.custom_field("Customer", "shopify_mf_customer_custom_loyalty_tier")
		self.assertEqual((theirs.fieldtype, theirs.read_only, theirs.label), ("Int", 0, "Their Tier"))

	def test_column_left_by_a_deleted_field_is_not_reused(self):
		first = self.create()["fieldname"]
		frappe.delete_doc("Custom Field", f"Customer-{first}", ignore_permissions=True, force=True)
		self.assertIn(first, frappe.db.get_table_columns("Customer"))

		self.assertEqual(self.create()["fieldname"], f"{first}_2")

	def test_same_metafield_reuses_its_field(self):
		first = self.create()
		save_metafield_sync(
			TEST_SHOPIFY_URL,
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "loyalty_tier",
					"shopify_type": "single_line_text_field",
					"erpnext_fieldname": first["fieldname"],
				}
			],
		)

		self.assertEqual(self.create(), first)
		self.assertEqual(
			frappe.db.count(
				"Custom Field", {"dt": "Customer", "fieldname": ("like", "shopify_mf_customer%")}
			),
			1,
		)

	def test_field_another_metafield_uses_is_not_reused(self):
		first = self.create()["fieldname"]
		save_metafield_sync(
			TEST_SHOPIFY_URL,
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"key": "membership",
					"shopify_type": "single_line_text_field",
					"erpnext_fieldname": first,
				}
			],
		)

		self.assertEqual(self.create()["fieldname"], f"{first}_2")

	def _second_store(self) -> str:
		name = "frappetest-second.myshopify.com"
		if not frappe.db.exists(ACCOUNT_DOCTYPE, name):
			frappe.get_doc({"doctype": ACCOUNT_DOCTYPE, "name": name, "shopify_url": name}).db_insert()
		self.addCleanup(frappe.db.delete, SYNC_DOCTYPE, {"name": name})
		self.addCleanup(frappe.db.delete, "Shopify Metafield Mapping", {"parent": name})
		self.addCleanup(frappe.db.delete, ACCOUNT_DOCTYPE, {"name": name})
		return name

	def _create_and_map(self, resource: str, key: str, label: str, shopify_account: str) -> dict:
		field = self.create(resource=resource, key=key, label=label, shopify_account=shopify_account)
		save_metafield_sync(
			shopify_account,
			[
				{
					"shopify_resource": resource,
					"namespace": "custom",
					"key": key,
					"shopify_type": "single_line_text_field",
					"erpnext_fieldname": field["fieldname"],
				}
			],
		)
		return field

	def test_each_store_gets_its_own_item_field_for_the_same_metafield(self):
		"""An Item two stores sell keeps both stores' values: each store's metafield gets its
		own field, labelled with the store when the label is taken, and keeps reusing it."""
		second_store = self._second_store()
		first = self._create_and_map("Product", "weave", "Weave Type", TEST_SHOPIFY_URL)
		second = self._create_and_map("Product", "weave", "Weave Type", second_store)

		self.assertNotEqual(first["fieldname"], second["fieldname"])
		self.assertEqual((first["label"], second["label"]), ("Weave Type", "Weave Type (frappetest-second)"))
		self.assertEqual(
			self.create(resource="Product", key="weave", label="Weave Type", shopify_account=second_store),
			second,
		)
		self.assertEqual(
			self.create(
				resource="Product", key="weave", label="Weave Type", shopify_account=TEST_SHOPIFY_URL
			),
			first,
		)

	def test_stores_share_the_field_of_documents_that_belong_to_one_store(self):
		second_store = self._second_store()
		first = self._create_and_map("Order", "gift_note", "Gift Note", TEST_SHOPIFY_URL)
		second = self._create_and_map("Order", "gift_note", "Gift Note", second_store)
		self.assertEqual(first, second)

	def test_changed_shopify_type_gets_a_new_field(self):
		first = self.create(key="points", shopify_type="number_integer")
		second = self.create(key="points", shopify_type="number_decimal")

		self.assertEqual(first["fieldtype"], "Int")
		self.assertEqual((second["fieldname"], second["fieldtype"]), (f"{first['fieldname']}_2", "Float"))

	def test_long_and_odd_keys_make_valid_distinct_names(self):
		long_key = "a_very_long_metafield_key_that_goes_on_and_on_and_on"
		first = self.create(namespace="$app:reviews", key=f"{long_key}_one", label="One")["fieldname"]
		second = self.create(namespace="$app:reviews", key=f"{long_key}_two", label="Two")["fieldname"]

		self.assertNotEqual(first, second)
		for fieldname in (first, second):
			self.assertLessEqual(len(fieldname), 63)
			self.assertRegex(fieldname, r"^shopify_mf_customer_app_reviews_[a-z0-9_]+$")

	def test_label_already_on_the_form_is_marked_as_shopify(self):
		field = self.create(key="customer_name", label="Customer Name")
		self.assertEqual(field["label"], "Customer Name (Shopify)")

	def test_metaobject_reference_needs_a_table(self):
		with self.assertRaises(frappe.ValidationError):
			self.create(key="spec", shopify_type="metaobject_reference")

	def test_unknown_resource_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			self.create(resource="Collection")

	def test_user_without_customize_rights_cannot_create(self):
		user = frappe.db.get_value("User", {"email": TEST_USER})
		if not user:
			doc = frappe.new_doc("User")
			doc.update({"email": TEST_USER, "first_name": "Metafield Reader"})
			doc.insert(ignore_permissions=True)
			doc.add_roles("Sales User")
			user = doc.name
		frappe.set_user(user)
		self.addCleanup(frappe.set_user, "Administrator")

		with self.assertRaises(frappe.PermissionError):
			self.create()
		self.assertFalse(
			frappe.db.exists("Custom Field", {"dt": "Customer", "fieldname": ("like", "shopify_mf_%")})
		)

	def test_field_created_meanwhile_by_another_request_is_reused(self):
		insert = metafield_fields._insert_field

		def created_elsewhere(*args):
			insert(*args)
			raise frappe.DuplicateEntryError

		with patch.object(metafield_fields, "_insert_field", side_effect=created_elsewhere) as mock:
			field = self.create()

		self.assertEqual(mock.call_count, 1)

		self.assertEqual(field["fieldname"], "shopify_mf_customer_custom_loyalty_tier")

	def test_table_creates_a_child_doctype_with_a_column_per_field(self):
		with definitions():
			table = create_metaobject_table(
				TEST_SHOPIFY_URL, "Customer", "custom", "spec", "Spec", "fabric_spec"
			)

		self.assertEqual((table["fieldtype"], table["options"]), ("Table", "Shopify Fabric Spec"))
		self.assertEqual(table["fieldname"], "shopify_mf_customer_custom_spec")
		child = frappe.get_meta("Shopify Fabric Spec")
		self.assertTrue(child.istable and child.custom)
		self.assertEqual(
			table["columns"],
			{"material": "material", "weight": "weight", "threads": "threads", "name": "field_name"},
		)
		self.assertEqual(
			[(df.fieldname, df.fieldtype) for df in child.fields],
			[("material", "Data"), ("weight", "Data"), ("threads", "Int"), ("field_name", "Data")],
		)

	def test_doctype_of_the_same_name_that_is_not_ours_is_left_alone(self):
		frappe.get_doc(
			{
				"doctype": "DocType",
				"name": "Shopify Fabric Spec",
				"module": "Shopify",
				"custom": 1,
				"fields": [{"fieldname": "title", "label": "Title", "fieldtype": "Data"}],
				"permissions": [{"role": "System Manager", "read": 1}],
			}
		).insert(ignore_permissions=True)

		with definitions():
			table = create_metaobject_table(
				TEST_SHOPIFY_URL, "Customer", "custom", "spec", "Spec", "fabric_spec"
			)

		self.assertEqual(table["options"], "Shopify Fabric Spec 2")
		self.assertEqual([df.fieldname for df in frappe.get_meta("Shopify Fabric Spec").fields], ["title"])

	def test_field_added_in_shopify_adds_a_column(self):
		with definitions():
			create_metaobject_table(TEST_SHOPIFY_URL, "Customer", "custom", "spec", "Spec", "fabric_spec")
		with definitions({"key": "origin", "name": "Origin", "type": "single_line_text_field"}):
			table = create_metaobject_table(
				TEST_SHOPIFY_URL, "Customer", "custom", "spec", "Spec", "fabric_spec"
			)

		self.assertEqual(table["options"], "Shopify Fabric Spec")
		self.assertEqual(table["columns"]["origin"], "origin")
		self.assertTrue(frappe.get_meta("Shopify Fabric Spec").has_field("origin"))

	def map_spec(self, metafield_row, doctype, columns):
		save_metafield_sync(
			TEST_SHOPIFY_URL,
			[
				{
					"shopify_resource": "Customer",
					"namespace": "custom",
					"metaobject_type": "fabric_spec",
					**metafield_row,
				}
			],
			[
				{
					"definition_name": "Fabric Spec",
					"metaobject_type": "fabric_spec",
					"erpnext_doctype": doctype,
				}
			],
			[
				{
					"metaobject_type": "fabric_spec",
					"field_key": key,
					"field_type": "single_line_text_field",
					"erpnext_fieldname": column,
				}
				for key, column in columns.items()
			],
		)

	def test_metaobject_copied_into_the_document_cannot_also_fill_a_table(self):
		with definitions():
			copied = create_copied_fields(
				TEST_SHOPIFY_URL, "Customer", "fabric_spec", json.dumps(["material"])
			)
		self.map_spec(
			{"key": "primary_spec", "shopify_type": "metaobject_reference", "copy_fields": 1},
			"Customer",
			copied,
		)

		with definitions(), self.assertRaises(frappe.ValidationError):
			create_metaobject_table(TEST_SHOPIFY_URL, "Customer", "custom", "spec", "Spec", "fabric_spec")

	def test_metaobject_already_filling_a_table_keeps_filling_it(self):
		with definitions():
			first = create_metaobject_table(
				TEST_SHOPIFY_URL, "Customer", "custom", "spec", "Spec", "fabric_spec"
			)
		self.map_spec(
			{
				"key": "spec",
				"shopify_type": "metaobject_reference",
				"erpnext_fieldname": first["fieldname"],
			},
			first["options"],
			{"material": "material"},
		)

		with definitions():
			second = create_metaobject_table(
				TEST_SHOPIFY_URL, "Customer", "custom", "spec_list", "Specs", "fabric_spec"
			)

		self.assertEqual(second["options"], first["options"])
		self.assertEqual(second["fieldname"], "shopify_mf_customer_custom_spec_list")
		self.assertFalse(frappe.db.exists("DocType", "Shopify Fabric Spec 2"))

	def test_copied_fields_are_created_only_for_the_given_fields(self):
		with definitions():
			created = create_copied_fields(
				TEST_SHOPIFY_URL, "Customer", "fabric_spec", json.dumps(["material", "threads"])
			)

		self.assertEqual(
			created,
			{
				"material": "shopify_mf_fabric_spec_material",
				"threads": "shopify_mf_fabric_spec_threads",
			},
		)
		self.assertEqual(frappe.get_meta("Customer").get_field(created["threads"]).fieldtype, "Int")
		self.assertFalse(frappe.get_meta("Customer").has_field("shopify_mf_fabric_spec_weight"))

	def test_copied_field_that_does_not_exist_in_shopify_is_refused(self):
		with definitions(), self.assertRaises(frappe.ValidationError):
			create_copied_fields(TEST_SHOPIFY_URL, "Customer", "fabric_spec", json.dumps(["colour"]))
		with definitions(), self.assertRaises(frappe.ValidationError):
			create_copied_fields(TEST_SHOPIFY_URL, "Customer", "fabric_spec", json.dumps({"key": "x"}))

	def auto_create(self, *metafields):
		rows = [
			{"namespace": "custom", "definition_name": "", "metaobject_type": "", **m} for m in metafields
		]
		with (
			definitions(),
			patch(f"{ACCOUNT_MODULE}.add_webhooks", lambda self, topics, filters=None: topics),
			patch(f"{ACCOUNT_MODULE}.update_webhook_filters", lambda self, filters: []),
		):
			return auto_create_fields(TEST_SHOPIFY_URL, json.dumps(rows))

	def mapped_fields(self):
		sync = frappe.get_doc("Shopify Metafield Sync", TEST_SHOPIFY_URL)
		return {row.key: row.erpnext_fieldname for row in sync.metafield_mapping}

	def test_auto_create_creates_and_maps_a_field_per_metafield(self):
		result = self.auto_create(
			{"resource": "Customer", "key": "loyalty_tier", "shopify_type": "single_line_text_field"},
			{"resource": "Order", "key": "gift_date", "shopify_type": "date", "definition_name": "Gift Date"},
		)

		self.assertEqual(result["created"], ["loyalty_tier", "Gift Date"])
		self.assertEqual(result["skipped"], [])
		self.assertEqual(
			self.mapped_fields(),
			{
				"loyalty_tier": "shopify_mf_customer_custom_loyalty_tier",
				"gift_date": "shopify_mf_order_custom_gift_date",
			},
		)
		self.assertEqual(
			frappe.get_meta("Sales Order").get_field("shopify_mf_order_custom_gift_date").fieldtype, "Date"
		)

	def test_auto_create_skips_mapped_metafields_and_unknown_metaobjects(self):
		self.auto_create(
			{"resource": "Customer", "key": "loyalty_tier", "shopify_type": "single_line_text_field"}
		)

		result = self.auto_create(
			{"resource": "Customer", "key": "loyalty_tier", "shopify_type": "single_line_text_field"},
			{
				"resource": "Customer",
				"key": "gone",
				"shopify_type": "metaobject_reference",
				"metaobject_type": "deleted_in_shopify",
			},
		)

		self.assertEqual(result["created"], [])
		self.assertEqual([s["label"] for s in result["skipped"]], ["gone"])
		self.assertEqual(list(self.mapped_fields()), ["loyalty_tier"])
		self.assertFalse(frappe.get_meta("Customer").has_field("shopify_mf_customer_custom_gone"))

	def test_auto_create_gives_a_single_metaobject_reference_a_table(self):
		result = self.auto_create(
			{
				"resource": "Customer",
				"key": "spec",
				"shopify_type": "metaobject_reference",
				"metaobject_type": "fabric_spec",
			}
		)

		self.assertEqual((result["created"], result["skipped"]), (["spec"], []))
		self.assertEqual(self.mapped_fields(), {"spec": "shopify_mf_customer_custom_spec"})
		self.assertEqual(
			frappe.get_meta("Customer").get_field("shopify_mf_customer_custom_spec").options,
			"Shopify Fabric Spec",
		)

	def test_auto_create_fills_a_table_with_a_column_per_metaobject_field(self):
		result = self.auto_create(
			{
				"resource": "Customer",
				"key": "specs",
				"shopify_type": "list.metaobject_reference",
				"metaobject_type": "fabric_spec",
			}
		)

		self.assertEqual(result["tables"], ["Shopify Fabric Spec"])
		self.assertEqual(self.mapped_fields(), {"specs": "shopify_mf_customer_custom_specs"})
		sync = frappe.get_doc("Shopify Metafield Sync", TEST_SHOPIFY_URL)
		self.assertEqual(sync.get_metaobject_doctypes(), {"fabric_spec": "Shopify Fabric Spec"})
		self.assertEqual(
			{row.field_key: row.erpnext_fieldname for row in sync.metaobject_field_mapping},
			{"material": "material", "weight": "weight", "threads": "threads", "name": "field_name"},
		)

	def test_auto_create_refuses_a_malformed_selection(self):
		for metafields in ([], {"key": "x"}, [{"resource": "Collection", "key": "x"}], [{"key": ["x"]}]):
			with self.assertRaises(frappe.ValidationError):
				auto_create_fields(TEST_SHOPIFY_URL, json.dumps(metafields))
