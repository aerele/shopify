import json
from dataclasses import dataclass, replace
from dataclasses import field as dataclass_field
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.model import no_value_fields
from frappe.model.rename_doc import rename_doc
from frappe.utils import add_days, cast, cint, cstr, get_datetime, get_system_timezone, now_datetime
from shopify import GraphQL

from shopify_integration.shopify.connection import temp_shopify_session
from shopify_integration.shopify.constants import (
	ACCOUNT_DOCTYPE,
	CUSTOMER_ID_FIELD,
	ITEM_SELLING_RATE_FIELD,
	METAFIELD_FIELD_PREFIX,
	METAFIELD_REFRESH_TOPICS,
	METAOBJECT_RECORD_DOCTYPE,
	MODULE_NAME,
	ORDER_ACCOUNT_FIELD,
	ORDER_ID_FIELD,
	ORDER_NUMBER_FIELD,
	ORDER_STATUS_FIELD,
	SYNC_DOCTYPE,
)
from shopify_integration.shopify.metafield_values import (
	LABELED_REFERENCE_TYPES,
	MEASUREMENT_TYPES,
	NUMBER_FIELD_TYPES,
	TEXT_FIELD_TYPES,
	convert_value,
	reference_gids,
	units_of,
)
from shopify_integration.shopify.utils import (
	create_shopify_log,
	get_enabled_accounts,
	normalize_shop_url,
	resolve_account,
)

RESERVED_FIELDNAMES = frozenset(
	(
		CUSTOMER_ID_FIELD,
		ORDER_ID_FIELD,
		ORDER_NUMBER_FIELD,
		ORDER_STATUS_FIELD,
		ORDER_ACCOUNT_FIELD,
		ITEM_SELLING_RATE_FIELD,
	)
)

RESOURCE_TO_DOCTYPE = {
	"Product": "Item",
	"Variant": "Item",
	"Order": "Sales Order",
	"Customer": "Customer",
}
STORE_FIELD_DOCTYPES = frozenset({"Item"})
_GRAPHQL_RESOURCES = {
	"Product": "product",
	"Variant": "productVariant",
	"Order": "order",
	"Customer": "customer",
}
_GID_TYPES = {"Variant": "ProductVariant"}
_GID_TYPE_RESOURCES = {_GID_TYPES.get(resource, resource): resource for resource in _GRAPHQL_RESOURCES}
_METAFIELD_OWNER_TYPES = {
	"Product": "PRODUCT",
	"Variant": "PRODUCTVARIANT",
	"Order": "ORDER",
	"Customer": "CUSTOMER",
}
_UPDATED_RESOURCE_DOCTYPES = {
	"Order": ("Sales Order", ORDER_ID_FIELD),
	"Customer": ("Customer", CUSTOMER_ID_FIELD),
}

METAOBJECT_REFERENCE_TYPES = frozenset(("metaobject_reference", "list.metaobject_reference"))
VALUE_FIELD_TYPES = (*TEXT_FIELD_TYPES, *NUMBER_FIELD_TYPES, "Check", "Date", "Datetime")
_SCALAR_FIELD_TYPES = {
	"number_integer": NUMBER_FIELD_TYPES,
	"number_decimal": NUMBER_FIELD_TYPES,
	"boolean": ("Check",),
	"date": ("Date",),
	"date_time": ("Datetime", "Date"),
	**{kind: ("Float", "Int") for kind in MEASUREMENT_TYPES},
	"money": ("Currency", "Float"),
	"rating": ("Rating", "Float"),
	"file_reference": ("Attach", "Attach Image"),
}
_CHOICE_FIELD_TYPES = {
	"single_line_text_field": ("Link", "Select"),
	"number_integer": ("Link", "Select"),
}

_CREATED_FIELD_TYPES = {
	"multi_line_text_field": "Small Text",
	"rich_text_field": "Text Editor",
	"number_integer": "Int",
	"number_decimal": "Float",
	"boolean": "Check",
	"date": "Date",
	"date_time": "Datetime",
	"money": "Currency",
	"rating": "Rating",
	"url": "Small Text",
	"link": "Small Text",
	"json": "Small Text",
	"file_reference": "Attach",
}

_PAGE_SIZE = 100
_NODES_LIMIT = 250
_BULK_FETCH_SIZE = 50
_PRODUCT_CHECK_OVERLAP = timedelta(minutes=10)
_FIRST_PRODUCT_CHECK = timedelta(days=1)

_UPDATED_PRODUCTS_QUERY = """
query updatedProducts($query: String!, $first: Int!, $after: String) {
	products(first: $first, after: $after, query: $query) {
		nodes {
			id
		}
		pageInfo {
			hasNextPage
			endCursor
		}
	}
}
"""

_METAFIELDS_QUERY = """
query metafields($id: ID!, $keys: [String!]) {
	%(resource)s(id: $id) {
		metafields(first: 250, keys: $keys) {
			nodes {
				namespace
				key
				value
				type
			}
		}
	}
}
"""

_NODES_METAFIELDS_QUERY = """
query nodesMetafields($ids: [ID!]!, $keys: [String!]) {
	nodes(ids: $ids) {
		id
		... on HasMetafields {
			metafields(first: 250, keys: $keys) {
				nodes {
					namespace
					key
					value
					type
				}
			}
		}
	}
}
"""

_METAFIELD_DEFINITIONS_QUERY = """
query metafieldDefinitions($ownerType: MetafieldOwnerType!, $first: Int!, $after: String) {
	metafieldDefinitions(ownerType: $ownerType, first: $first, after: $after) {
		nodes {
			namespace
			key
			name
			type {
				name
			}
			validations {
				name
				value
			}
		}
		pageInfo {
			hasNextPage
			endCursor
		}
	}
}
"""

_METAOBJECTS_QUERY = """
query metaobjects($ids: [ID!]!) {
	nodes(ids: $ids) {
		id
		... on Metaobject {
			type
			displayName
			fields {
				key
				value
				type
			}
		}
	}
}
"""

_REFERENCE_LABEL_FIELDS = {
	"MediaImage": "image { url }",
	"GenericFile": "url",
	"Video": "sources { url }",
	"Model3d": "sources { url }",
	"Product": "title",
	"ProductVariant": "displayName",
	"Collection": "title",
	"Customer": "displayName",
	"Order": "name",
	"Page": "title",
	"TaxonomyValue": "name",
	"Metaobject": "displayName",
}

_METAOBJECT_DEFINITIONS_QUERY = """
query metaobjectDefinitions($first: Int!, $after: String) {
	metaobjectDefinitions(first: $first, after: $after) {
		nodes {
			id
			name
			type
			fieldDefinitions {
				key
				name
				type {
					name
				}
			}
		}
		pageInfo {
			hasNextPage
			endCursor
		}
	}
}
"""

_METAOBJECT_ENTRIES_QUERY = """
query metaobjectEntries($type: String!, $first: Int!, $after: String) {
	metaobjects(type: $type, first: $first, after: $after) {
		nodes {
			id
			type
			displayName
			fields {
				key
				value
				type
			}
		}
		pageInfo {
			hasNextPage
			endCursor
		}
	}
}
"""

_METAOBJECT_REFERENCERS_QUERY = """
query metaobjectReferencers($id: ID!, $first: Int!, $after: String) {
	metaobject(id: $id) {
		referencedBy(first: $first, after: $after) {
			nodes {
				namespace
				key
				referencer {
					... on Node {
						id
					}
				}
			}
			pageInfo {
				hasNextPage
				endCursor
			}
		}
	}
}
"""


def _execute(query: str, variables: dict) -> dict:
	return json.loads(GraphQL().execute(query, variables))


def _log_graphql_error(method: str, message: str, response: dict, shopify_account: str | None = None) -> None:
	create_shopify_log(
		status="Error",
		method=f"shopify_integration.shopify.metafields.{method}",
		message=message,
		response_data=response,
		exception=response.get("errors"),
		shopify_account=shopify_account,
	)


def _paginate(query: str, variables: dict, path: tuple[str, ...], *, method: str, message: str) -> list[dict]:
	"""Every node of the connection at `path` of a paginated query; on an error, the nodes read so far."""
	return _read_pages(query, variables, path, method=method, message=message)[0]


def _read_pages(
	query: str, variables: dict, path: tuple[str, ...], *, method: str, message: str
) -> tuple[list[dict], bool]:
	"""The nodes of every page, and whether all pages were read."""
	nodes, cursor = [], None
	while True:
		response = _execute(query, {**variables, "first": _PAGE_SIZE, "after": cursor})
		if response.get("errors"):
			_log_graphql_error(method, message, response)
			return nodes, False
		data = response.get("data") or {}
		for field in path:
			data = data.get(field) or {}
		nodes += data.get("nodes") or []
		page_info = data.get("pageInfo") or {}
		if not page_info.get("hasNextPage"):
			return nodes, True
		cursor = page_info.get("endCursor")


def _gid(resource: str, resource_id) -> str:
	return f"gid://shopify/{_GID_TYPES.get(resource, resource)}/{resource_id}"


def get_sync_doc(shopify_account: str | None):
	if not shopify_account or not frappe.db.exists(SYNC_DOCTYPE, shopify_account):
		return None
	return frappe.get_cached_doc(SYNC_DOCTYPE, shopify_account)


def get_metafield_mappings(resource: str, shopify_account: str) -> list[dict]:
	sync = get_sync_doc(shopify_account)
	if not sync:
		return []
	return [
		{
			"namespace": row.namespace,
			"key": row.key,
			"erpnext_fieldname": row.erpnext_fieldname,
			"shopify_type": row.shopify_type,
			"metaobject_type": row.metaobject_type,
			"unit": row.unit,
			"copy_fields": cint(row.copy_fields),
		}
		for row in sync.metafield_mapping
		if row.shopify_resource == resource and (row.erpnext_fieldname or row.copy_fields)
	]


def store_fields_of_other_stores(doctype: str, shopify_account: str) -> dict[str, str]:
	"""{fieldname: store} of the `doctype` fields other stores write: a document several
	stores share keeps one store's values per field, or the stores would overwrite each other."""
	resources = [resource for resource, target in RESOURCE_TO_DOCTYPE.items() if target == doctype]
	stores = {}
	for row in frappe.get_all(
		"Shopify Metafield Mapping",
		filters={
			"parenttype": SYNC_DOCTYPE,
			"parent": ("!=", shopify_account),
			"shopify_resource": ("in", resources),
			"erpnext_fieldname": ("is", "set"),
		},
		fields=["parent", "erpnext_fieldname"],
		order_by="parent",
	):
		stores.setdefault(row.erpnext_fieldname, row.parent)

	filled = {
		(row.parent, row.metaobject_type)
		for row in frappe.get_all(
			"Shopify Metaobject Mapping",
			filters={
				"parenttype": SYNC_DOCTYPE,
				"parent": ("!=", shopify_account),
				"erpnext_doctype": doctype,
			},
			fields=["parent", "metaobject_type"],
		)
	}
	if filled:
		for row in frappe.get_all(
			"Shopify Metaobject Field Mapping",
			filters={
				"parenttype": SYNC_DOCTYPE,
				"parent": ("in", {parent for parent, _type in filled}),
				"erpnext_fieldname": ("is", "set"),
			},
			fields=["parent", "metaobject_type", "erpnext_fieldname"],
			order_by="parent",
		):
			if (row.parent, row.metaobject_type) in filled:
				stores.setdefault(row.erpnext_fieldname, row.parent)
	return stores


def get_metaobject_doctypes(shopify_account: str) -> dict[str, str]:
	sync = get_sync_doc(shopify_account)
	return sync.get_metaobject_doctypes() if sync else {}


def get_metaobject_field_maps(shopify_account: str, doctype: str | None = None) -> dict[str, dict[str, str]]:
	"""{metaobject type: {Shopify field key: ERPNext fieldname}} of mapped metaobjects."""
	sync = get_sync_doc(shopify_account)
	if not sync:
		return {}
	doctypes = sync.get_metaobject_doctypes()
	field_maps = {}
	for row in sync.metaobject_field_mapping:
		mapped_doctype = doctypes.get(row.metaobject_type)
		if row.erpnext_fieldname and mapped_doctype and doctype in (None, mapped_doctype):
			field_maps.setdefault(row.metaobject_type, {})[row.field_key] = row.erpnext_fieldname
	return field_maps


def get_metafield_refresh_topics(mapping_rows=None, shopify_account: str | None = None) -> list[str]:
	if mapping_rows is None:
		sync = get_sync_doc(shopify_account)
		mapping_rows = sync.get_mapped_resources() if sync else []
	topics = set()
	for row in mapping_rows:
		topics.update(METAFIELD_REFRESH_TOPICS.get(row.shopify_resource, []))
	return list(topics)


def get_metafield_webhook_filters(shopify_account: str | None = None, sync=None) -> dict[str, str]:
	"""Shopify only delivers metaobject webhooks for the metaobject types a subscription names."""
	sync = sync or get_sync_doc(shopify_account)
	metaobject_types = sorted(sync.get_metaobject_doctypes()) if sync else []
	if not metaobject_types:
		return {}
	webhook_filter = " OR ".join(f"type:{metaobject_type}" for metaobject_type in metaobject_types)
	return {topic: webhook_filter for topic in METAFIELD_REFRESH_TOPICS["Metaobject"]}


def target_field_types(shopify_type: str | None) -> tuple[str, ...]:
	"""Field types a metafield can be stored in. Link and Select take plain values
	only: a JSON-shaped value never names a record or an option."""
	if shopify_type == "metaobject_reference":
		return (*TEXT_FIELD_TYPES, "Link", "Table")
	if shopify_type == "list.metaobject_reference":
		return (*TEXT_FIELD_TYPES, "Table")
	if not shopify_type:
		return (*VALUE_FIELD_TYPES, "Link", "Select")
	return (
		*TEXT_FIELD_TYPES,
		*_SCALAR_FIELD_TYPES.get(shopify_type, ()),
		*_CHOICE_FIELD_TYPES.get(shopify_type, ()),
	)


def metaobject_field_types(shopify_type: str | None) -> tuple[str, ...]:
	"""Field types a metaobject field can be stored in: values only, and
	measurements as text, since a metaobject field has no unit."""
	has_unit = bool(units_of(shopify_type))
	return tuple(
		fieldtype
		for fieldtype in target_field_types(shopify_type)
		if fieldtype not in ("Table", "Link", "Select") and not (has_unit and fieldtype in NUMBER_FIELD_TYPES)
	)


def created_field_type(shopify_type: str | None, unit: str | None = None) -> str:
	"""The field type created for a metafield. Measurements are numbers only in a
	chosen unit; otherwise they keep Shopify's text, such as "10 cm"."""
	shopify_type = shopify_type or ""
	if shopify_type in METAOBJECT_REFERENCE_TYPES:
		return "Table"
	if shopify_type.startswith("list."):
		return "Small Text"
	if shopify_type in MEASUREMENT_TYPES:
		return "Float" if unit else "Data"
	return _CREATED_FIELD_TYPES.get(shopify_type, "Data")


def created_column_type(shopify_type: str | None) -> str:
	"""The field type created for a metaobject field, which has no unit or nested table."""
	fieldtype = created_field_type(shopify_type)
	return fieldtype if fieldtype in metaobject_field_types(shopify_type) else "Data"


def target_field_problem(meta, df) -> str | None:
	"""Why a sync may not write the field, or None. Syncs write past validation,
	so fields ERPNext fills or relies on are off limits."""
	is_custom = df.get("is_custom_field")
	if df.fieldtype == "Table":
		return None if is_custom else _("standard tables cannot be synced")
	if df.fieldtype in no_value_fields:
		return _("holds no value")
	if df.fieldname in RESERVED_FIELDNAMES:
		return _("is used by the Shopify integration")
	if (
		(df.read_only and not is_created_field(df))
		or (df.fetch_from and not df.fetch_if_empty)
		or df.unique
		or df.set_only_once
		or meta.autoname == f"field:{df.fieldname}"
	):
		return _("is filled in by ERPNext")
	if meta.is_submittable and not is_custom and not df.allow_on_submit:
		return _("cannot change once the {0} is submitted").format(_(meta.name))
	return None


def is_created_field(df) -> bool:
	"""Whether the integration created the field for a metafield: read-only, since only a sync fills it."""
	return bool(df.get("is_custom_field")) and cstr(df.fieldname).startswith(METAFIELD_FIELD_PREFIX)


def _target_fields(doctype: str) -> list[dict]:
	meta = frappe.get_meta(doctype)
	return [
		{
			"fieldname": df.fieldname,
			"label": df.label,
			"fieldtype": df.fieldtype,
			"options": df.options,
			"problem": target_field_problem(meta, df),
		}
		for df in meta.fields
		if df.fieldtype == "Table" or df.fieldtype not in no_value_fields
	]


@frappe.whitelist(methods=["GET"])
def get_all_target_fields() -> dict[str, list[dict]]:
	frappe.has_permission(SYNC_DOCTYPE, "read", throw=True)
	return {resource: _target_fields(doctype) for resource, doctype in RESOURCE_TO_DOCTYPE.items()}


@frappe.whitelist(methods=["GET"])
def fetch_shopify_definitions(shopify_account: str) -> dict:
	"""A store's metafield and metaobject definitions, and the field types each
	Shopify type fits, for its mapping page."""
	frappe.has_permission(SYNC_DOCTYPE, "read", throw=True)
	if not shopify_account:
		frappe.throw(_("Select a Shopify Account first"))
	if not frappe.db.get_value(ACCOUNT_DOCTYPE, shopify_account, "enable_shopify"):
		frappe.throw(_("Shopify Account {0} is not enabled").format(shopify_account))

	metaobjects = _fetch_metaobject_definitions(shopify_account=shopify_account) or []
	type_by_id = {metaobject["id"]: metaobject["type"] for metaobject in metaobjects}
	metafields = _fetch_metafield_definitions(type_by_id, shopify_account=shopify_account) or []
	return {
		"metafields": metafields,
		"metaobjects": metaobjects,
		"field_rules": _field_rules(shopify_account, metafields, metaobjects),
	}


def _field_rules(shopify_account: str, metafields: list[dict], metaobjects: list[dict]) -> dict[str, dict]:
	types = {""}
	types.update(row["shopify_type"] or "" for row in metafields)
	types.update(field["type"] or "" for metaobject in metaobjects for field in metaobject["fields"])
	sync = get_sync_doc(shopify_account)
	if sync:
		types.update(row.shopify_type or "" for row in sync.metafield_mapping)
		types.update(row.field_type or "" for row in sync.metaobject_field_mapping)
	return {shopify_type: _field_rule(shopify_type) for shopify_type in types}


def _field_rule(shopify_type: str) -> dict:
	field_types = target_field_types(shopify_type)
	units = units_of(shopify_type)
	return {
		"field_types": field_types,
		"metaobject_field_types": metaobject_field_types(shopify_type),
		"units": units,
		"unit_field_types": [t for t in field_types if t in NUMBER_FIELD_TYPES] if units else [],
		"created_field_type": created_field_type(shopify_type),
		"created_unit_field_type": created_field_type(shopify_type, units[0]) if units else None,
	}


@temp_shopify_session
def _fetch_metafield_definitions(type_by_id: dict[str, str], *, shopify_account: str) -> list[dict]:
	rows = []
	for resource, owner_type in _METAFIELD_OWNER_TYPES.items():
		nodes = _paginate(
			_METAFIELD_DEFINITIONS_QUERY,
			{"ownerType": owner_type},
			("metafieldDefinitions",),
			method="fetch_shopify_definitions",
			message=_("Failed to fetch {0} metafield definitions from Shopify").format(resource),
		)
		for node in nodes:
			rows.append(
				{
					"shopify_resource": resource,
					"namespace": node.get("namespace"),
					"key": node.get("key"),
					"definition_name": node.get("name"),
					"shopify_type": (node.get("type") or {}).get("name"),
					"metaobject_type": type_by_id.get(_metaobject_definition_id(node)),
				}
			)
	return rows


def _metaobject_definition_id(node: dict) -> str | None:
	for validation in node.get("validations") or []:
		if validation.get("name") == "metaobject_definition_id":
			return validation.get("value")
	return None


@temp_shopify_session
def _fetch_metaobject_definitions(*, shopify_account: str) -> list[dict]:
	nodes = _paginate(
		_METAOBJECT_DEFINITIONS_QUERY,
		{},
		("metaobjectDefinitions",),
		method="fetch_shopify_definitions",
		message=_("Failed to fetch metaobject definitions from Shopify"),
	)
	return [
		{
			"id": node.get("id"),
			"name": node.get("name"),
			"type": node.get("type"),
			"fields": [
				{"key": f.get("key"), "name": f.get("name"), "type": (f.get("type") or {}).get("name")}
				for f in node.get("fieldDefinitions") or []
			],
		}
		for node in nodes
	]


def _metaobject_entry(node: dict) -> dict:
	fields = node.get("fields") or []
	return {
		"id": node.get("id"),
		"type": node.get("type"),
		"display_name": node.get("displayName"),
		"fields": {f.get("key"): f.get("value") for f in fields},
		"field_types": {f.get("key"): f.get("type") for f in fields},
	}


@dataclass(frozen=True)
class _Conversion:
	"""How a store's Shopify values become field values: the currency money fields
	hold, the labels of referenced records and the referenced metaobject entries,
	None when they could not be read. Labels and entries are read once for many documents."""

	shopify_account: str
	currency: str | None = None
	labels: dict[str, str] = dataclass_field(default_factory=dict)
	entries: dict[str, dict] | None = dataclass_field(default_factory=dict)

	def value(self, shopify_type: str | None, raw, df, unit: str | None = None):
		"""The value `df` takes, or None when it cannot take it; a value Shopify has
		but the field cannot hold is logged, since the field then keeps its old value."""
		problems = []
		value = convert_value(
			shopify_type,
			raw,
			df,
			unit,
			currency=self.currency,
			references=self.labels,
			store_url=_store_url(self.shopify_account),
			on_skip=problems.append,
		)
		max_length = _max_length(df)
		if isinstance(value, str) and max_length and len(value) > max_length:
			problems.append(_("{0} characters are more than the {1} it holds").format(len(value), max_length))
		if not problems:
			return value
		create_shopify_log(
			status="Warning",
			method="shopify_integration.shopify.metafields._Conversion.value",
			message=_("A Shopify value was not stored in field {0} of {1}: {2}").format(
				df.fieldname, _(df.parent), "; ".join(problems)
			),
			shopify_account=self.shopify_account,
		)
		return None


def _max_length(df) -> int:
	"""The characters a field's column holds; 0 when its type has no limit."""
	column = frappe.db.type_map.get(df.fieldtype) if df else None
	if not column or column[0] != "varchar":
		return 0
	return cint(df.get("length")) or cint(column[1])


def _store_url(shopify_account: str) -> str | None:
	shop = normalize_shop_url(frappe.get_cached_value(ACCOUNT_DOCTYPE, shopify_account, "shopify_url"))
	return f"https://{shop}" if shop else None


def _read_conversion(
	metafields: list[dict] | None, mappings: list[dict], shopify_account: str
) -> _Conversion:
	"""The metaobject entries and record labels the mapped metafields need, one call for each."""
	mapped = {(row["namespace"], row["key"]) for row in mappings}
	metaobject_gids = [
		gid
		for metafield in metafields or []
		if metafield.get("type") in METAOBJECT_REFERENCE_TYPES
		and (metafield.get("namespace"), _plain_key(metafield)) in mapped
		for gid in _reference_gids(metafield) or []
	]
	entries = _fetch_metaobjects(metaobject_gids, shopify_account=shopify_account) if metaobject_gids else {}
	gids = _labeled_reference_gids(metafields, mappings) + _entry_reference_gids(
		(entries or {}).values(), get_metaobject_field_maps(shopify_account)
	)
	labels = _fetch_reference_labels(gids, shopify_account=shopify_account) if gids else {}
	return _Conversion(shopify_account, labels=labels, entries=entries)


def _entry_conversion(
	entries: list[dict], field_maps: dict[str, dict[str, str]], shopify_account: str
) -> _Conversion:
	"""The conversion for metaobject entries stored as records, whose money is in the company's currency."""
	gids = _entry_reference_gids(entries, field_maps)
	return _Conversion(
		shopify_account,
		currency=_company_currency(shopify_account),
		labels=_fetch_reference_labels(gids, shopify_account=shopify_account) if gids else {},
	)


def _entry_reference_gids(entries, field_maps: dict[str, dict[str, str]]) -> list[str]:
	"""The GIDs of records referenced by the entries' mapped fields stored as text, such as files."""
	gids = []
	for entry in entries:
		for key in field_maps.get(entry["type"]) or {}:
			shopify_type = entry["field_types"].get(key) or ""
			if shopify_type.removeprefix("list.") in LABELED_REFERENCE_TYPES:
				gids += reference_gids(shopify_type, entry["fields"].get(key)) or []
	return gids


def _gid_type(gid: str) -> str | None:
	parts = gid.split("/") if isinstance(gid, str) and gid.startswith("gid://shopify/") else []
	return parts[3] if len(parts) > 4 else None


def _reference_query(types: set[str]) -> str:
	fragments = "".join(f"\t\t... on {t} {{ {_REFERENCE_LABEL_FIELDS[t]} }}\n" for t in sorted(types))
	return f"query referenceLabels($ids: [ID!]!) {{\n\tnodes(ids: $ids) {{\n\t\tid\n{fragments}\t}}\n}}"


def _reference_label(node: dict) -> str | None:
	sources = node.get("sources") or [{}]
	return (
		(node.get("image") or {}).get("url")
		or node.get("url")
		or sources[0].get("url")
		or node.get("title")
		or node.get("displayName")
		or node.get("name")
	)


@temp_shopify_session
def _fetch_reference_labels(gids: list[str], *, shopify_account: str) -> dict[str, str]:
	"""{GID: label} of referenced records: a file's URL, otherwise its title or name, and
	"" for a deleted record. Records that could not be read are left out, so their
	fields keep their values."""
	gids = sorted({gid for gid in gids if _gid_type(gid) in _REFERENCE_LABEL_FIELDS})
	labels = {}
	for start in range(0, len(gids), _NODES_LIMIT):
		labels.update(_read_labels(gids[start : start + _NODES_LIMIT], shopify_account))
	return labels


def _read_labels(gids: list[str], shopify_account: str) -> dict[str, str]:
	"""One call for the GIDs. A query Shopify rejects outright, as it does one naming a
	type its API version lacks, is asked again type by type, so that type fails alone."""
	types = sorted({_gid_type(gid) for gid in gids})
	response = _execute(_reference_query(set(types)), {"ids": gids})
	nodes = (response.get("data") or {}).get("nodes") or []
	if response.get("errors") and not nodes and len(types) > 1:
		labels = {}
		for gid_type in types:
			labels.update(_read_labels([gid for gid in gids if _gid_type(gid) == gid_type], shopify_account))
		return labels

	failed = bool(response.get("errors")) or len(nodes) != len(gids)
	if failed:
		create_shopify_log(
			status="Warning",
			method="shopify_integration.shopify.metafields._fetch_reference_labels",
			message=_(
				"Could not read referenced records {0}: {1}. If this is an access error, add the"
				" scope for them (such as read_files, read_products, read_customers, read_orders"
				" or read_online_store_pages) to the app in the Shopify Dev Dashboard and reinstall it."
				" If Shopify does not know their type, this API version cannot read them."
			).format(", ".join(gids), "; ".join(e.get("message", "") for e in response.get("errors") or [])),
			response_data=response,
			shopify_account=shopify_account,
		)
	found = {node["id"]: node for node in nodes if node and node.get("id")}
	labels = {}
	for gid in gids:
		if gid in found:
			label = _reference_label(found[gid])
			if label:
				labels[gid] = label
		elif not failed:
			labels[gid] = ""
	return labels


@temp_shopify_session
def _fetch_metaobjects(gids: list[str], *, shopify_account: str) -> dict[str, dict] | None:
	"""Metaobject entries by GID; None when Shopify could not be read."""
	gids = sorted(set(gids))
	entries = {}
	for start in range(0, len(gids), _NODES_LIMIT):
		batch = gids[start : start + _NODES_LIMIT]
		response = _execute(_METAOBJECTS_QUERY, {"ids": batch})
		if response.get("errors"):
			create_shopify_log(
				status="Warning",
				method="shopify_integration.shopify.metafields._fetch_metaobjects",
				message=_(
					"Could not read metaobjects {0}: {1}. If this is an access error, add the"
					" read_metaobjects scope to the app in the Shopify Dev Dashboard and reinstall it."
				).format(", ".join(batch), "; ".join(e.get("message", "") for e in response["errors"])),
				response_data=response,
				shopify_account=shopify_account,
			)
			return None
		for node in (response.get("data") or {}).get("nodes") or []:
			if node and node.get("id"):
				entries[node["id"]] = _metaobject_entry(node)
	return entries


def _reference_gids(metafield: dict) -> list[str] | None:
	"""The GIDs a metaobject reference points to; None when its value is unreadable."""
	return reference_gids(metafield.get("type") or "", metafield.get("value"))


def _referenced_entries(metafield: dict, entries: dict[str, dict] | None) -> list[dict] | None:
	"""The entries a metaobject reference points to, in order; None when unreadable."""
	gids = _reference_gids(metafield)
	if not gids:
		return gids
	if entries is None:
		return None
	return [entries[gid] for gid in gids if gid in entries]


def _entry_values(entry: dict, field_map: dict[str, str] | None, meta, conversion: _Conversion) -> dict:
	values = {}
	mapped_types = _metaobject_field_types(conversion.shopify_account)
	for key, fieldname in (field_map or {}).items():
		df = meta.get_field(fieldname)
		if not df:
			_log_missing_field(meta.name, fieldname, conversion.shopify_account)
			continue
		shopify_type = entry["field_types"].get(key)
		mapped_type = mapped_types.get((entry["type"], key))
		if _type_changed(mapped_type, shopify_type, f"{entry['type']}.{key}", conversion.shopify_account):
			continue
		values[fieldname] = conversion.value(shopify_type, entry["fields"].get(key), df)
	return values


def _metaobject_field_types(shopify_account: str) -> dict[tuple[str, str], str]:
	"""{(metaobject type, field key): the Shopify type the field had when it was mapped}."""
	sync = get_sync_doc(shopify_account)
	if not sync:
		return {}
	return {
		(row.metaobject_type, row.field_key): row.field_type
		for row in sync.metaobject_field_mapping
		if row.field_type
	}


def _type_changed(mapped_type: str | None, shopify_type: str | None, name: str, shopify_account: str) -> bool:
	"""Whether Shopify now sends a value of another type than the one mapped: it is not stored,
	so the field keeps its old value instead of taking a wrong or empty one."""
	if not mapped_type or not shopify_type or mapped_type == shopify_type:
		return False
	create_shopify_log(
		status="Warning",
		method="shopify_integration.shopify.metafields._type_changed",
		message=_(
			"{0} changed from {1} to {2} in Shopify, so its value was not stored."
			" Map it again on the Shopify Metafield Sync page."
		).format(name, mapped_type, shopify_type),
		shopify_account=shopify_account,
	)
	return True


def _log_missing_field(doctype: str, fieldname: str, shopify_account: str) -> None:
	"""A mapped field deleted from the DocType is skipped, so the document's other fields still sync."""
	create_shopify_log(
		status="Warning",
		method="shopify_integration.shopify.metafields._log_missing_field",
		message=_(
			"Field {0} of {1} no longer exists, so its Shopify value was not stored."
			" Map it to another field on the Shopify Metafield Sync page."
		).format(fieldname, _(doctype)),
		shopify_account=shopify_account,
	)


def _labeled_reference_gids(metafields: list[dict] | None, mappings: list[dict]) -> list[str]:
	"""The GIDs of records referenced by mapped metafields stored as text, such as files and products."""
	mapped = {(row["namespace"], row["key"]) for row in mappings if not row.get("copy_fields")}
	gids = []
	for metafield in metafields or []:
		shopify_type = metafield.get("type") or ""
		if (metafield.get("namespace"), _plain_key(metafield)) not in mapped:
			continue
		if shopify_type.removeprefix("list.") in LABELED_REFERENCE_TYPES:
			gids += reference_gids(shopify_type, metafield.get("value")) or []
	return gids


def _company_currency(shopify_account: str) -> str | None:
	company = frappe.get_cached_value(ACCOUNT_DOCTYPE, shopify_account, "company")
	return frappe.get_cached_value("Company", company, "default_currency") if company else None


def _document_currency(doctype: str, docname: str, shopify_account: str) -> str | None:
	"""The currency a document's money fields are in: a Sales Order's own, otherwise its store's company currency."""
	if doctype == "Sales Order":
		return frappe.db.get_value("Sales Order", docname, "currency")
	return _company_currency(shopify_account)


def _plain_key(metafield: dict) -> str | None:
	"""Queried with `keys`, Shopify answers key "custom.fabric" for namespace "custom", key "fabric"."""
	key = metafield.get("key")
	return key.removeprefix(f"{metafield.get('namespace')}.") if key else key


def _mapped_field_values(
	resource: str,
	metafields: list[dict] | None,
	mappings: list[dict],
	shopify_account: str,
	*,
	clear_missing: bool = False,
	currency: str | None = None,
	prefetched: _Conversion | None = None,
) -> dict:
	"""{fieldname: value} of the mapped metafields. With `clear_missing` the
	metafields are a complete fetch, so a mapped one that is absent is cleared.
	`prefetched` holds the entries and labels already read; when None they are read here."""
	if not mappings or (not metafields and not clear_missing):
		return {}

	conversion = replace(
		prefetched or _read_conversion(metafields, mappings, shopify_account), currency=currency
	)
	meta = frappe.get_meta(RESOURCE_TO_DOCTYPE[resource])
	nodes = {(m.get("namespace"), _plain_key(m)): m for m in metafields or []}
	field_values = {}
	for row in mappings:
		node = nodes.get((row["namespace"], row["key"]))
		if node and _type_changed(
			row.get("shopify_type"),
			node.get("type"),
			f"{row['namespace']}.{row['key']}",
			conversion.shopify_account,
		):
			continue
		if row.get("copy_fields"):
			field_values.update(_copied_field_values(meta, row, node, conversion, clear_missing))
			continue

		fieldname = row["erpnext_fieldname"]
		df = meta.get_field(fieldname)
		if not df:
			_log_missing_field(meta.name, fieldname, conversion.shopify_account)
			continue
		if node:
			value = _field_value(df, node, row.get("unit"), conversion)
			if value is not None:
				field_values[fieldname] = value
		elif clear_missing:
			field_values[fieldname] = [] if df and df.fieldtype == "Table" else None
	return field_values


def _field_value(df, metafield: dict, unit: str | None, conversion: _Conversion):
	shopify_type = metafield.get("type")
	is_table = bool(df and df.fieldtype == "Table")
	if shopify_type not in METAOBJECT_REFERENCE_TYPES:
		return None if is_table else conversion.value(shopify_type, metafield.get("value"), df, unit)

	entries = _referenced_entries(metafield, conversion.entries)
	if is_table:
		return None if entries is None else _table_rows(entries, df.options, conversion)
	if entries is None:
		return None
	return conversion.value(
		"single_line_text_field",
		", ".join(entry["display_name"] for entry in entries if entry["display_name"]),
		df,
	)


def _table_rows(entries: list[dict], child_doctype: str, conversion: _Conversion) -> list[dict]:
	field_maps = get_metaobject_field_maps(conversion.shopify_account, doctype=child_doctype)
	meta = frappe.get_meta(child_doctype)
	rows = []
	for entry in entries:
		row = _entry_values(entry, field_maps.get(entry["type"]), meta, conversion)
		if any(value is not None for value in row.values()):
			rows.append(row)
	return rows


def _copied_field_values(
	meta, row: dict, metafield: dict | None, conversion: _Conversion, clear_missing: bool
) -> dict:
	"""The referenced entry's fields, for a row copying them into the document:
	all cleared when the reference was emptied, none when it cannot be read."""
	field_map = get_metaobject_field_maps(conversion.shopify_account, doctype=meta.name).get(
		row["metaobject_type"]
	)
	if not field_map or (metafield is None and not clear_missing):
		return {}

	entries = _referenced_entries(metafield, conversion.entries) if metafield else []
	if entries is None:
		return {}
	if not entries:
		return {fieldname: None for fieldname in field_map.values() if meta.get_field(fieldname)}
	if entries[0]["type"] != row["metaobject_type"]:
		return {}
	return _entry_values(entries[0], field_map, meta, conversion)


def names_metaobject_entries(meta) -> bool:
	"""Whether a new record takes the entry's display name as its name: an upsert finds it by that name."""
	autoname = (meta.autoname or "").lower()
	return autoname == "prompt" or bool(
		autoname.startswith("field:") and meta.get_field(meta.autoname[len("field:") :])
	)


def _record_doctypes(shopify_account: str) -> dict[str, str]:
	sync = get_sync_doc(shopify_account)
	return sync.get_record_doctypes() if sync else {}


def _upsert_metaobject_entry(doctype: str, entry: dict, values: dict, *, shopify_account: str) -> bool:
	"""Create the entry's document, named after it, or update its changed fields.
	Returns True when a document was created. The sync writes on the store's behalf,
	so permissions are not checked, and fields Shopify does not fill stay empty
	even when mandatory."""
	display_name = entry["display_name"]
	meta = frappe.get_meta(doctype)
	if not names_metaobject_entries(meta):
		frappe.throw(
			_("{0} names its records itself, so metaobject entry {1} cannot be matched to one").format(
				_(doctype), display_name
			)
		)
	values = _typed_values(meta, values)
	link = frappe.db.get_value(
		METAOBJECT_RECORD_DOCTYPE,
		{"shopify_account": shopify_account, "metaobject_id": entry["id"]},
		["name", "reference_doctype", "reference_name"],
		as_dict=True,
	)
	docname = _renamed_record(meta, link, display_name) or frappe.db.exists(doctype, display_name)
	if docname:
		current = frappe.db.get_value(doctype, docname, ["name", *values], as_dict=True)
		changed = _changed_fields(current, values)
		if changed:
			frappe.db.set_value(doctype, docname, changed)
		_link_record(link, doctype, docname, entry["id"], shopify_account)
		return False

	_insert_metaobject_record(meta, display_name, values)
	_link_record(link, doctype, display_name, entry["id"], shopify_account)
	return True


def _renamed_record(meta, link: dict | None, display_name: str) -> str | None:
	"""The record the entry was synced into, renamed to the entry's new name. None when there
	is no such record, or when it cannot follow the entry: another entry uses it too, or a
	record already has the new name."""
	if not link or link.reference_doctype != meta.name:
		return None
	docname = link.reference_name
	if not frappe.db.exists(meta.name, docname):
		return None
	if docname == display_name:
		return docname
	if frappe.db.exists(meta.name, display_name) or _record_shared(link):
		return None
	docname = rename_doc(
		meta.name, docname, display_name, force=True, ignore_permissions=True, show_alert=False
	)
	title_field = meta.get_title_field()
	if title_field not in ("name", "__newname") and meta.get_field(title_field):
		frappe.db.set_value(meta.name, docname, title_field, display_name)
	return docname


def _record_shared(link: dict) -> bool:
	"""Whether another metaobject entry, of this store or another, is synced into the record."""
	return bool(
		frappe.db.exists(
			METAOBJECT_RECORD_DOCTYPE,
			{
				"reference_doctype": link.reference_doctype,
				"reference_name": link.reference_name,
				"name": ("!=", link.name),
			},
		)
	)


def _link_record(
	link: dict | None, doctype: str, docname: str, metaobject_id: str, shopify_account: str
) -> None:
	if link and (link.reference_doctype, link.reference_name) == (doctype, docname):
		return
	if link:
		record = frappe.get_doc(METAOBJECT_RECORD_DOCTYPE, link.name)
		record.reference_doctype = doctype
		record.reference_name = docname
		record.save(ignore_permissions=True)
		return
	frappe.get_doc(
		{
			"doctype": METAOBJECT_RECORD_DOCTYPE,
			"shopify_account": shopify_account,
			"metaobject_id": metaobject_id,
			"reference_doctype": doctype,
			"reference_name": docname,
		}
	).insert(ignore_permissions=True, ignore_if_duplicate=True)


def _insert_metaobject_record(meta, display_name: str, values: dict) -> None:
	doctype = meta.name
	doc = frappe.new_doc(doctype)
	doc.update(values)
	autoname = meta.autoname or ""
	if autoname.lower().startswith("field:"):
		doc.set(autoname[len("field:") :], display_name)
	title_field = meta.get_title_field()
	if title_field not in ("name", "__newname") and meta.get_field(title_field):
		doc.set(title_field, display_name)
	doc.__newname = display_name
	doc.insert(ignore_permissions=True, ignore_mandatory=True)


def sync_metaobject_entries(shopify_account: str | None = None) -> list[str]:
	"""Upsert documents for the metaobject entries of one store, or of every
	enabled store. Returns the created "doctype::name" pairs."""
	created = []
	for account in [shopify_account] if shopify_account else get_enabled_accounts():
		if _record_doctypes(account):
			created += _sync_account_metaobject_entries(shopify_account=account) or []
	return created


@temp_shopify_session
def _sync_account_metaobject_entries(*, shopify_account: str) -> list[str]:
	created = []
	field_maps = get_metaobject_field_maps(shopify_account)
	for metaobject_type, doctype in _record_doctypes(shopify_account).items():
		meta = frappe.get_meta(doctype)
		if not names_metaobject_entries(meta):
			create_shopify_log(
				status="Error",
				method="shopify_integration.shopify.metafields.sync_metaobject_entries",
				message=_(
					"Skipped metaobject {0}: {1} names its records itself, so its entries would be"
					" created again on every sync. Map it to a DocType named by a field or Prompt."
				).format(metaobject_type, doctype),
				shopify_account=shopify_account,
			)
			continue
		nodes = _paginate(
			_METAOBJECT_ENTRIES_QUERY,
			{"type": metaobject_type},
			("metaobjects",),
			method="sync_metaobject_entries",
			message=_("Failed to fetch {0} metaobject entries from Shopify").format(metaobject_type),
		)
		entries = [_metaobject_entry(node) for node in nodes]
		conversion = _entry_conversion(entries, field_maps, shopify_account)
		for entry in entries:
			name = entry["display_name"]
			if not name:
				continue
			try:
				values = _entry_values(entry, field_maps.get(metaobject_type), meta, conversion)
				if _upsert_metaobject_entry(doctype, entry, values, shopify_account=shopify_account):
					created.append(f"{doctype}::{name}")
			except Exception as e:
				create_shopify_log(
					status="Error",
					method="shopify_integration.shopify.metafields.sync_metaobject_entries",
					message=_("Failed to sync metaobject entry {0} into {1}").format(name, doctype),
					exception=e,
					shopify_account=shopify_account,
				)
	return created


def handle_metaobject_saved(payload, request_id=None, shopify_account=None):
	"""Webhook handler for metaobjects/create and metaobjects/update."""
	# nosemgrep: frappe-setuser
	frappe.set_user("Administrator")
	frappe.flags.request_id = request_id
	try:
		account = resolve_account(shopify_account, request_id).name
		_apply_saved_metaobject(payload, account)
		create_shopify_log(status="Success")
	except Exception as e:
		create_shopify_log(status="Error", exception=e, rollback=True)


def _metaobject_gid(payload: dict) -> str:
	gid = cstr(payload.get("admin_graphql_api_id") or payload.get("id"))
	if gid and not gid.startswith("gid://"):
		gid = f"gid://shopify/Metaobject/{gid}"
	return gid


def _apply_saved_metaobject(payload: dict, shopify_account: str) -> None:
	metaobject_type = payload.get("type")
	gid = _metaobject_gid(payload)
	if not gid or metaobject_type not in get_metaobject_doctypes(shopify_account):
		return

	doctype = _record_doctypes(shopify_account).get(metaobject_type)
	if not doctype:
		frappe.enqueue(
			"shopify_integration.shopify.metafields.refresh_metaobject_references",
			queue="long",
			job_id=f"shopify-metaobject-references::{shopify_account}::{gid}",
			deduplicate=True,
			enqueue_after_commit=True,
			shopify_account=shopify_account,
			metaobject_gid=gid,
		)
		return

	entry = (_fetch_metaobjects([gid], shopify_account=shopify_account) or {}).get(gid)
	if entry and entry["display_name"]:
		field_maps = get_metaobject_field_maps(shopify_account, doctype=doctype)
		conversion = _entry_conversion([entry], field_maps, shopify_account)
		values = _entry_values(entry, field_maps.get(metaobject_type), frappe.get_meta(doctype), conversion)
		_upsert_metaobject_entry(doctype, entry, values, shopify_account=shopify_account)


def handle_metaobject_deleted(payload, request_id=None, shopify_account=None):
	"""Webhook handler for metaobjects/delete."""
	# nosemgrep: frappe-setuser
	frappe.set_user("Administrator")
	frappe.flags.request_id = request_id
	try:
		account = resolve_account(shopify_account, request_id).name
		_remove_deleted_metaobject(_metaobject_gid(payload), account)
		create_shopify_log(status="Success")
	except Exception as e:
		create_shopify_log(status="Error", exception=e, rollback=True)


def _remove_deleted_metaobject(gid: str, shopify_account: str) -> None:
	"""Delete the record of an entry deleted in Shopify, or disable it when other documents
	link to it. A record another entry is synced into too is kept."""
	if not gid:
		return
	link = frappe.db.get_value(
		METAOBJECT_RECORD_DOCTYPE,
		{"shopify_account": shopify_account, "metaobject_id": gid},
		["name", "reference_doctype", "reference_name"],
		as_dict=True,
	)
	if not link:
		return
	frappe.delete_doc(METAOBJECT_RECORD_DOCTYPE, link.name, ignore_permissions=True)
	doctype, docname = link.reference_doctype, link.reference_name
	if _record_shared(link) or not frappe.db.exists(doctype, docname):
		return

	savepoint = "shopify_metaobject_delete"
	frappe.db.savepoint(savepoint)
	try:
		frappe.delete_doc(doctype, docname, ignore_permissions=True)
		return
	except frappe.LinkExistsError:
		frappe.db.rollback(save_point=savepoint)

	if frappe.get_meta(doctype).has_field("disabled"):
		frappe.db.set_value(doctype, docname, "disabled", 1)
		return
	create_shopify_log(
		status="Warning",
		method="shopify_integration.shopify.metafields._remove_deleted_metaobject",
		message=_(
			"Metaobject entry {0} was deleted in Shopify, but {1} {2} was kept: other documents link to it."
		).format(gid, _(doctype), docname),
		shopify_account=shopify_account,
	)


def apply_metafields(
	target: dict, resource: str, metafields: list[dict] | None, *, shopify_account: str
) -> list[str]:
	"""Set a store's mapped metafield values on the values of a new document. Returns the fieldnames set."""
	mappings = get_metafield_mappings(resource, shopify_account)
	field_values = _mapped_field_values(
		resource, metafields, mappings, shopify_account, currency=_company_currency(shopify_account)
	)
	field_values = _valid_choices(frappe.get_meta(RESOURCE_TO_DOCTYPE[resource]), field_values)
	target.update(field_values)
	return list(field_values)


def _changed_fields(current: dict, field_values: dict) -> dict:
	return {fieldname: value for fieldname, value in field_values.items() if current.get(fieldname) != value}


def _typed_values(meta, values: dict) -> dict:
	"""Shopify's string values cast to the fields' types, so a comparison finds real changes only."""
	typed = {}
	for fieldname, value in values.items():
		df = meta.get_field(fieldname)
		typed[fieldname] = cast(df.fieldtype, value) if df and value is not None else value
	return typed


def _valid_choices(meta, values: dict) -> dict:
	"""The values minus Link values naming no record and Select values that are no
	option: the write skips validation, so these would break the document."""
	valid = {}
	for fieldname, value in values.items():
		df = meta.get_field(fieldname)
		if value and df and df.fieldtype == "Link" and not frappe.db.exists(df.options, value):
			frappe.logger("shopify").info(
				f"{meta.name}.{fieldname}: no {df.options} named {value!r}; skipped"
			)
			continue
		if value and df and df.fieldtype == "Select" and value not in (df.options or "").split("\n"):
			frappe.logger("shopify").info(f"{meta.name}.{fieldname}: {value!r} is not an option; skipped")
			continue
		valid[fieldname] = value
	return valid


def _write_field_values(doctype: str, docname: str, field_values: dict) -> None:
	"""Write mapped values straight to the database, so submitted documents take
	them too, touching only what changed."""
	meta = frappe.get_meta(doctype)
	tables, scalars = {}, {}
	for fieldname, value in field_values.items():
		df = meta.get_field(fieldname)
		if df and df.fieldtype == "Table":
			tables[fieldname] = (df, value)
		else:
			scalars[fieldname] = value
	scalars = _valid_choices(meta, _typed_values(meta, scalars))

	current = frappe.db.get_value(
		doctype, docname, ["name", "docstatus", *scalars], as_dict=True, for_update=True
	)
	if not current:
		raise frappe.DoesNotExistError(_("{0} {1} not found").format(_(doctype), docname))
	changed = _changed_fields(current, scalars)
	if changed:
		frappe.db.set_value(doctype, docname, changed)
	for table_df, rows in tables.values():
		_replace_child_rows(doctype, docname, current.docstatus, table_df, rows)


def _replace_child_rows(parenttype: str, parent: str, docstatus: int, table_df, rows: list[dict]) -> None:
	child_doctype = table_df.options
	child_meta = frappe.get_meta(child_doctype)
	rows = [_typed_values(child_meta, row) for row in rows]
	fieldnames = sorted({fieldname for row in rows for fieldname in row})
	filters = {"parenttype": parenttype, "parent": parent, "parentfield": table_df.fieldname}

	current = frappe.get_all(child_doctype, filters=filters, fields=["name", *fieldnames], order_by="idx asc")
	if len(current) == len(rows) and all(
		row.get(f) == old.get(f) for row, old in zip(rows, current, strict=True) for f in fieldnames
	):
		return

	frappe.db.delete(child_doctype, filters)
	for idx, row in enumerate(rows, start=1):
		frappe.get_doc(
			{"doctype": child_doctype, **row, **filters, "idx": idx, "docstatus": docstatus}
		).db_insert()
	frappe.db.set_value(parenttype, parent, "modified", now_datetime(), update_modified=False)


@temp_shopify_session
def fetch_metafields(
	resource: str, resource_id, *, shopify_account: str, keys: list[str] | None = None
) -> list[dict] | None:
	"""A resource's metafields (all, or only `keys` as "namespace.key"); None when
	Shopify could not be read, unlike a resource whose metafields are all empty."""
	graphql_name = _GRAPHQL_RESOURCES.get(resource)
	if not graphql_name:
		return None

	response = _execute(
		_METAFIELDS_QUERY % {"resource": graphql_name}, {"id": _gid(resource, resource_id), "keys": keys}
	)
	node = (response.get("data") or {}).get(graphql_name)
	if response.get("errors") or not node:
		_log_graphql_error(
			"fetch_metafields",
			_("Failed to fetch metafields of {0} {1} from Shopify").format(resource, resource_id),
			response,
			shopify_account,
		)
		return None
	return (node.get("metafields") or {}).get("nodes") or []


@temp_shopify_session
def _fetch_metafields_bulk(
	resource: str, resource_ids: list[str], *, shopify_account: str, keys: list[str]
) -> dict[str, list[dict]]:
	"""{resource id: metafields}, 50 resources per call; those Shopify did not return are left out."""
	fetched = {}
	for start in range(0, len(resource_ids), _BULK_FETCH_SIZE):
		batch = resource_ids[start : start + _BULK_FETCH_SIZE]
		response = _execute(
			_NODES_METAFIELDS_QUERY,
			{"ids": [_gid(resource, resource_id) for resource_id in batch], "keys": keys},
		)
		if response.get("errors"):
			_log_graphql_error(
				"_fetch_metafields_bulk",
				_("Failed to fetch {0} metafields from Shopify").format(resource),
				response,
				shopify_account,
			)
			continue
		for node in (response.get("data") or {}).get("nodes") or []:
			if node and node.get("id"):
				fetched[node["id"].rsplit("/", 1)[-1]] = (node.get("metafields") or {}).get("nodes") or []
	return fetched


def _metafield_keys(mappings: list[dict]) -> list[str]:
	return sorted({f"{m['namespace']}.{m['key']}" for m in mappings})


def _refresh_documents(
	doctype: str, resource: str, documents: list[tuple[str, str]], *, shopify_account: str
) -> None:
	"""Re-read the mapped metafields of (docname, Shopify id) pairs and write them."""
	mappings = get_metafield_mappings(resource, shopify_account)
	if not mappings or not documents:
		return

	resource_ids = sorted({cstr(resource_id) for _docname, resource_id in documents})
	fetched = (
		_fetch_metafields_bulk(
			resource, resource_ids, shopify_account=shopify_account, keys=_metafield_keys(mappings)
		)
		or {}
	)
	prefetched = _read_conversion(
		[mf for metafields in fetched.values() for mf in metafields], mappings, shopify_account
	)
	savepoint = "shopify_metafield_refresh"
	for docname, resource_id in documents:
		metafields = fetched.get(cstr(resource_id))
		if metafields is None:
			continue
		frappe.db.savepoint(savepoint)
		try:
			_write_mapped_metafields(
				doctype, docname, resource, metafields, mappings, shopify_account, prefetched
			)
		except Exception as e:
			frappe.db.rollback(save_point=savepoint)
			create_shopify_log(
				status="Error",
				method="shopify_integration.shopify.metafields._refresh_documents",
				message=_("Failed to refresh metafields for {0} {1}").format(doctype, docname),
				exception=e,
				shopify_account=shopify_account,
			)


def _write_mapped_metafields(
	doctype: str,
	docname: str,
	resource: str,
	metafields: list[dict],
	mappings: list[dict],
	shopify_account: str,
	prefetched: _Conversion | None = None,
) -> None:
	field_values = _mapped_field_values(
		resource,
		metafields,
		mappings,
		shopify_account,
		clear_missing=True,
		currency=_document_currency(doctype, docname, shopify_account),
		prefetched=prefetched,
	)
	if field_values:
		_write_field_values(doctype, docname, field_values)


@temp_shopify_session
def sync_product_metafields(product_id, *, shopify_account: str) -> list[str]:
	"""Refresh product metafields onto every Item of the product, and variant
	metafields onto each variant's own Item. Returns the product's Items."""
	product_mappings = get_metafield_mappings("Product", shopify_account)
	variant_mappings = get_metafield_mappings("Variant", shopify_account)
	if not product_mappings and not variant_mappings:
		return []

	links = frappe.get_all(
		"Ecommerce Item",
		filters={
			"integration": MODULE_NAME,
			"integration_item_code": cstr(product_id),
			"shopify_account": shopify_account,
		},
		fields=["erpnext_item_code", "variant_id"],
	)
	item_codes = [link.erpnext_item_code for link in links]
	if not item_codes:
		return []

	if product_mappings:
		metafields = fetch_metafields(
			"Product", product_id, shopify_account=shopify_account, keys=_metafield_keys(product_mappings)
		)
		if metafields is not None:
			field_values = _mapped_field_values(
				"Product",
				metafields,
				product_mappings,
				shopify_account,
				clear_missing=True,
				currency=_company_currency(shopify_account),
			)
			if field_values:
				for item_code in item_codes:
					_write_field_values("Item", item_code, field_values)

	variant_items = [(link.erpnext_item_code, link.variant_id) for link in links if link.variant_id]
	if variant_mappings and variant_items:
		_refresh_documents("Item", "Variant", variant_items, shopify_account=shopify_account)
	return item_codes


def handle_order_updated(payload, request_id=None, shopify_account=None):
	_handle_resource_updated("Order", payload, request_id, shopify_account)


def handle_product_updated(payload, request_id=None, shopify_account=None):
	_handle_resource_updated("Product", payload, request_id, shopify_account)


def handle_customer_updated(payload, request_id=None, shopify_account=None):
	_handle_resource_updated("Customer", payload, request_id, shopify_account)


def _handle_resource_updated(
	resource: str, payload: dict, request_id: str | None = None, shopify_account: str | None = None
) -> None:
	# nosemgrep: frappe-setuser
	frappe.set_user("Administrator")
	frappe.flags.request_id = request_id
	try:
		account = resolve_account(shopify_account, request_id).name
		if resource == "Product":
			sync_product_metafields(payload.get("id"), shopify_account=account)
		else:
			doctype, id_field = _UPDATED_RESOURCE_DOCTYPES[resource]
			docname = frappe.db.get_value(
				doctype, {id_field: cstr(payload.get("id")), "docstatus": ("!=", 2)}
			)
			if docname:
				sync_metafields_to_doc(doctype, docname, resource, payload.get("id"), shopify_account=account)
		create_shopify_log(status="Success")
	except Exception as e:
		create_shopify_log(status="Error", exception=e, rollback=True)


def _recent_orders(shopify_account: str, days: int) -> list[frappe._dict]:
	return frappe.get_all(
		"Sales Order",
		filters={
			ORDER_ACCOUNT_FIELD: shopify_account,
			ORDER_ID_FIELD: ("is", "set"),
			"docstatus": ("!=", 2),
			"creation": (">", add_days(now_datetime(), -days)),
		},
		fields=["name", "customer", ORDER_ID_FIELD],
	)


def refresh_recent_order_metafields(days: int = 7) -> None:
	"""Shopify does not reliably send orders/updated for a metafield-only change."""
	for account in get_enabled_accounts():
		if not get_metafield_mappings("Order", account):
			continue
		_refresh_documents(
			"Sales Order",
			"Order",
			[(order.name, order[ORDER_ID_FIELD]) for order in _recent_orders(account, days)],
			shopify_account=account,
		)


def refresh_recent_customer_metafields(days: int = 7) -> None:
	"""Shopify does not reliably send customers/update for a metafield-only change."""
	for account in get_enabled_accounts():
		if not get_metafield_mappings("Customer", account):
			continue
		customers = {order.customer for order in _recent_orders(account, days) if order.customer}
		if not customers:
			continue
		documents = frappe.get_all(
			"Customer",
			filters={"name": ("in", list(customers)), CUSTOMER_ID_FIELD: ("is", "set")},
			fields=["name", CUSTOMER_ID_FIELD],
		)
		_refresh_documents(
			"Customer",
			"Customer",
			[(customer.name, customer[CUSTOMER_ID_FIELD]) for customer in documents],
			shopify_account=account,
		)


def refresh_recently_updated_products() -> None:
	"""Re-read the product and variant metafields of the products updated since the last
	check. Shopify sends no products/update when only a variant metafield changes, though
	it moves the product's updated_at; and a products/update that failed is not resent."""
	for account in get_enabled_accounts():
		if get_metafield_mappings("Product", account) or get_metafield_mappings("Variant", account):
			_refresh_updated_products(account)


def _refresh_updated_products(shopify_account: str) -> None:
	"""The check looks back a little before the last one, since Shopify's product search
	can trail a save by a few minutes; re-reading a product is harmless."""
	started = now_datetime()
	checked_until = frappe.db.get_value(SYNC_DOCTYPE, shopify_account, "products_checked_until")
	since = (
		get_datetime(checked_until) - _PRODUCT_CHECK_OVERLAP
		if checked_until
		else started - _FIRST_PRODUCT_CHECK
	)
	product_ids = _updated_product_ids(since, shopify_account=shopify_account)
	if product_ids is None:
		return

	if product_ids:
		_refresh_documents(
			"Item",
			"Product",
			_documents_of("Product", product_ids, shopify_account),
			shopify_account=shopify_account,
		)
		_refresh_documents(
			"Item", "Variant", _variant_items(product_ids, shopify_account), shopify_account=shopify_account
		)
	frappe.db.set_value(
		SYNC_DOCTYPE, shopify_account, "products_checked_until", started, update_modified=False
	)


@temp_shopify_session
def _updated_product_ids(since: datetime, *, shopify_account: str) -> list[str] | None:
	"""Ids of the products updated in Shopify after `since`; None when they could not all be listed."""
	nodes, complete = _read_pages(
		_UPDATED_PRODUCTS_QUERY,
		{"query": f"updated_at:>'{_shopify_timestamp(since)}'"},
		("products",),
		method="refresh_recently_updated_products",
		message=_("Failed to list the products updated in Shopify"),
	)
	if not complete:
		return None
	return [cstr(node.get("id")).rsplit("/", 1)[-1] for node in nodes if node.get("id")]


def _shopify_timestamp(moment: datetime) -> str:
	"""A site-local time as the UTC timestamp Shopify's search syntax takes."""
	local = get_datetime(moment).replace(tzinfo=ZoneInfo(get_system_timezone()))
	return local.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _variant_items(product_ids: list[str], shopify_account: str) -> list[tuple[str, str]]:
	"""(Item, Shopify variant id) pairs of the store's variants of the products."""
	links = frappe.get_all(
		"Ecommerce Item",
		filters={
			"integration": MODULE_NAME,
			"shopify_account": shopify_account,
			"integration_item_code": ("in", product_ids),
			"variant_id": ("is", "set"),
		},
		fields=["erpnext_item_code", "variant_id"],
		order_by="erpnext_item_code",
	)
	return [(link.erpnext_item_code, link.variant_id) for link in links]


def refresh_metaobject_references(shopify_account: str, metaobject_gid: str) -> None:
	"""Re-read the documents of the resources referencing a metaobject entry after it
	changed: their table rows and copied fields hold the entry's values."""
	for resource, resource_ids in _referencers(metaobject_gid, shopify_account=shopify_account).items():
		_refresh_documents(
			RESOURCE_TO_DOCTYPE[resource],
			resource,
			_documents_of(resource, resource_ids, shopify_account),
			shopify_account=shopify_account,
		)


@temp_shopify_session
def _referencers(metaobject_gid: str, *, shopify_account: str) -> dict[str, list[str]]:
	"""{resource: Shopify ids} of the resources whose mapped metafields reference the entry."""
	nodes = _paginate(
		_METAOBJECT_REFERENCERS_QUERY,
		{"id": metaobject_gid},
		("metaobject", "referencedBy"),
		method="refresh_metaobject_references",
		message=_("Failed to read what references metaobject {0} in Shopify").format(metaobject_gid),
	)
	mapped = {
		resource: {(m["namespace"], m["key"]) for m in get_metafield_mappings(resource, shopify_account)}
		for resource in RESOURCE_TO_DOCTYPE
	}
	referencers = {}
	for node in nodes:
		gid = cstr((node.get("referencer") or {}).get("id")).removeprefix("gid://shopify/")
		gid_type, _sep, resource_id = gid.partition("/")
		resource = _GID_TYPE_RESOURCES.get(gid_type)
		if resource and (node.get("namespace"), _plain_key(node)) in mapped[resource]:
			referencers.setdefault(resource, set()).add(resource_id)
	return {resource: sorted(ids) for resource, ids in referencers.items()}


def _documents_of(resource: str, resource_ids: list[str], shopify_account: str) -> list[tuple[str, str]]:
	"""(docname, Shopify id) pairs of a store's documents for the given Shopify ids."""
	if resource in ("Product", "Variant"):
		id_field = "variant_id" if resource == "Variant" else "integration_item_code"
		links = frappe.get_all(
			"Ecommerce Item",
			filters={
				"integration": MODULE_NAME,
				"shopify_account": shopify_account,
				id_field: ("in", resource_ids),
			},
			fields=["erpnext_item_code", id_field],
		)
		return [(link.erpnext_item_code, link[id_field]) for link in links]

	if resource == "Order":
		id_field = ORDER_ID_FIELD
		filters = {
			ORDER_ID_FIELD: ("in", resource_ids),
			ORDER_ACCOUNT_FIELD: shopify_account,
			"docstatus": ("!=", 2),
		}
	else:
		id_field = CUSTOMER_ID_FIELD
		filters = {CUSTOMER_ID_FIELD: ("in", resource_ids)}
	documents = frappe.get_all(RESOURCE_TO_DOCTYPE[resource], filters=filters, fields=["name", id_field])
	return [(doc.name, doc[id_field]) for doc in documents]


def sync_metafields_to_doc(
	doctype: str,
	docname: str,
	resource: str,
	resource_id,
	*,
	shopify_account: str,
	mappings: list[dict] | None = None,
) -> None:
	"""Fetch a resource's mapped metafields and write them onto a document,
	clearing values removed in Shopify."""
	if mappings is None:
		mappings = get_metafield_mappings(resource, shopify_account)
	if not mappings:
		return
	metafields = fetch_metafields(
		resource, resource_id, shopify_account=shopify_account, keys=_metafield_keys(mappings)
	)
	if metafields is not None:
		_write_mapped_metafields(doctype, docname, resource, metafields, mappings, shopify_account)
