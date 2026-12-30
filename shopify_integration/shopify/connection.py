import base64
import functools
import hashlib
import hmac
import json
from contextlib import contextmanager

import frappe
from frappe import _
from shopify import GraphQL, Session

from shopify_integration.shopify.constants import (
	ACCOUNT_DOCTYPE,
	API_VERSION,
	AUTH_METHOD_OAUTH,
	EVENT_MAPPER,
	WEBHOOK_EVENTS,
)
from shopify_integration.shopify.utils import (
	create_shopify_log,
	get_account_name,
	get_default_account,
	get_shopify_account,
	normalize_shop_url,
)


def temp_shopify_session(func):
	"""Any function that needs to access shopify api needs this decorator. The decorator starts a temp session that's destroyed when function returns.

	The session belongs to the account passed as the `shopify_account` keyword argument
	(document or name), or to the only enabled account when the caller passes none.
	"""

	@functools.wraps(func)
	def wrapper(*args, **kwargs):
		# no auth in testing
		if frappe.flags.in_test:
			return func(*args, **kwargs)

		account = kwargs.get("shopify_account")
		setting = get_shopify_account(account) if account else get_default_account()
		if setting.is_enabled():
			with shopify_session(setting):
				return func(*args, **kwargs)

	return wrapper


@contextmanager
def shopify_session(shopify_account):
	"""Temporary Shopify API session for one account, for code that holds the account itself."""
	# no auth in testing
	if frappe.flags.in_test:
		yield
		return

	setting = get_shopify_account(shopify_account)
	with Session.temp(setting.shopify_url, API_VERSION, _get_access_token(setting)):
		yield


def _get_access_token(setting):
	"""
	Get the appropriate access token based on authentication method.
	For OAuth, ensures token is valid and refreshes if needed.
	"""
	if setting.authentication_method == AUTH_METHOD_OAUTH:
		# Import here to avoid circular dependency
		from shopify_integration.shopify.oauth import get_valid_access_token

		try:
			return get_valid_access_token(setting)
		except Exception as e:
			create_shopify_log(
				status="Error",
				method="shopify_integration.shopify.connection._get_access_token",
				message=_("Failed to get valid OAuth access token"),
				exception=str(e),
			)
			frappe.throw(
				_("Failed to authenticate with Shopify using OAuth 2.0: {0}").format(str(e)),
				title=_("Authentication Error"),
			)
	else:
		# Static Token authentication (legacy / pre-Jan 2026 apps)
		token = setting.get_password("password", raise_exception=False)
		if not token:
			frappe.throw(
				_("Shopify access token is not configured"),
				title=_("Authentication Error"),
			)
		return token


_WEBHOOK_CREATE_MUTATION = """
mutation webhookSubscriptionCreate($topic: WebhookSubscriptionTopic!, $callbackUrl: URL!, $filter: String) {
	webhookSubscriptionCreate(
		topic: $topic
		webhookSubscription: {format: JSON, callbackUrl: $callbackUrl, filter: $filter}
	) {
		webhookSubscription {
			id
			topic
			filter
			endpoint {
				__typename
				... on WebhookHttpEndpoint {
					callbackUrl
				}
			}
		}
		userErrors {
			field
			message
		}
	}
}
"""

_WEBHOOK_SUBSCRIPTIONS_QUERY = """
query webhookSubscriptions {
	webhookSubscriptions(first: 250) {
		edges {
			node {
				id
				endpoint {
					__typename
					... on WebhookHttpEndpoint {
						callbackUrl
					}
				}
			}
		}
	}
}
"""

_WEBHOOK_FILTER_UPDATE_MUTATION = """
mutation webhookSubscriptionUpdate($id: ID!, $filter: String) {
	webhookSubscriptionUpdate(id: $id, webhookSubscription: {filter: $filter}) {
		webhookSubscription {
			id
			filter
		}
		userErrors {
			field
			message
		}
	}
}
"""

_WEBHOOK_DELETE_MUTATION = """
mutation webhookSubscriptionDelete($id: ID!) {
	webhookSubscriptionDelete(id: $id) {
		deletedWebhookSubscriptionId
		userErrors {
			field
			message
		}
	}
}
"""


def register_webhooks(
	shopify_url: str,
	password: str,
	extra_topics: list[str] | None = None,
	filters: dict[str, str] | None = None,
) -> list[dict]:
	"""Register required webhooks with shopify and return registered webhooks."""
	# clear all stale webhooks matching current site url before registering new ones
	unregister_webhooks(shopify_url, password)
	return create_webhooks(shopify_url, password, WEBHOOK_EVENTS + (extra_topics or []), filters)


def create_webhooks(
	shopify_url: str, password: str, topics: list[str], filters: dict[str, str] | None = None
) -> list[dict]:
	"""Subscribe this site to `topics`, keeping existing subscriptions. Returns those created.
	`filters` maps a topic to the Shopify search filter its subscription needs."""
	filters = filters or {}
	new_webhooks = []
	with Session.temp(shopify_url, API_VERSION, password):
		for topic in topics:
			response = json.loads(
				GraphQL().execute(
					_WEBHOOK_CREATE_MUTATION,
					{"topic": topic, "callbackUrl": get_callback_url(), "filter": filters.get(topic)},
				)
			)
			result = response.get("data", {}).get("webhookSubscriptionCreate") or {}
			user_errors = result.get("userErrors") or []

			if response.get("errors") or user_errors:
				create_shopify_log(
					status="Error",
					method="shopify_integration.shopify.connection.register_webhooks",
					message=_("Failed to register webhook for topic {0}.").format(topic)
					+ " "
					+ _(
						"If the error mentions the topic or access scopes, add the required"
						" Admin API access scopes to the app version in the Shopify Dev"
						" Dashboard and reinstall the app on the shop."
					),
					response_data=response,
					exception=response.get("errors") or user_errors,
				)
				continue

			webhook = result.get("webhookSubscription")
			if webhook:
				new_webhooks.append(webhook)

	return new_webhooks


def update_webhook_filter(shopify_url: str, password: str, webhook_id: str, webhook_filter: str) -> bool:
	"""Change which events a subscription delivers. Returns whether Shopify accepted it."""
	with Session.temp(shopify_url, API_VERSION, password):
		response = json.loads(
			GraphQL().execute(
				_WEBHOOK_FILTER_UPDATE_MUTATION,
				{"id": f"gid://shopify/WebhookSubscription/{webhook_id}", "filter": webhook_filter},
			)
		)
	result = response.get("data", {}).get("webhookSubscriptionUpdate") or {}
	user_errors = result.get("userErrors") or []
	if response.get("errors") or user_errors:
		create_shopify_log(
			status="Error",
			method="shopify_integration.shopify.connection.update_webhook_filter",
			message=_("Failed to update the filter of Shopify webhook {0}.").format(webhook_id),
			response_data=response,
			exception=response.get("errors") or user_errors,
		)
		return False
	return True


def unregister_webhooks(shopify_url: str, password: str) -> None:
	"""Unregister all webhooks from shopify that correspond to current site url."""
	url = get_current_domain_name()

	with Session.temp(shopify_url, API_VERSION, password):
		response = json.loads(GraphQL().execute(_WEBHOOK_SUBSCRIPTIONS_QUERY))
		if response.get("errors"):
			create_shopify_log(status="Error", response_data=response, exception=response["errors"])
			return

		edges = response.get("data", {}).get("webhookSubscriptions", {}).get("edges", [])

		for edge in edges:
			node = edge.get("node") or {}
			callback_url = (node.get("endpoint") or {}).get("callbackUrl", "")

			if url in callback_url:
				delete_response = json.loads(
					GraphQL().execute(_WEBHOOK_DELETE_MUTATION, {"id": node.get("id")})
				)
				delete_result = delete_response.get("data", {}).get("webhookSubscriptionDelete") or {}
				user_errors = delete_result.get("userErrors") or []

				if delete_response.get("errors") or user_errors:
					create_shopify_log(
						status="Error",
						response_data=delete_response,
						exception=delete_response.get("errors") or user_errors,
					)


def get_current_domain_name() -> str:
	"""Get current site domain name. E.g. test.erpnext.com

	If developer_mode is enabled and localtunnel_url is set in site config then domain  is set to localtunnel_url.
	"""
	if frappe.conf.developer_mode and frappe.conf.localtunnel_url:
		return frappe.conf.localtunnel_url
	else:
		return frappe.request.host


def get_callback_url() -> str:
	"""Shopify calls this url when new events occur to subscribed webhooks.

	If developer_mode is enabled and localtunnel_url is set in site config then callback url is set to localtunnel_url.
	"""
	url = get_current_domain_name()

	return f"https://{url}/api/method/shopify_integration.shopify.connection.store_request_data"


# Shopify calls this webhook endpoint without a session; every request is verified with
# the HMAC signature of the store it claims to come from before anything is processed.
@frappe.whitelist(allow_guest=True)  # nosemgrep: frappe-semgrep-rules.rules.security.guest-whitelisted-method
def store_request_data() -> None:
	"""Validate and enqueue webhooks of the account they belong to."""
	if frappe.request:
		hmac_header = frappe.get_request_header("X-Shopify-Hmac-Sha256")

		shopify_account = _get_webhook_account(frappe.request)
		_validate_request(frappe.request, hmac_header, shopify_account)

		data = json.loads(frappe.request.data)
		event = frappe.request.headers.get("X-Shopify-Topic")

		process_request(data, event, shopify_account)


def _get_webhook_account(req):
	"""The account an incoming webhook belongs to, by the shop domain Shopify sends with it.

	A request from a shop without an enabled account is logged and refused.
	"""
	shop_domain = normalize_shop_url(req.headers.get("X-Shopify-Shop-Domain"))
	account = (
		frappe.db.get_value(ACCOUNT_DOCTYPE, {"name": shop_domain, "enable_shopify": 1}, "name")
		if shop_domain
		else None
	)

	if not account:
		message = _("No enabled Shopify Account for shop {0}").format(shop_domain or _("(no shop domain)"))
		# A request signed by a disabled account is recorded for that account, so it can be
		# retried once the account is enabled again. Any other request gets no method: a retry
		# runs its body unchecked, and a request from an unknown shop would be handed to
		# whichever account happens to be the only enabled one.
		known_account = frappe.db.exists(ACCOUNT_DOCTYPE, shop_domain) if shop_domain else None
		retryable = bool(known_account) and _is_signed_by(req, known_account)
		create_shopify_log(
			status="Error",
			request_data=frappe.safe_decode(req.data),
			message=message,
			method=EVENT_MAPPER.get(req.headers.get("X-Shopify-Topic")) if retryable else None,
			shopify_account=known_account if retryable else None,
		)
		frappe.throw(message)

	return frappe.get_doc(ACCOUNT_DOCTYPE, account)


def process_request(data, event, shopify_account=None):
	# create log
	log = create_shopify_log(method=EVENT_MAPPER[event], request_data=data, shopify_account=shopify_account)

	# enqueue backround job
	frappe.enqueue(
		method=EVENT_MAPPER[event],
		queue="short",
		timeout=300,
		is_async=True,
		**{
			"payload": data,
			"request_id": log.name,
			"shopify_account": get_account_name(shopify_account),
		},
	)


def get_webhook_secret(setting) -> str | None:
	"""Secret Shopify signs the account's webhooks with: an OAuth app signs with its client secret."""
	if setting.authentication_method == AUTH_METHOD_OAUTH:
		return setting.get_password("client_secret", raise_exception=False)
	return setting.shared_secret


def _is_signed_by(req, shopify_account) -> bool:
	"""Whether the request carries a valid signature made with the account's secret."""
	secret_key = get_webhook_secret(get_shopify_account(shopify_account))
	hmac_header = req.headers.get("X-Shopify-Hmac-Sha256")
	if not secret_key or not hmac_header:
		return False

	sig = base64.b64encode(hmac.new(secret_key.encode("utf8"), req.data, hashlib.sha256).digest())
	return hmac.compare_digest(sig, hmac_header.encode())


def _validate_request(req, hmac_header, shopify_account):
	"""Verify the raw webhook body with the account's signing secret."""
	secret_key = get_webhook_secret(get_shopify_account(shopify_account))
	request_data = frappe.safe_decode(req.data)

	if not secret_key:
		create_shopify_log(
			status="Error",
			request_data=request_data,
			exception="Secret key not configured",
			shopify_account=shopify_account,
		)
		frappe.throw(_("Webhook validation failed: Secret key not configured"))

	if not hmac_header:
		create_shopify_log(
			status="Error",
			request_data=request_data,
			exception="Missing HMAC header",
			shopify_account=shopify_account,
		)
		frappe.throw(_("Unverified Webhook Data"))

	sig = base64.b64encode(hmac.new(secret_key.encode("utf8"), req.data, hashlib.sha256).digest())

	# Timing-safe comparison to prevent signature timing attacks
	if not hmac.compare_digest(sig, hmac_header.encode()):
		create_shopify_log(status="Error", request_data=request_data, shopify_account=shopify_account)
		frappe.throw(_("Unverified Webhook Data"))
