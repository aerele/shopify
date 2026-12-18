# Copyright (c) 2021, Frappe and Contributors
# See LICENSE

from unittest import TestCase
from unittest.mock import patch

import frappe
from ecommerce_core.utils.taxation import ITEM_WISE_TAX_KEY
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, nowdate

from shopify_integration.shopify.order import _analyze_all_discounts, get_order_items, get_order_taxes


class TestOrder(IntegrationTestCase):
	def test_sync_with_variants(self):
		pass


class TestTaxInclusiveOrderItems(TestCase):
	"""Tax-inclusive Shopify orders: get_order_items() must back the tax out
	of the item rate, because get_order_taxes() adds the same amounts back as
	"Actual" rows on top of the net total. Keeping the inclusive price as the
	rate counts the tax twice in the grand total."""

	@staticmethod
	def get_items(taxes_included, discount_info=None, **line_item):
		setting = frappe._dict(warehouse="_Test Warehouse - _TC")
		line = {
			"id": "1",
			"product_id": "1",
			"variant_id": "1",
			"name": "Test Item",
			"quantity": 1,
			"price": 120.0,
			"product_exists": True,
			"tax_lines": [{"title": "IGST", "rate": 0.18, "price": 18.31}],
		}
		line.update(line_item)
		with patch("shopify_integration.shopify.order.get_item_code", return_value="ITEM-1"):
			return get_order_items([line], setting, nowdate(), taxes_included, discount_info)

	def test_tax_inclusive_order_excludes_tax_from_rate(self):
		# customer case: Shopify total 120 taxes included, IGST 18.31 inside it
		# (120 * 18/118); ERPNext grand total must stay 120, not 138.31
		items = self.get_items(taxes_included=True)

		self.assertAlmostEqual(items[0]["rate"], 101.69, places=2)
		self.assertAlmostEqual(items[0]["price_list_rate"], 101.69, places=2)

	def test_tax_exclusive_order_keeps_shopify_price(self):
		items = self.get_items(taxes_included=False)

		self.assertAlmostEqual(items[0]["rate"], 120.0, places=2)
		self.assertAlmostEqual(items[0]["price_list_rate"], 120.0, places=2)

	def test_tax_inclusive_with_item_level_discount(self):
		discount_info = {
			"order_level": None,
			"items": {
				"1": {
					"item_id": "1",
					"has_item_level_discount": True,
					"item_discount_type": "fixed_amount",
					"item_discount_value": 20.0,
					"item_discount_amount": 20.0,
				}
			},
		}
		# tax_lines price is for the whole line: 18.31 per unit * 2 = 36.62
		items = self.get_items(
			taxes_included=True,
			discount_info=discount_info,
			quantity=2,
			tax_lines=[{"title": "IGST", "rate": 0.18, "price": 36.62}],
		)

		# net unit price 120 - 36.62/2 = 101.69, then discount 20/2 = 10
		self.assertAlmostEqual(items[0]["rate"], 91.69, places=2)


class TestDiscountAllocation(TestCase):
	"""Test suite for discount allocation - all 6 scenarios"""

	def test_item_level_percentage_discount(self):
		"""Item-level percentage discount only"""
		shopify_order = {
			"discount_applications": [
				{
					"title": "10% Off Shirt",
					"allocation_method": "each",
					"target_selection": "entitled",
					"value_type": "percentage",
					"value": 0.10,
				}
			],
			"line_items": [
				{
					"id": "1",
					"sku": "SHIRT-001",
					"name": "Cotton Shirt",
					"quantity": 2,
					"price": 50.00,
					"product_exists": True,
					"discount_allocations": [{"amount": 10.00, "discount_application_index": 0}],
				}
			],
		}

		result = _analyze_all_discounts(shopify_order)

		self.assertIsNone(result.get("order_level"))
		self.assertEqual(len(result.get("items", {})), 1)

		item_disc = result["items"].get("1")
		self.assertTrue(item_disc["has_item_level_discount"])
		self.assertEqual(item_disc["item_discount_type"], "percentage")
		self.assertEqual(item_disc["item_discount_value"], 0.10)
		self.assertEqual(item_disc["item_discount_amount"], 10.00)

	def test_item_level_fixed_amount_discount(self):
		"""Item-level fixed amount discount only"""
		shopify_order = {
			"discount_applications": [
				{
					"title": "$5 Off Pants",
					"allocation_method": "each",
					"target_selection": "entitled",
					"value_type": "fixed_amount",
					"value": 5.00,
				}
			],
			"line_items": [
				{
					"id": "2",
					"sku": "PANTS-001",
					"name": "Blue Pants",
					"quantity": 1,
					"price": 80.00,
					"product_exists": True,
					"discount_allocations": [{"amount": 5.00, "discount_application_index": 0}],
				}
			],
		}

		result = _analyze_all_discounts(shopify_order)

		self.assertIsNone(result.get("order_level"))
		self.assertEqual(len(result.get("items", {})), 1)

		item_disc = result["items"].get("2")
		self.assertTrue(item_disc["has_item_level_discount"])
		self.assertEqual(item_disc["item_discount_type"], "fixed_amount")
		self.assertEqual(item_disc["item_discount_amount"], 5.00)

	def test_order_level_percentage_discount(self):
		"""Order-level percentage discount only"""
		shopify_order = {
			"discount_applications": [
				{
					"title": "15% Off Entire Order",
					"allocation_method": "across",
					"target_selection": "all",
					"value_type": "percentage",
					"value": 0.15,
				}
			],
			"line_items": [
				{
					"id": "3",
					"sku": "JACKET-001",
					"name": "Leather Jacket",
					"quantity": 1,
					"price": 200.00,
					"product_exists": True,
					"discount_allocations": [{"amount": 30.00, "discount_application_index": 0}],
				},
				{
					"id": "4",
					"sku": "SHOES-001",
					"name": "Running Shoes",
					"quantity": 1,
					"price": 100.00,
					"product_exists": True,
					"discount_allocations": [{"amount": 15.00, "discount_application_index": 0}],
				},
			],
		}

		result = _analyze_all_discounts(shopify_order)

		self.assertIsNotNone(result.get("order_level"))
		self.assertEqual(result["order_level"]["type"], "percentage")
		self.assertEqual(result["order_level"]["value"], 0.15)
		self.assertEqual(len(result.get("items", {})), 0)

	def test_order_level_fixed_amount_discount(self):
		"""Order-level fixed amount discount only"""
		shopify_order = {
			"discount_applications": [
				{
					"title": "$20 Off Order",
					"allocation_method": "across",
					"target_selection": "all",
					"value_type": "fixed_amount",
					"value": 20.00,
				}
			],
			"line_items": [
				{
					"id": "5",
					"sku": "HAT-001",
					"name": "Baseball Cap",
					"quantity": 2,
					"price": 25.00,
					"product_exists": True,
					"discount_allocations": [{"amount": 10.00, "discount_application_index": 0}],
				},
				{
					"id": "6",
					"sku": "SOCKS-001",
					"name": "Sports Socks",
					"quantity": 1,
					"price": 10.00,
					"product_exists": True,
					"discount_allocations": [{"amount": 10.00, "discount_application_index": 0}],
				},
			],
		}

		result = _analyze_all_discounts(shopify_order)

		self.assertIsNotNone(result.get("order_level"))
		self.assertEqual(result["order_level"]["type"], "fixed_amount")
		self.assertEqual(result["order_level"]["value"], 20.00)
		self.assertEqual(len(result.get("items", {})), 0)

	def test_mixed_item_and_order_percentage_discount(self):
		"""Mixed: Item-level + Order-level percentage discounts"""
		shopify_order = {
			"discount_applications": [
				{
					"title": "20% Off Shirts",
					"allocation_method": "each",
					"target_selection": "entitled",
					"value_type": "percentage",
					"value": 0.20,
				},
				{
					"title": "10% Off Entire Order",
					"allocation_method": "across",
					"target_selection": "all",
					"value_type": "percentage",
					"value": 0.10,
				},
			],
			"line_items": [
				{
					"id": "7",
					"sku": "TSHIRT-001",
					"name": "T-Shirt",
					"quantity": 2,
					"price": 40.00,
					"product_exists": True,
					"discount_allocations": [
						{"amount": 16.00, "discount_application_index": 0},
						{"amount": 8.00, "discount_application_index": 1},
					],
				},
				{
					"id": "8",
					"sku": "JEANS-001",
					"name": "Jeans",
					"quantity": 1,
					"price": 60.00,
					"product_exists": True,
					"discount_allocations": [{"amount": 6.00, "discount_application_index": 1}],
				},
			],
		}

		result = _analyze_all_discounts(shopify_order)

		self.assertIsNotNone(result.get("order_level"))
		self.assertEqual(result["order_level"]["type"], "percentage")
		self.assertEqual(result["order_level"]["value"], 0.10)
		self.assertEqual(len(result.get("items", {})), 1)

		item_disc = result["items"].get("7")
		self.assertTrue(item_disc["has_item_level_discount"])
		self.assertEqual(item_disc["item_discount_type"], "percentage")
		self.assertEqual(item_disc["item_discount_value"], 0.20)
		self.assertEqual(item_disc["item_discount_amount"], 16.00)

	def test_mixed_item_and_order_fixed_amount_discount(self):
		"""Mixed: Item-level + Order-level fixed amount discounts"""
		shopify_order = {
			"discount_applications": [
				{
					"title": "$10 Off Each Shirt",
					"allocation_method": "each",
					"target_selection": "entitled",
					"value_type": "fixed_amount",
					"value": 10.00,
				},
				{
					"title": "$15 Off Order",
					"allocation_method": "across",
					"target_selection": "all",
					"value_type": "fixed_amount",
					"value": 15.00,
				},
			],
			"line_items": [
				{
					"id": "9",
					"sku": "SWEATER-001",
					"name": "Wool Sweater",
					"quantity": 1,
					"price": 75.00,
					"product_exists": True,
					"discount_allocations": [
						{"amount": 10.00, "discount_application_index": 0},
						{"amount": 7.50, "discount_application_index": 1},
					],
				},
				{
					"id": "10",
					"sku": "BELT-001",
					"name": "Leather Belt",
					"quantity": 1,
					"price": 35.00,
					"product_exists": True,
					"discount_allocations": [{"amount": 7.50, "discount_application_index": 1}],
				},
			],
		}

		result = _analyze_all_discounts(shopify_order)

		self.assertIsNotNone(result.get("order_level"))
		self.assertEqual(result["order_level"]["type"], "fixed_amount")
		self.assertEqual(result["order_level"]["value"], 15.00)
		self.assertEqual(len(result.get("items", {})), 1)

		item_disc = result["items"].get("9")
		self.assertTrue(item_disc["has_item_level_discount"])
		self.assertEqual(item_disc["item_discount_type"], "fixed_amount")
		self.assertEqual(item_disc["item_discount_amount"], 10.00)


class TestOrderTaxes(TestCase):
	"""get_order_taxes() keeps each item's tax in the internal key that seeds the item-wise breakup."""

	@staticmethod
	def get_taxes(consolidate_taxes=0):
		setting = frappe._dict(cost_center="Main - TC", consolidate_taxes=consolidate_taxes)
		order = {
			"taxes_included": False,
			"shipping_lines": [],
			"line_items": [
				{"id": "1", "tax_lines": [{"title": "CGST", "rate": 0.09, "price": 9.0}]},
				{"id": "2", "tax_lines": [{"title": "CGST", "rate": 0.09, "price": 18.0}]},
			],
		}
		with (
			patch(
				"shopify_integration.shopify.order.get_item_code",
				side_effect=lambda line, _setting: f"ITEM-{line['id']}",
			),
			patch("shopify_integration.shopify.order.get_tax_account_head", return_value="CGST - TC"),
			patch("shopify_integration.shopify.order.get_tax_account_description", return_value=None),
		):
			return list(get_order_taxes(order, setting, []))

	def test_tax_rows_carry_item_wise_breakup(self):
		taxes = self.get_taxes()

		self.assertEqual(
			[tax[ITEM_WISE_TAX_KEY] for tax in taxes], [{"ITEM-1": [9.0, 9.0]}, {"ITEM-2": [9.0, 18.0]}]
		)
		self.assertTrue(all("item_wise_tax_detail" not in tax for tax in taxes))

	def test_consolidated_taxes_merge_item_wise_breakup(self):
		taxes = self.get_taxes(consolidate_taxes=1)

		self.assertEqual(len(taxes), 1)
		self.assertAlmostEqual(taxes[0]["tax_amount"], 27.0)
		self.assertEqual(taxes[0][ITEM_WISE_TAX_KEY], {"ITEM-1": [9.0, 9.0], "ITEM-2": [9.0, 18.0]})

	def test_consolidation_adds_up_the_tax_of_a_sku_on_several_lines(self):
		"""Regression test: a second line of the same SKU replaced the first one's tax in the
		consolidated breakup, so it fell short of the tax row and the order failed to save."""
		setting = frappe._dict(cost_center="Main - TC", consolidate_taxes=1)
		order = {
			"taxes_included": False,
			"shipping_lines": [],
			"line_items": [
				{"id": "1", "tax_lines": [{"title": "CGST", "rate": 0.09, "price": 9.0}]},
				{"id": "2", "tax_lines": [{"title": "CGST", "rate": 0.09, "price": 18.0}]},
			],
		}
		with (
			patch("shopify_integration.shopify.order.get_item_code", return_value="ITEM-1"),
			patch("shopify_integration.shopify.order.get_tax_account_head", return_value="CGST - TC"),
			patch("shopify_integration.shopify.order.get_tax_account_description", return_value=None),
		):
			taxes = list(get_order_taxes(order, setting, []))

		self.assertAlmostEqual(taxes[0]["tax_amount"], 27.0)
		self.assertEqual(taxes[0][ITEM_WISE_TAX_KEY], {"ITEM-1": [9.0, 27.0]})

	def test_shipping_charge_looks_up_its_account_with_the_setting(self):
		"""A shipping charge billed as a tax row resolves its account and description from the setting."""
		setting = frappe._dict(cost_center="Main - TC", consolidate_taxes=0, add_shipping_as_item=0)
		order = {
			"taxes_included": False,
			"line_items": [],
			"shipping_lines": [{"title": "Standard", "price": 50.0, "tax_lines": []}],
		}
		with (
			patch(
				"shopify_integration.shopify.order.get_tax_account_head", return_value="Shipping - TC"
			) as account_head,
			patch(
				"shopify_integration.shopify.order.get_tax_account_description", return_value=None
			) as description,
		):
			taxes = list(get_order_taxes(order, setting, []))

		account_head.assert_called_once_with(order["shipping_lines"][0], setting, charge_type="shipping")
		description.assert_called_once_with(order["shipping_lines"][0], setting)
		self.assertEqual(taxes[0]["account_head"], "Shipping - TC")
		self.assertAlmostEqual(taxes[0]["tax_amount"], 50.0)
