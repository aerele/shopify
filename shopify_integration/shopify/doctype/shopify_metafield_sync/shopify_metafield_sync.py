# Copyright (c) 2026, Frappe and Contributors
# See LICENSE

import frappe
from frappe import _
from frappe.model.document import Document

from shopify_integration.shopify.constants import ACCOUNT_DOCTYPE
from shopify_integration.shopify.metafield_values import NUMBER_FIELD_TYPES, units_of
from shopify_integration.shopify.metafields import (
	METAOBJECT_REFERENCE_TYPES,
	RESOURCE_TO_DOCTYPE,
	STORE_FIELD_DOCTYPES,
	get_metafield_refresh_topics,
	get_metafield_webhook_filters,
	metaobject_field_types,
	names_metaobject_entries,
	store_fields_of_other_stores,
	target_field_problem,
	target_field_types,
)
from shopify_integration.shopify.utils import create_shopify_log


class ShopifyMetafieldSync(Document):
	def validate(self):
		self.remove_unmapped_rows()
		self.validate_metaobject_mapping()
		self.validate_metaobject_field_mapping()
		self.validate_metafield_mapping()

	def on_update(self):
		self.register_missing_webhooks()
		if self.get_record_doctypes():
			frappe.enqueue(
				"shopify_integration.shopify.metafields.sync_metaobject_entries",
				queue="long",
				enqueue_after_commit=True,
				shopify_account=self.shopify_account,
			)

	def remove_unmapped_rows(self):
		"""Only mappings are stored: the page lists the rest from Shopify's definitions."""
		self.metafield_mapping = [
			row for row in self.metafield_mapping if row.erpnext_fieldname or row.copy_fields
		]
		self.metaobject_mapping = [row for row in self.metaobject_mapping if row.erpnext_doctype]
		mapped_types = {row.metaobject_type for row in self.metaobject_mapping}
		self.metaobject_field_mapping = [
			row
			for row in self.metaobject_field_mapping
			if row.erpnext_fieldname and row.metaobject_type in mapped_types
		]
		for table in (self.metafield_mapping, self.metaobject_mapping, self.metaobject_field_mapping):
			for idx, row in enumerate(table, start=1):
				row.idx = idx

	def get_mapped_resources(self) -> list[frappe._dict]:
		rows = [
			frappe._dict(shopify_resource=row.shopify_resource)
			for row in self.metafield_mapping
			if row.erpnext_fieldname or row.copy_fields
		]
		rows += [
			frappe._dict(shopify_resource="Metaobject")
			for row in self.metaobject_mapping
			if row.erpnext_doctype
		]
		return rows

	def get_metaobject_doctypes(self) -> dict[str, str]:
		return {
			row.metaobject_type: row.erpnext_doctype for row in self.metaobject_mapping if row.erpnext_doctype
		}

	def get_copied_metaobject_types(self) -> set[str]:
		return {
			row.metaobject_type for row in self.metafield_mapping if row.copy_fields and row.metaobject_type
		}

	def get_record_doctypes(self) -> dict[str, str]:
		"""Mapped metaobjects whose entries become documents, unlike those filling
		table rows or copied into the fields of the documents referencing them."""
		copied = self.get_copied_metaobject_types()
		return {
			metaobject_type: doctype
			for metaobject_type, doctype in self.get_metaobject_doctypes().items()
			if metaobject_type not in copied and not frappe.get_meta(doctype).istable
		}

	def register_missing_webhooks(self):
		"""Metafield edits only reach ERPNext through update webhooks, registered when
		the store was enabled: a newly mapped resource needs its topic registered, and
		a newly mapped metaobject type needs adding to the metaobject webhooks' filter."""
		needed = set(get_metafield_refresh_topics(self.get_mapped_resources()))
		if not needed:
			return

		account = frappe.get_doc(ACCOUNT_DOCTYPE, self.shopify_account)
		if not account.is_enabled():
			return

		filters = get_metafield_webhook_filters(sync=self)
		missing = needed - {webhook.method for webhook in account.webhooks}
		failed = set(missing)
		try:
			if missing:
				failed -= set(account.add_webhooks(sorted(missing), filters))
			failed |= set(account.update_webhook_filters(filters))
		except Exception as e:
			failed |= set(filters)
			create_shopify_log(
				status="Error",
				method="shopify_integration.shopify.doctype.shopify_metafield_sync.shopify_metafield_sync.register_missing_webhooks",
				message=_("Could not register Shopify webhooks {0}").format(", ".join(sorted(failed))),
				exception=e,
				shopify_account=self.shopify_account,
			)
		if failed:
			frappe.msgprint(
				_(
					"Mappings saved, but Shopify webhooks {0} could not be registered for {1}, so"
					" those changes in Shopify will not sync yet. Check the Shopify Log and the app's"
					" access scopes; saving this page again retries only these."
				).format(", ".join(sorted(failed)), self.shopify_account),
				indicator="orange",
				alert=True,
			)

	def validate_metaobject_mapping(self):
		self.validate_record_naming()
		seen_types = set()
		for row in self.metaobject_mapping:
			if not row.erpnext_doctype:
				continue
			if not row.metaobject_type:
				frappe.throw(_("{0}: Metaobject type is required").format(self._label(row)))
			if row.metaobject_type in seen_types:
				frappe.throw(
					_("{0}: duplicate mapping for metaobject {1}").format(
						self._label(row), row.metaobject_type
					)
				)
			seen_types.add(row.metaobject_type)
			if frappe.get_meta(row.erpnext_doctype).issingle:
				frappe.throw(
					_("{0}: {1} is not a doctype metaobject entries can be synced into").format(
						self._label(row), row.erpnext_doctype
					)
				)

	def validate_record_naming(self):
		"""An entry's record is found again by its name, so the name must come from the entry.
		Only new mappings are checked: the sync skips and logs an older one, so it never
		stops other changes from being saved."""
		before = self.get_doc_before_save()
		saved = (
			{(row.metaobject_type, row.erpnext_doctype) for row in before.metaobject_mapping}
			if before
			else set()
		)
		for metaobject_type, doctype in self.get_record_doctypes().items():
			if (metaobject_type, doctype) in saved:
				continue
			if not names_metaobject_entries(frappe.get_meta(doctype)):
				frappe.throw(
					_(
						"{0}: {1} names its records itself, so each sync would create the entries again."
						" Pick a DocType named by a field or set by the user (Prompt)"
					).format(metaobject_type, doctype)
				)

	def validate_metaobject_field_mapping(self):
		doctypes = self.get_metaobject_doctypes()
		seen_keys, seen_fields = set(), set()
		for row in self.metaobject_field_mapping:
			doctype = doctypes.get(row.metaobject_type)
			if not doctype or not row.erpnext_fieldname:
				continue

			if (row.metaobject_type, row.field_key) in seen_keys:
				frappe.throw(
					_("{0}: field {1} of {2} is linked twice").format(
						self._label(row), row.field_key, row.metaobject_type
					)
				)
			seen_keys.add((row.metaobject_type, row.field_key))

			if (row.metaobject_type, row.erpnext_fieldname) in seen_fields:
				frappe.throw(
					_("{0}: {1} already stores another field of {2}").format(
						self._label(row), row.erpnext_fieldname, row.metaobject_type
					)
				)
			seen_fields.add((row.metaobject_type, row.erpnext_fieldname))

			df = frappe.get_meta(doctype).get_field(row.erpnext_fieldname)
			if not df or df.fieldtype not in metaobject_field_types(row.field_type):
				frappe.throw(
					_("{0}: {1} is not a field of {2} that can hold this value").format(
						self._label(row), row.erpnext_fieldname, doctype
					)
				)

	def validate_metafield_mapping(self):
		rows = [row for row in self.metafield_mapping if row.erpnext_fieldname or row.copy_fields]
		seen_metafields = set()
		for row in rows:
			if not row.namespace or not row.key:
				frappe.throw(_("{0}: Metafield namespace and key are required").format(self._label(row)))
			if row.shopify_resource not in RESOURCE_TO_DOCTYPE:
				frappe.throw(
					_("{0}: unknown Shopify resource {1}").format(self._label(row), row.shopify_resource)
				)
			metafield = (row.shopify_resource, row.namespace, row.key)
			if metafield in seen_metafields:
				frappe.throw(
					_("{0}: duplicate mapping for {1} metafield {2}.{3}").format(
						self._label(row), row.shopify_resource, row.namespace, row.key
					)
				)
			seen_metafields.add(metafield)

		used_fields = {}
		for row in rows:
			if not row.copy_fields:
				self._validate_target_field(row, used_fields)

		copied_types = set()
		for row in rows:
			if row.copy_fields:
				self._validate_copy_row(row, used_fields, copied_types)
		self._validate_fields_not_shared(used_fields)

	def _validate_fields_not_shared(self, used_fields: dict) -> None:
		"""An Item sold by several stores would take each store's value in turn."""
		for doctype in STORE_FIELD_DOCTYPES:
			others = store_fields_of_other_stores(doctype, self.shopify_account)
			for (field_doctype, fieldname), label in used_fields.items():
				if field_doctype == doctype and fieldname in others:
					df = frappe.get_meta(doctype).get_field(fieldname)
					frappe.throw(
						_(
							"{0}: {1} on {2} is already filled by {3}. Choose another field, or create one"
							" for this store, so the stores do not overwrite each other on shared Items."
						).format(label, _(df.label or fieldname), _(doctype), others[fieldname]),
						title=_("Field Used by Another Store"),
					)

	def _validate_target_field(self, row, used_fields: dict) -> None:
		label = self._label(row)
		doctype = RESOURCE_TO_DOCTYPE[row.shopify_resource]
		meta = frappe.get_meta(doctype)
		df = meta.get_field(row.erpnext_fieldname)
		if not df:
			frappe.throw(
				_("{0}: field {1} does not exist on {2}").format(label, row.erpnext_fieldname, doctype)
			)
		self._claim_field(label, doctype, df, used_fields)
		self._check_writable(label, meta, df)
		if df.fieldtype not in target_field_types(row.shopify_type):
			frappe.throw(
				_("{0}: field {1} on {2} is of type {3} and cannot hold this metafield's value").format(
					label, row.erpnext_fieldname, doctype, df.fieldtype
				)
			)
		self._validate_unit(row, df)
		if df.fieldtype == "Table" or (
			df.fieldtype == "Link" and row.shopify_type in METAOBJECT_REFERENCE_TYPES
		):
			self._validate_metaobject_target(row, doctype, df)

	def _validate_unit(self, row, df) -> None:
		"""Measurements in a number field need one unit, or cm and m values would mix."""
		units = units_of(row.shopify_type)
		if row.unit and row.unit not in units:
			frappe.throw(
				_("{0}: {1} is not a unit this metafield can be converted to").format(
					self._label(row), row.unit
				)
			)
		if units and not row.unit and df.fieldtype in NUMBER_FIELD_TYPES:
			frappe.throw(
				_("{0}: choose the unit {1} stores this measurement in").format(
					self._label(row), _(df.label or df.fieldname)
				)
			)

	def _validate_metaobject_target(self, row, doctype: str, df) -> None:
		copied = self.get_copied_metaobject_types()
		filled = {d for t, d in self.get_metaobject_doctypes().items() if t not in copied}
		if df.options not in filled:
			frappe.throw(
				_(
					"{0}: {1} on {2} holds {3}, but no metaobject is set to fill {3};"
					" map this metafield again from its dialog"
				).format(self._label(row), row.erpnext_fieldname, doctype, df.options)
			)
		if df.fieldtype == "Table" and not self._has_column(row.metaobject_type, df.options):
			frappe.throw(
				_(
					"{0}: pick a {1} column for at least one field of {2}, or every sync would empty {3}"
				).format(self._label(row), _(df.options), row.metaobject_type, row.erpnext_fieldname)
			)

	def _has_column(self, metaobject_type: str | None, child_doctype: str) -> bool:
		doctypes = self.get_metaobject_doctypes()
		return any(
			field_row.erpnext_fieldname
			and doctypes.get(field_row.metaobject_type) == child_doctype
			and (not metaobject_type or field_row.metaobject_type == metaobject_type)
			for field_row in self.metaobject_field_mapping
		)

	def _validate_copy_row(self, row, used_fields: dict, copied_types: set) -> None:
		label = self._label(row)
		doctype = RESOURCE_TO_DOCTYPE[row.shopify_resource]
		if row.erpnext_fieldname:
			frappe.throw(
				_("{0}: a metafield copying its metaobject's fields cannot also be stored in {1}").format(
					label, row.erpnext_fieldname
				)
			)
		if row.shopify_type != "metaobject_reference" or not row.metaobject_type:
			frappe.throw(_("{0}: only a single metaobject reference can copy its fields").format(label))
		if row.metaobject_type in copied_types:
			frappe.throw(
				_("{0}: {1} is already copied by another metafield").format(label, row.metaobject_type)
			)
		copied_types.add(row.metaobject_type)
		if self.get_metaobject_doctypes().get(row.metaobject_type) != doctype:
			frappe.throw(
				_(
					"{0}: {1} is not set to be copied into {2}; map this metafield again from its dialog"
				).format(label, row.metaobject_type, doctype)
			)

		field_rows = [
			field_row
			for field_row in self.metaobject_field_mapping
			if field_row.metaobject_type == row.metaobject_type and field_row.erpnext_fieldname
		]
		if not field_rows:
			frappe.throw(
				_("{0}: pick a {1} field for at least one field of {2}").format(
					label, _(doctype), row.metaobject_type
				)
			)
		meta = frappe.get_meta(doctype)
		for field_row in field_rows:
			field_label = self._label(field_row)
			df = meta.get_field(field_row.erpnext_fieldname)
			self._claim_field(field_label, doctype, df, used_fields)
			self._check_writable(field_label, meta, df)

	@staticmethod
	def _claim_field(label: str, doctype: str, df, used_fields: dict) -> None:
		if (doctype, df.fieldname) in used_fields:
			frappe.throw(
				_("{0}: fieldname {1} is already used by another mapping row").format(label, df.fieldname)
			)
		used_fields[(doctype, df.fieldname)] = label

	@staticmethod
	def _check_writable(label: str, meta, df) -> None:
		problem = target_field_problem(meta, df)
		if problem:
			frappe.throw(
				_("{0}: {1} on {2} {3}").format(label, _(df.label or df.fieldname), meta.name, problem)
			)

	@staticmethod
	def _label(row) -> str:
		if row.doctype == "Shopify Metaobject Field Mapping":
			return f"{row.metaobject_name or row.metaobject_type} > {row.field_name or row.field_key}"
		if row.doctype == "Shopify Metaobject Mapping":
			return row.definition_name or row.metaobject_type
		return f"{row.definition_name or row.key} ({row.shopify_resource})"
