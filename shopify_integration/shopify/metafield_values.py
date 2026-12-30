# Copyright (c) 2026, Frappe and Contributors
# See LICENSE

import json
from collections.abc import Callable
from datetime import datetime
from html import escape

from frappe import _
from frappe.utils import cint, convert_utc_to_system_timezone, flt, get_datetime

TEXT_FIELD_TYPES = ("Data", "Small Text", "Text", "Long Text", "Text Editor")
NUMBER_FIELD_TYPES = ("Int", "Float", "Currency", "Percent")

_UNITS = {
	"dimension": {
		"mm": 0.001,
		"cm": 0.01,
		"m": 1.0,
		"in": 0.0254,
		"ft": 0.3048,
		"yd": 0.9144,
	},
	"weight": {
		"g": 0.001,
		"kg": 1.0,
		"oz": 0.028349523125,
		"lb": 0.45359237,
	},
	"volume": {
		"ml": 0.001,
		"cl": 0.01,
		"l": 1.0,
		"m3": 1000.0,
		"us_fl_oz": 0.0295735295625,
		"us_pt": 0.473176473,
		"us_qt": 0.946352946,
		"us_gal": 3.785411784,
		"imp_fl_oz": 0.0284130625,
		"imp_pt": 0.56826125,
		"imp_qt": 1.1365225,
		"imp_gal": 4.54609,
	},
}
_UNIT_ALIASES = {
	"millimeters": "mm",
	"centimeters": "cm",
	"meters": "m",
	"inches": "in",
	"feet": "ft",
	"yards": "yd",
	"grams": "g",
	"kilograms": "kg",
	"ounces": "oz",
	"pounds": "lb",
	"milliliters": "ml",
	"centiliters": "cl",
	"liters": "l",
	"cubic_meters": "m3",
	"fluid_ounces": "us_fl_oz",
	"pints": "us_pt",
	"quarts": "us_qt",
	"gallons": "us_gal",
	"imperial_fluid_ounces": "imp_fl_oz",
	"imperial_pints": "imp_pt",
	"imperial_quarts": "imp_qt",
	"imperial_gallons": "imp_gal",
}

MEASUREMENT_TYPES = frozenset(_UNITS)
_JSON_TYPES = frozenset((*MEASUREMENT_TYPES, "money", "rating", "link"))
LABELED_REFERENCE_TYPES = frozenset(
	(
		"file_reference",
		"product_reference",
		"variant_reference",
		"collection_reference",
		"customer_reference",
		"order_reference",
		"page_reference",
		"product_taxonomy_value_reference",
		"mixed_reference",
	)
)
_SAFE_LINK_SCHEMES = ("http://", "https://", "mailto:")


def units_of(shopify_type: str | None) -> tuple[str, ...]:
	return tuple(_UNITS.get((shopify_type or "").removeprefix("list."), ()))


def convert_value(
	shopify_type: str | None,
	raw,
	df,
	unit: str | None = None,
	*,
	currency: str | None = None,
	references: dict[str, str] | None = None,
	store_url: str | None = None,
	on_skip: Callable[[str], None] | None = None,
):
	"""The value field `df` holds for a raw Shopify value; None when it cannot be read as one.

	`currency` is the one a number field holds money in: an amount in another is not
	stored, and `on_skip` is told why. `references` maps GIDs to their labels, "" for a
	deleted record. `store_url` completes rich text links to the store's own pages."""
	if raw is None or not shopify_type:
		return raw
	fieldtype = df.fieldtype if df else "Data"

	if shopify_type.removeprefix("list.") in LABELED_REFERENCE_TYPES:
		return _reference_text(shopify_type, raw, references)
	if shopify_type == "rich_text_field":
		data = _parse(raw)
		if not isinstance(data, dict):
			return raw
		if fieldtype == "Text Editor":
			return _rich_text_html(data, store_url)
		return _rich_text_plain(data)
	if shopify_type.startswith("list."):
		return _list_as_text(shopify_type.removeprefix("list."), raw, unit)
	if shopify_type == "boolean" and fieldtype == "Check":
		return 1 if str(raw).strip().lower() == "true" else 0
	if shopify_type == "date_time" and fieldtype in ("Datetime", "Date"):
		moment = _system_datetime(raw)
		return moment.date() if moment and fieldtype == "Date" else moment
	if shopify_type not in _JSON_TYPES:
		return raw

	data = _parse(raw)
	if fieldtype == "Rating" and shopify_type == "rating":
		return _rating_fraction(data)
	if shopify_type == "money" and fieldtype in NUMBER_FIELD_TYPES:
		return _money_amount(data, currency, on_skip)
	if fieldtype in NUMBER_FIELD_TYPES:
		return _as_number(shopify_type, data, unit)
	if shopify_type == "link" and isinstance(data, dict) and df and df.options == "URL":
		return data.get("url")
	text = _as_text(shopify_type, data, unit)
	return raw if text is None else text


def _system_datetime(raw) -> datetime | None:
	"""Shopify sends UTC; the database stores the site's local time without a zone."""
	try:
		moment = get_datetime(raw)
	except (TypeError, ValueError):
		return None
	return convert_utc_to_system_timezone(moment).replace(tzinfo=None) if moment else None


def _list_as_text(item_type: str, raw, unit: str | None) -> str:
	items = _parse(raw)
	if not isinstance(items, list):
		return raw
	texts = []
	for item in items:
		text = _as_text(item_type, _parse(item) if item_type in _JSON_TYPES else item, unit)
		if text:
			texts.append(text)
	return ", ".join(texts)


def _rating_fraction(data) -> float | None:
	if not isinstance(data, dict):
		return None
	low, high = flt(data.get("scale_min")), flt(data.get("scale_max"))
	if high <= low:
		return None
	return (flt(data.get("value")) - low) / (high - low)


def reference_gids(shopify_type: str, raw) -> list[str] | None:
	"""The GIDs a reference or list of references points to; None when unreadable."""
	if not shopify_type.startswith("list."):
		return [raw] if raw else []
	gids = _parse(raw or "[]")
	if not isinstance(gids, list) or not all(isinstance(gid, str) for gid in gids):
		return None
	return gids


def _reference_text(shopify_type: str, raw, references: dict[str, str] | None) -> str | None:
	"""The referenced records' labels, files one per line; None while any of them is
	unknown, so the stored value stays rather than turning into a GID."""
	gids = reference_gids(shopify_type, raw)
	if gids is None or any(gid not in (references or {}) for gid in gids):
		return None
	separator = "\n" if shopify_type.endswith("file_reference") else ", "
	return separator.join(label for label in (references[gid] for gid in gids) if label)


def _money_amount(data, currency: str | None, on_skip: Callable[[str], None] | None) -> float | None:
	if not isinstance(data, dict) or data.get("amount") in (None, ""):
		return None
	given = str(data.get("currency_code") or "").upper()
	if not currency or given != currency.upper():
		if on_skip:
			on_skip(
				_("{0} {1} is not in {2}, the currency of the document").format(
					data.get("amount"), given, currency or _("an unknown currency")
				)
			)
		return None
	return flt(data.get("amount"))


def _link_url(url: str, store_url: str | None) -> str | None:
	"""A web or mail address; a path on the store is completed with `store_url`."""
	if url.startswith("/") and not url.startswith("//") and store_url:
		url = store_url.rstrip("/") + url
	return url if url.lower().startswith(_SAFE_LINK_SCHEMES) else None


def _rich_text_html(node: dict, store_url: str | None = None) -> str:
	"""Shopify's rich text tree as HTML: every text escaped, links only to web and mail addresses."""
	kind = node.get("type")
	if kind == "text":
		html = escape(str(node.get("value") or "")).replace("\n", "<br>")
		if node.get("bold"):
			html = f"<strong>{html}</strong>"
		if node.get("italic"):
			html = f"<em>{html}</em>"
		return html

	inner = "".join(_rich_text_html(child, store_url) for child in _children(node))
	if kind == "paragraph":
		return f"<p>{inner}</p>"
	if kind == "heading":
		level = min(max(cint(node.get("level")), 1), 6)
		return f"<h{level}>{inner}</h{level}>"
	if kind == "list":
		tag = "ol" if node.get("listType") == "ordered" else "ul"
		return f"<{tag}>{inner}</{tag}>"
	if kind == "list-item":
		return f"<li>{inner}</li>"
	if kind == "link":
		url = _link_url(str(node.get("url") or "").strip(), store_url)
		if url:
			return f'<a href="{escape(url, quote=True)}">{inner}</a>'
	return inner


def _rich_text_plain(node: dict) -> str:
	kind = node.get("type")
	if kind == "text":
		return str(node.get("value") or "")
	if kind == "list":
		ordered = node.get("listType") == "ordered"
		items = [_rich_text_plain(child) for child in _children(node)]
		return "\n".join(
			f"{number}. {item}" if ordered else f"- {item}" for number, item in enumerate(items, start=1)
		)
	parts = [_rich_text_plain(child) for child in _children(node)]
	if kind == "root":
		return "\n".join(part for part in parts if part)
	return "".join(parts)


def _children(node: dict) -> list[dict]:
	return [child for child in node.get("children") or [] if isinstance(child, dict)]


def _as_number(shopify_type: str, data, unit: str | None) -> float | None:
	if shopify_type in MEASUREMENT_TYPES:
		measured = _measurement(shopify_type, data, unit)
		return measured[0] if measured else None
	if not isinstance(data, dict):
		return None
	if shopify_type == "rating":
		return flt(data.get("value"))
	return None


def _as_text(shopify_type: str, data, unit: str | None) -> str | None:
	if shopify_type in MEASUREMENT_TYPES:
		measured = _measurement(shopify_type, data, unit)
		return f"{_number(measured[0])} {measured[1]}".strip() if measured else None
	if isinstance(data, dict):
		if shopify_type == "money":
			if data.get("amount") in (None, ""):
				return None
			return f"{data['amount']} {data.get('currency_code') or ''}".strip()
		if shopify_type == "rating":
			return f"{_number(data.get('value'))} / {_number(data.get('scale_max'))}"
		if shopify_type == "link":
			return data.get("text") or data.get("url")
	if isinstance(data, dict | list):
		return json.dumps(data)
	return None if data is None else str(data)


def _measurement(kind: str, data, unit: str | None) -> tuple[float, str] | None:
	if not isinstance(data, dict) or data.get("value") in (None, ""):
		return None
	amount, given = flt(data.get("value")), _unit_code(data.get("unit"))
	if not unit:
		return amount, given
	factors = _UNITS[kind]
	if given not in factors or unit not in factors:
		return None
	return amount * factors[given] / factors[unit], unit


def _unit_code(unit) -> str:
	code = str(unit or "").strip().lower()
	return _UNIT_ALIASES.get(code, code)


def _parse(raw):
	if not isinstance(raw, str):
		return raw
	try:
		return json.loads(raw)
	except (TypeError, ValueError):
		return None


def _number(value) -> str:
	return f"{flt(value):g}"
