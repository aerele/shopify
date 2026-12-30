# Copyright (c) 2026, Frappe and Contributors
# See LICENSE

import json
from datetime import date, datetime
from unittest.mock import patch

import frappe
from frappe.tests import UnitTestCase

from shopify_integration.shopify.metafield_values import convert_value, units_of


def field(fieldtype, options=None):
	return frappe._dict(fieldtype=fieldtype, options=options)


def dimension(value, unit):
	return json.dumps({"value": value, "unit": unit})


class TestMetafieldValues(UnitTestCase):
	def test_measurement_into_a_number_field_is_converted_to_the_chosen_unit(self):
		self.assertAlmostEqual(convert_value("dimension", dimension(2.5, "m"), field("Float"), "cm"), 250)
		# newer API versions name units ("INCHES") instead of using codes
		self.assertAlmostEqual(convert_value("dimension", dimension(1, "INCHES"), field("Float"), "cm"), 2.54)
		self.assertAlmostEqual(
			convert_value("weight", json.dumps({"value": 1, "unit": "lb"}), field("Float"), "kg"), 0.45359237
		)

	def test_unknown_unit_gives_no_value_rather_than_a_wrong_one(self):
		self.assertIsNone(convert_value("dimension", dimension(2, "furlong"), field("Float"), "cm"))
		self.assertIsNone(convert_value("dimension", "not json", field("Float"), "cm"))

	def test_measurement_into_a_text_field_is_readable(self):
		self.assertEqual(convert_value("dimension", dimension(2.5, "cm"), field("Data")), "2.5 cm")
		self.assertEqual(convert_value("dimension", dimension(2, "m"), field("Data"), "cm"), "200 cm")

	def test_money(self):
		money = json.dumps({"amount": "5.99", "currency_code": "CAD"})
		self.assertEqual(convert_value("money", money, field("Currency"), currency="CAD"), 5.99)
		self.assertEqual(convert_value("money", money, field("Float"), currency="cad"), 5.99)
		self.assertEqual(convert_value("money", money, field("Data")), "5.99 CAD")

	def test_money_in_another_currency_is_not_stored_as_a_number(self):
		money = json.dumps({"amount": "5.99", "currency_code": "CAD"})
		self.assertIsNone(convert_value("money", money, field("Currency"), currency="INR"))
		# no known currency to check against
		self.assertIsNone(convert_value("money", money, field("Float")))
		self.assertEqual(convert_value("money", money, field("Data"), currency="INR"), "5.99 CAD")

	def test_rich_text_into_a_text_editor_is_safe_html(self):
		rich_text = json.dumps(
			{
				"type": "root",
				"children": [
					{"type": "heading", "level": 2, "children": [{"type": "text", "value": "Care <script>"}]},
					{
						"type": "paragraph",
						"children": [
							{"type": "text", "value": "Wash ", "bold": True},
							{"type": "text", "value": "cold", "italic": True},
							{
								"type": "link",
								"url": "javascript:alert(1)",
								"children": [{"type": "text", "value": " x"}],
							},
							{
								"type": "link",
								"url": 'https://example.com/?a="b"',
								"children": [{"type": "text", "value": " guide"}],
							},
						],
					},
					{
						"type": "list",
						"listType": "unordered",
						"children": [
							{"type": "list-item", "children": [{"type": "text", "value": "no bleach"}]},
							{"type": "list-item", "children": [{"type": "text", "value": "line dry"}]},
						],
					},
				],
			}
		)
		self.assertEqual(
			convert_value("rich_text_field", rich_text, field("Text Editor")),
			"<h2>Care &lt;script&gt;</h2>"
			"<p><strong>Wash </strong><em>cold</em> x"
			'<a href="https://example.com/?a=&quot;b&quot;"> guide</a></p>'
			"<ul><li>no bleach</li><li>line dry</li></ul>",
		)
		self.assertEqual(
			convert_value("rich_text_field", rich_text, field("Small Text")),
			"Care <script>\nWash cold x guide\n- no bleach\n- line dry",
		)

	def test_rich_text_links_to_store_pages_are_completed(self):
		"""Shopify keeps links to the store's own pages as paths; a protocol-relative one may lead anywhere."""

		def link(url, text):
			return {"type": "link", "url": url, "children": [{"type": "text", "value": text}]}

		rich_text = json.dumps(
			{
				"type": "root",
				"children": [
					{
						"type": "paragraph",
						"children": [link("/pages/care", "care"), link("//evil.example/x", " bad")],
					}
				],
			}
		)
		self.assertEqual(
			convert_value(
				"rich_text_field", rich_text, field("Text Editor"), store_url="https://shop.myshopify.com/"
			),
			'<p><a href="https://shop.myshopify.com/pages/care">care</a> bad</p>',
		)
		# with no store to complete it, a path is no address
		self.assertEqual(convert_value("rich_text_field", rich_text, field("Text Editor")), "<p>care bad</p>")

	def test_money_in_another_currency_says_why_it_is_skipped(self):
		skipped = []
		money = json.dumps({"amount": "5.00", "currency_code": "USD"})
		self.assertIsNone(
			convert_value("money", money, field("Currency"), currency="EUR", on_skip=skipped.append)
		)
		self.assertEqual(len(skipped), 1)
		self.assertIn("5.00 USD", skipped[0])
		self.assertIn("EUR", skipped[0])

	def test_rich_text_that_is_not_shopifys_tree_is_kept(self):
		self.assertEqual(convert_value("rich_text_field", "plain words", field("Text Editor")), "plain words")

	def test_references_are_stored_by_label(self):
		labels = {
			"gid://shopify/Product/1": "Shirt",
			"gid://shopify/Product/2": "",
			"gid://shopify/MediaImage/3": "https://cdn.shopify.com/a.jpg",
			"gid://shopify/MediaImage/4": "https://cdn.shopify.com/b.jpg",
		}
		products = json.dumps(["gid://shopify/Product/1", "gid://shopify/Product/2"])
		files = json.dumps(["gid://shopify/MediaImage/3", "gid://shopify/MediaImage/4"])
		self.assertEqual(
			convert_value("product_reference", "gid://shopify/Product/1", field("Data"), references=labels),
			"Shirt",
		)
		# a deleted product drops out of the list
		self.assertEqual(
			convert_value("list.product_reference", products, field("Data"), references=labels), "Shirt"
		)
		self.assertEqual(
			convert_value("list.file_reference", files, field("Small Text"), references=labels),
			"https://cdn.shopify.com/a.jpg\nhttps://cdn.shopify.com/b.jpg",
		)
		self.assertEqual(
			convert_value("list.file_reference", "[]", field("Small Text"), references=labels), ""
		)
		# a record that could not be read keeps the stored value, never shows the GID
		self.assertIsNone(
			convert_value("product_reference", "gid://shopify/Product/9", field("Data"), references=labels)
		)
		self.assertIsNone(convert_value("product_reference", "gid://shopify/Product/1", field("Data")))
		self.assertIsNone(
			convert_value("list.product_reference", "not json", field("Data"), references=labels)
		)

	def test_rating(self):
		rating = json.dumps({"value": "4", "scale_min": "1", "scale_max": "5"})
		# a Rating field stores 0..1
		self.assertAlmostEqual(convert_value("rating", rating, field("Rating")), 0.75)
		self.assertEqual(convert_value("rating", rating, field("Float")), 4)
		self.assertEqual(convert_value("rating", rating, field("Data")), "4 / 5")

	def test_link(self):
		link = json.dumps({"text": "Docs", "url": "https://example.com"})
		self.assertEqual(convert_value("link", link, field("Data")), "Docs")
		self.assertEqual(convert_value("link", link, field("Data", "URL")), "https://example.com")

	def test_list_is_readable_text(self):
		values = json.dumps([{"value": 2, "unit": "cm"}, {"value": 3, "unit": "cm"}])
		self.assertEqual(convert_value("list.dimension", values, field("Small Text")), "2 cm, 3 cm")
		self.assertEqual(convert_value("list.single_line_text_field", '["a", "b"]', field("Data")), "a, b")

	def test_boolean_into_a_check_field(self):
		self.assertEqual(convert_value("boolean", "true", field("Check")), 1)
		self.assertEqual(convert_value("boolean", "false", field("Check")), 0)
		self.assertEqual(convert_value("boolean", "true", field("Data")), "true")

	def test_plain_values_pass_through(self):
		self.assertEqual(convert_value("single_line_text_field", "Cotton", field("Data")), "Cotton")
		self.assertEqual(convert_value("number_integer", "10", field("Int")), "10")

	def test_units_of(self):
		self.assertIn("cm", units_of("dimension"))
		self.assertIn("cm", units_of("list.dimension"))
		self.assertEqual(units_of("money"), ())

	@patch("frappe.utils.data.get_system_timezone", return_value="Asia/Kolkata")
	def test_date_time_is_stored_in_the_site_timezone(self, _timezone):
		self.assertEqual(
			convert_value("date_time", "2024-01-01T10:00:00Z", field("Datetime")),
			datetime(2024, 1, 1, 15, 30),
		)
		self.assertEqual(convert_value("date_time", "2024-01-01T20:00:00Z", field("Date")), date(2024, 1, 2))
		self.assertEqual(
			convert_value("date_time", "2024-01-01T10:00:00Z", field("Data")), "2024-01-01T10:00:00Z"
		)
		self.assertIsNone(convert_value("date_time", "not a date", field("Datetime")))
