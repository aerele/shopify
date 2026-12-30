import hashlib
import re

import frappe
from frappe import _
from frappe.model import child_table_fields, default_fields, optional_fields
from frappe.utils import cstr

from shopify_integration.shopify.constants import ACCOUNT_DOCTYPE, METAFIELD_FIELD_PREFIX, SYNC_DOCTYPE
from shopify_integration.shopify.metafields import (
	METAOBJECT_REFERENCE_TYPES,
	RESOURCE_TO_DOCTYPE,
	STORE_FIELD_DOCTYPES,
	_fetch_metaobject_definitions,
	created_column_type,
	created_field_type,
	target_field_types,
)

MODULE = "Shopify"
SECTION_FIELDNAME = f"{METAFIELD_FIELD_PREFIX}section"
_MAX_FIELDNAME_LENGTH = 63
_MAX_DOCTYPE_NAME_LENGTH = 61
_MAX_ATTEMPTS = 50
_LIST_VIEW_COLUMNS = 5
_RESERVED_COLUMNS = frozenset((*default_fields, *child_table_fields, *optional_fields))


@frappe.whitelist(methods=["POST"])
def create_metafield_field(
	resource: str,
	namespace: str,
	key: str,
	label: str,
	shopify_type: str | None = None,
	unit: str | None = None,
	shopify_account: str | None = None,
) -> dict:
	"""Create, or reuse, the read-only field a metafield is synced into."""
	_check_permission()
	doctype = _resource_doctype(resource)
	if shopify_type in METAOBJECT_REFERENCE_TYPES:
		frappe.throw(_("A metaobject reference is stored in a table: create the table instead"))
	_require(namespace, key)

	fieldtype = created_field_type(shopify_type, unit)
	if fieldtype not in target_field_types(shopify_type):
		frappe.throw(_("No field can be created for Shopify type {0}").format(shopify_type))
	df = _ensure_field(
		doctype,
		_fieldname(resource, namespace, key),
		owner=("metafield", resource, namespace, key),
		spec={"fieldtype": fieldtype, "label": label or key},
		description=_metafield_description(namespace, key),
		shopify_account=shopify_account,
	)
	return _field_info(df)


@frappe.whitelist(methods=["POST"])
def create_metaobject_table(
	shopify_account: str, resource: str, namespace: str, key: str, label: str, metaobject_type: str
) -> dict:
	"""Create, or reuse, a table holding one row per referenced entry, with a column
	per field of the metaobject. A metaobject already filling a child DocType of the
	store keeps filling it, since a metaobject fills one DocType."""
	_check_permission(create_doctype=True)
	doctype = _resource_doctype(resource)
	_require(namespace, key, metaobject_type)

	filled = _doctype_filled_by(shopify_account, metaobject_type, (resource, namespace, key))
	columns = {}
	if filled:
		if not frappe.get_meta(filled).istable:
			frappe.throw(
				_(
					"{0} already fills {1}, and a metaobject can fill one DocType."
					" Store this metafield in a Link field to {1}, or stop the other mapping first"
				).format(metaobject_type, filled),
				title=_("Metaobject Already Mapped"),
			)
		child_doctype = filled
		if _is_our_child_doctype(filled):
			columns = _extend_child_doctype(filled, _metaobject_definition(shopify_account, metaobject_type))
	else:
		definition = _metaobject_definition(shopify_account, metaobject_type)
		child_doctype, columns = _ensure_child_doctype(definition)

	df = _ensure_field(
		doctype,
		_fieldname(resource, namespace, key),
		owner=("metafield", resource, namespace, key),
		spec={"fieldtype": "Table", "options": child_doctype, "label": label or key},
		description=_metafield_description(namespace, key),
		shopify_account=shopify_account,
	)
	return {**_field_info(df), "columns": columns}


@frappe.whitelist(methods=["POST"])
def create_copied_fields(shopify_account: str, resource: str, metaobject_type: str, field_keys: str) -> dict:
	"""Create, or reuse, a field on the document for each given field of the metaobject.
	`field_keys` is a JSON list: only the fields the user has not mapped yet."""
	_check_permission()
	doctype = _resource_doctype(resource)
	_require(metaobject_type)
	keys = frappe.parse_json(field_keys)
	if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
		frappe.throw(_("Field keys must be a list of metaobject field keys"))

	definition = _metaobject_definition(shopify_account, metaobject_type)
	fields = {field["key"]: field for field in definition["fields"]}
	unknown = [k for k in keys if k not in fields]
	if unknown:
		frappe.throw(
			_("{0} has no field {1}").format(definition["name"] or metaobject_type, ", ".join(unknown))
		)

	created = {}
	for field_key in keys:
		field = fields[field_key]
		df = _ensure_field(
			doctype,
			_fieldname(metaobject_type, field_key),
			owner=("copy", metaobject_type, field_key),
			spec={
				"fieldtype": created_column_type(field["type"]),
				"label": field["name"] or field_key,
			},
			description=f"Filled from the {field_key} field of Shopify metaobject {metaobject_type}. Edit it in Shopify.",
			shopify_account=shopify_account,
		)
		created[field_key] = df.fieldname
	return created


@frappe.whitelist(methods=["POST"])
def auto_create_fields(shopify_account: str, metafields: str) -> dict:
	"""Create a field for each selected metafield and map it, saving the store's mappings once.
	`metafields` is a JSON list of {resource, namespace, key, definition_name, shopify_type,
	metaobject_type}. A metaobject reference gets a table, as the dialog's create button does."""
	selection = _parse_selection(metafields)
	_check_permission(create_doctype=any(row.shopify_type in METAOBJECT_REFERENCE_TYPES for row in selection))
	if not isinstance(shopify_account, str) or not frappe.db.get_value(
		ACCOUNT_DOCTYPE, shopify_account, "enable_shopify"
	):
		frappe.throw(_("Shopify Account {0} is not enabled").format(shopify_account))

	if frappe.db.exists(SYNC_DOCTYPE, shopify_account):
		sync = frappe.get_doc(SYNC_DOCTYPE, shopify_account)
	else:
		sync = frappe.new_doc(SYNC_DOCTYPE, shopify_account=shopify_account)
	mapped = {
		(row.shopify_resource, row.namespace, row.key)
		for row in sync.metafield_mapping
		if row.erpnext_fieldname or row.copy_fields
	}

	metaobjects = None
	created, skipped, tables = [], [], set()
	for row in selection:
		label = row.definition_name or row.key
		if (row.resource, row.namespace, row.key) in mapped:
			continue
		if row.shopify_type in METAOBJECT_REFERENCE_TYPES:
			if metaobjects is None:
				metaobjects = {
					definition["type"]: definition
					for definition in _fetch_metaobject_definitions(shopify_account=shopify_account) or []
				}
			child_doctype, reason = _table_doctype(sync, metaobjects.get(row.metaobject_type))
			if reason:
				skipped.append({"label": label, "reason": reason})
				continue
			spec = {"fieldtype": "Table", "options": child_doctype, "label": label}
			tables.add(child_doctype)
		else:
			fieldtype = created_field_type(row.shopify_type)
			if fieldtype not in target_field_types(row.shopify_type):
				skipped.append({"label": label, "reason": _("no field can be created for its Shopify type.")})
				continue
			spec = {"fieldtype": fieldtype, "label": label}

		df = _ensure_field(
			_resource_doctype(row.resource),
			_fieldname(row.resource, row.namespace, row.key),
			owner=("metafield", row.resource, row.namespace, row.key),
			spec=spec,
			description=_metafield_description(row.namespace, row.key),
			shopify_account=shopify_account,
		)
		sync.append(
			"metafield_mapping",
			{
				"shopify_resource": row.resource,
				"definition_name": row.definition_name,
				"namespace": row.namespace,
				"key": row.key,
				"shopify_type": row.shopify_type,
				"metaobject_type": row.metaobject_type,
				"erpnext_fieldname": df.fieldname,
			},
		)
		mapped.add((row.resource, row.namespace, row.key))
		created.append(label)

	if created:
		sync.save()
	return {"created": created, "skipped": skipped, "tables": sorted(tables)}


_SELECTION_KEYS = ("resource", "namespace", "key", "definition_name", "shopify_type", "metaobject_type")


def _parse_selection(metafields: str) -> list[frappe._dict]:
	rows = frappe.parse_json(metafields)
	if not isinstance(rows, list) or not rows:
		frappe.throw(_("Select at least one metafield to create a field for"))
	selection = []
	for row in rows:
		if not isinstance(row, dict) or not all(isinstance(row.get(k) or "", str) for k in _SELECTION_KEYS):
			frappe.throw(_("Each selected metafield must be an object of text values"))
		row = frappe._dict({k: row.get(k) or "" for k in _SELECTION_KEYS})
		_resource_doctype(row.resource)
		_require(row.namespace, row.key)
		selection.append(row)
	return selection


def _table_doctype(sync, definition: dict | None) -> tuple[str | None, str | None]:
	"""The child DocType a list of the metaobject's entries fills, mapping a new one
	column by column, or why there is none."""
	if not definition:
		return None, _("its metaobject was not found in Shopify. Click Refresh from Shopify and try again.")
	if not definition["fields"]:
		return None, _("its metaobject has no fields to make table columns from.")
	filled = sync.get_metaobject_doctypes().get(definition["type"])
	if filled:
		if frappe.get_meta(filled).istable:
			return filled, None
		return None, _("{0} is already stored in {1}, so it cannot fill a table too.").format(
			definition["name"], filled
		)

	child_doctype, columns = _ensure_child_doctype(definition)
	sync.append(
		"metaobject_mapping",
		{
			"definition_name": definition["name"],
			"metaobject_type": definition["type"],
			"erpnext_doctype": child_doctype,
		},
	)
	for field in definition["fields"]:
		sync.append(
			"metaobject_field_mapping",
			{
				"metaobject_name": definition["name"],
				"metaobject_type": definition["type"],
				"field_name": field["name"],
				"field_key": field["key"],
				"field_type": field["type"],
				"erpnext_fieldname": columns[field["key"]],
			},
		)
	return child_doctype, None


def _check_permission(create_doctype: bool = False) -> None:
	frappe.has_permission(SYNC_DOCTYPE, "write", throw=True)
	frappe.has_permission("Custom Field", "create", throw=True)
	if create_doctype:
		frappe.has_permission("DocType", "create", throw=True)


def _resource_doctype(resource: str) -> str:
	doctype = RESOURCE_TO_DOCTYPE.get(resource)
	if not doctype:
		frappe.throw(_("Unknown Shopify resource {0}").format(resource))
	return doctype


def _require(*values: str) -> None:
	if not all(values):
		frappe.throw(_("Metafield namespace, key and metaobject type are required"))


def _metafield_description(namespace: str, key: str) -> str:
	return f"Filled from Shopify metafield {namespace}.{key}. Edit it in Shopify."


def _field_info(df) -> dict:
	return {
		"fieldname": df.fieldname,
		"label": df.label,
		"fieldtype": df.fieldtype,
		"options": df.options,
	}


def _clean(text: str) -> str:
	return re.sub(r"[^a-z0-9]+", "_", cstr(text).lower()).strip("_")


def _fieldname(*parts: str) -> str:
	return METAFIELD_FIELD_PREFIX + "_".join(filter(None, map(_clean, parts)))


def _fit(name: str, suffix: str, limit: int, separator: str = "_") -> str:
	"""`name` + `suffix` within `limit` characters, a hash keeping shortened names apart."""
	if len(name) + len(suffix) <= limit:
		return name + suffix
	digest = hashlib.sha1(name.encode(), usedforsecurity=False).hexdigest()[:6]
	return f"{name[: limit - len(suffix) - len(digest) - 1].rstrip(separator)}{separator}{digest}{suffix}"


def _candidates(name: str, limit: int, separator: str = "_"):
	for attempt in range(1, _MAX_ATTEMPTS + 1):
		yield _fit(name, "" if attempt == 1 else f"{separator}{attempt}", limit, separator)


def _ensure_field(
	doctype: str, base: str, *, owner: tuple, spec: dict, description: str, shopify_account: str | None = None
):
	"""The created field for `owner`: an existing one of ours of the same type that no
	other metafield uses, else a new one under the first name nobody has taken. An Item
	can be sold by several stores, so each store gets its own Item fields."""
	if doctype in STORE_FIELD_DOCTYPES:
		owner = (*owner, shopify_account)
	for attempt in range(2):
		fieldname, exists = _free_fieldname(doctype, base, owner, spec)
		if exists:
			return frappe.get_meta(doctype).get_field(fieldname)
		try:
			return _insert_field(doctype, fieldname, spec, description, shopify_account)
		except frappe.DuplicateEntryError:
			if attempt:
				raise
			frappe.clear_cache(doctype=doctype)


def _free_fieldname(doctype: str, base: str, owner: tuple, spec: dict) -> tuple[str, bool]:
	taken = _taken_fieldnames(doctype)
	ours = _created_fields(doctype)
	for fieldname in _candidates(base, _MAX_FIELDNAME_LENGTH):
		field = ours.get(fieldname)
		if field:
			if (
				field.fieldtype == spec["fieldtype"]
				and cstr(field.options) == cstr(spec.get("options"))
				and _field_users(doctype, fieldname) <= {owner}
			):
				return fieldname, True
		elif fieldname not in taken:
			return fieldname, False
	frappe.throw(_("Could not find a free field name for {0} on {1}").format(base, doctype))


def _taken_fieldnames(doctype: str) -> set[str]:
	"""Names a new column must avoid: fields, custom fields not in the cached meta
	yet, and columns left behind by deleted custom fields, which keep their old values."""
	taken = set(_RESERVED_COLUMNS)
	taken.update(df.fieldname for df in frappe.get_meta(doctype, cached=False).fields)
	taken.update(frappe.get_all("Custom Field", filters={"dt": doctype}, pluck="fieldname"))
	taken.update(frappe.db.get_table_columns(doctype))
	return taken


def _created_fields(doctype: str) -> dict[str, frappe._dict]:
	return {
		field.fieldname: field
		for field in frappe.get_all(
			"Custom Field",
			filters={
				"dt": doctype,
				"module": MODULE,
				"fieldname": ("like", f"{METAFIELD_FIELD_PREFIX}%"),
			},
			fields=["fieldname", "fieldtype", "options"],
		)
	}


def _field_users(doctype: str, fieldname: str) -> set[tuple]:
	"""Every metafield, of any store, stored in the field, and every metaobject field copied into it."""
	resources = [resource for resource, target in RESOURCE_TO_DOCTYPE.items() if target == doctype]
	store = doctype in STORE_FIELD_DOCTYPES
	users = {
		("metafield", row.shopify_resource, row.namespace, row.key, *([row.parent] if store else []))
		for row in frappe.get_all(
			"Shopify Metafield Mapping",
			filters={
				"parenttype": SYNC_DOCTYPE,
				"erpnext_fieldname": fieldname,
				"shopify_resource": ("in", resources),
			},
			fields=["parent", "shopify_resource", "namespace", "key"],
		)
	}
	copied = frappe.get_all(
		"Shopify Metaobject Field Mapping",
		filters={"parenttype": SYNC_DOCTYPE, "erpnext_fieldname": fieldname},
		fields=["parent", "metaobject_type", "field_key"],
	)
	if copied:
		filling = {
			(row.parent, row.metaobject_type)
			for row in frappe.get_all(
				"Shopify Metaobject Mapping",
				filters={
					"parenttype": SYNC_DOCTYPE,
					"erpnext_doctype": doctype,
					"parent": ("in", {row.parent for row in copied}),
				},
				fields=["parent", "metaobject_type"],
			)
		}
		users.update(
			("copy", row.metaobject_type, row.field_key, *([row.parent] if store else []))
			for row in copied
			if (row.parent, row.metaobject_type) in filling
		)
	return users


def _insert_field(doctype: str, fieldname: str, spec: dict, description: str, store: str | None):
	"""A label already used gets the store's name, or Shopify's, so the two fields can be told apart."""
	meta = frappe.get_meta(doctype, cached=False)
	label = spec["label"]
	if any(df.label == label for df in meta.fields):
		label = f"{label} ({store.split('.')[0] if doctype in STORE_FIELD_DOCTYPES and store else 'Shopify'})"
	frappe.get_doc(
		{
			"doctype": "Custom Field",
			"dt": doctype,
			"module": MODULE,
			"fieldname": fieldname,
			"label": label,
			"fieldtype": spec["fieldtype"],
			"options": spec.get("options"),
			"insert_after": _insert_after(doctype, meta),
			"description": description,
			"read_only": 1,
			"no_copy": 1,
			"allow_on_submit": 1 if meta.is_submittable else 0,
			"translatable": 0,
		}
	).insert()
	return frappe.get_meta(doctype, cached=False).get_field(fieldname)


def _insert_after(doctype: str, meta) -> str:
	"""After the last field created so far, inside one collapsible section at the end of the form."""
	created = [df.fieldname for df in meta.fields if df.fieldname.startswith(METAFIELD_FIELD_PREFIX)]
	if SECTION_FIELDNAME in created:
		return created[-1]
	frappe.get_doc(
		{
			"doctype": "Custom Field",
			"dt": doctype,
			"module": MODULE,
			"fieldname": SECTION_FIELDNAME,
			"label": "Shopify Metafields",
			"fieldtype": "Section Break",
			"collapsible": 1,
			"insert_after": meta.fields[-1].fieldname if meta.fields else None,
		}
	).insert()
	return SECTION_FIELDNAME


def _doctype_filled_by(shopify_account: str, metaobject_type: str, metafield: tuple) -> str | None:
	"""The DocType the metaobject fills for the store through another metafield."""
	if not frappe.db.exists(SYNC_DOCTYPE, shopify_account):
		return None
	sync = frappe.get_doc(SYNC_DOCTYPE, shopify_account)
	filled = sync.get_metaobject_doctypes().get(metaobject_type)
	in_use = any(
		row.metaobject_type == metaobject_type
		and (row.erpnext_fieldname or row.copy_fields)
		and (row.shopify_resource, row.namespace, row.key) != metafield
		for row in sync.metafield_mapping
	)
	return filled if in_use else None


def _metaobject_definition(shopify_account: str, metaobject_type: str) -> dict:
	if not frappe.db.get_value(ACCOUNT_DOCTYPE, shopify_account, "enable_shopify"):
		frappe.throw(_("Shopify Account {0} is not enabled").format(shopify_account))
	for definition in _fetch_metaobject_definitions(shopify_account=shopify_account) or []:
		if definition["type"] == metaobject_type:
			if not definition["fields"]:
				frappe.throw(_("Metaobject {0} has no fields").format(definition["name"] or metaobject_type))
			return definition
	frappe.throw(
		_("Metaobject {0} was not found in Shopify. Refresh from Shopify and try again").format(
			metaobject_type
		)
	)


def _ensure_child_doctype(definition: dict) -> tuple[str, dict[str, str]]:
	"""Our child DocType for the metaobject and {field key: column}, adding missing columns.
	A DocType of the same name that is not ours is left alone."""
	words = re.sub(r"[^A-Za-z0-9 _-]+", " ", cstr(definition["name"])).split()
	base = " ".join(["Shopify", *words]) if words else f"Shopify {_clean(definition['type'])}"
	for name in _candidates(base, _MAX_DOCTYPE_NAME_LENGTH, separator=" "):
		if not frappe.db.exists("DocType", name):
			doc = frappe.new_doc("DocType")
			doc.update({"name": name, "module": MODULE, "custom": 1, "istable": 1, "editable_grid": 1})
			columns = _add_columns(doc, definition["fields"])
			doc.insert()
			return name, columns
		if _is_our_child_doctype(name):
			return name, _extend_child_doctype(name, definition)
	frappe.throw(_("Could not find a free DocType name for {0}").format(base))


def _extend_child_doctype(name: str, definition: dict) -> dict[str, str]:
	doc = frappe.get_doc("DocType", name)
	before = len(doc.fields)
	columns = _add_columns(doc, definition["fields"])
	if len(doc.fields) > before:
		doc.save()
	return columns


def _is_our_child_doctype(name: str) -> bool:
	doctype = frappe.db.get_value("DocType", name, ["custom", "istable", "module"], as_dict=True)
	return bool(doctype and doctype.custom and doctype.istable and doctype.module == MODULE)


def _add_columns(doc, fields: list[dict]) -> dict[str, str]:
	"""{field key: column} for the metaobject's fields, appending the missing columns to `doc`."""
	columns = {}
	for field in fields:
		fieldtype = created_column_type(field["type"])
		existing = {df.fieldname: df for df in doc.fields}
		base = _clean(field["key"]) or "field"
		if base[0].isdigit() or base in _RESERVED_COLUMNS:
			base = f"field_{base}"
		for fieldname in _candidates(base, _MAX_FIELDNAME_LENGTH):
			df = existing.get(fieldname)
			if df and df.fieldtype == fieldtype:
				break
			if not df:
				doc.append(
					"fields",
					{
						"fieldname": fieldname,
						"label": field["name"] or field["key"],
						"fieldtype": fieldtype,
						"in_list_view": 1 if len(existing) < _LIST_VIEW_COLUMNS else 0,
					},
				)
				break
		else:
			frappe.throw(_("Could not find a free column name for {0} in {1}").format(field["key"], doc.name))
		columns[field["key"]] = fieldname
	return columns
