"""
Kindly Guides MCP server for ChatGPT.

Tools (all read-only):
  - ask_claude          : ask Anthropic Claude a question
  - shop_overview       : shop name, domain, product + order counts
  - list_products       : all guides with status, price and link
  - get_product         : full details of one guide (by handle)
  - list_collections    : collections with product counts
  - list_orders         : recent orders (no customer personal data)
  - sales_summary       : revenue + units per guide for a period

Security: the MCP endpoint only answers at  /<MCP_SECRET>/mcp .
Without MCP_SECRET the server refuses to start.
"""

import asyncio
import hmac
import os
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import anthropic
import httpx
import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations

# ---------------------------------------------------------------- config
PORT = int(os.environ.get("PORT", "10000"))
MCP_SECRET = os.environ.get("MCP_SECRET", "").strip()
SHOP = os.environ.get("SHOPIFY_STORE", "").strip()          # e.g. ic211f-w1.myshopify.com
CLIENT_ID = os.environ.get("SHOPIFY_CLIENT_ID", "").strip()
CLIENT_SECRET = os.environ.get("SHOPIFY_CLIENT_SECRET", "").strip()
API_VERSION = os.environ.get("SHOPIFY_API_VERSION", "2026-10").strip()

READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

# Public server behind Render's domain: allow any Host header.
# Access is protected by the secret path instead.
mcp = FastMCP(
    "Kindly Guides",
    host="0.0.0.0",
    stateless_http=True,
    json_response=True,
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)


# ---------------------------------------------------------------- shopify
class ShopifyError(Exception):
    pass


_token = {"value": None, "expires": 0.0}
_token_lock = asyncio.Lock()


async def _access_token(client: httpx.AsyncClient) -> str:
    """Client-credentials grant; tokens last ~24h, refreshed 5 min early."""
    async with _token_lock:
        if _token["value"] and time.time() < _token["expires"] - 300:
            return _token["value"]
        if not (SHOP and CLIENT_ID and CLIENT_SECRET):
            raise ShopifyError(
                "Server configuration error: SHOPIFY_STORE, SHOPIFY_CLIENT_ID or "
                "SHOPIFY_CLIENT_SECRET is missing."
            )
        r = await client.post(
            f"https://{SHOP}/admin/oauth/access_token",
            data={
                "grant_type": "client_credentials",
                "client_id": CLIENT_ID,
                "client_secret": CLIENT_SECRET,
            },
            headers={"Accept": "application/json"},
        )
        if r.status_code != 200:
            raise ShopifyError(f"Shopify token request failed ({r.status_code}): {r.text[:300]}")
        data = r.json()
        _token["value"] = data["access_token"]
        _token["expires"] = time.time() + int(data.get("expires_in", 86399))
        return _token["value"]


async def gql(query: str, variables: dict | None = None) -> dict:
    async with httpx.AsyncClient(timeout=30.0) as client:
        token = await _access_token(client)
        r = await client.post(
            f"https://{SHOP}/admin/api/{API_VERSION}/graphql.json",
            json={"query": query, "variables": variables or {}},
            headers={"X-Shopify-Access-Token": token, "Content-Type": "application/json"},
        )
        if r.status_code == 401:
            _token["value"] = None
        if r.status_code != 200:
            raise ShopifyError(f"Shopify API error ({r.status_code}): {r.text[:300]}")
        body = r.json()
        if body.get("errors"):
            raise ShopifyError(f"Shopify GraphQL error: {body['errors']}")
        return body["data"]


def _money(m: dict | None) -> str:
    if not m:
        return "-"
    return f"{float(m['amount']):.2f} {m['currencyCode']}"


async def _safe(coro):
    try:
        return await coro
    except ShopifyError as e:
        return str(e)
    except httpx.HTTPError as e:
        return f"Network error talking to Shopify: {e}"


# ---------------------------------------------------------------- tools
@mcp.tool(annotations=READ_ONLY)
def ask_claude(question: str) -> str:
    """Ask Anthropic Claude a question and return its response."""
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return "Server configuration error: ANTHROPIC_API_KEY is missing."
    client = anthropic.Anthropic(api_key=key, timeout=45.0)
    response = client.messages.create(
        model=os.environ.get("CLAUDE_MODEL", "claude-sonnet-4-5"),
        max_tokens=1200,
        messages=[{"role": "user", "content": question}],
    )
    return "\n".join(block.text for block in response.content if block.type == "text")


@mcp.tool(annotations=READ_ONLY)
async def shop_overview() -> str:
    """Kindly Guides shop overview: name, domain, currency, number of guides and orders."""

    async def run():
        d = await gql(
            """{ shop { name primaryDomain { url } currencyCode ianaTimezone plan { publicDisplayName } }
                 productsCount { count } ordersCount { count } }"""
        )
        s = d["shop"]
        return (
            f"Shop: {s['name']} ({s['primaryDomain']['url']})\n"
            f"Plan: {s['plan']['publicDisplayName']} | Currency: {s['currencyCode']} | "
            f"Timezone: {s['ianaTimezone']}\n"
            f"Products (guides): {d['productsCount']['count']}\n"
            f"Orders (visible to this app): {d['ordersCount']['count']}"
        )

    return await _safe(run())


@mcp.tool(annotations=READ_ONLY)
async def list_products() -> str:
    """List all Kindly Guides products (guides) with status, price, handle and shop link."""

    async def run():
        d = await gql(
            """{ products(first: 100, sortKey: CREATED_AT) { nodes {
                   title handle status onlineStoreUrl createdAt
                   priceRangeV2 { minVariantPrice { amount currencyCode } } } } }"""
        )
        rows = d["products"]["nodes"]
        if not rows:
            return "No products found."
        out = []
        for p in rows:
            out.append(
                f"- {p['title']}\n  handle: {p['handle']} | status: {p['status']} | "
                f"price: {_money(p['priceRangeV2']['minVariantPrice'])} | "
                f"created: {p['createdAt'][:10]}\n  link: {p['onlineStoreUrl'] or '(not published)'}"
            )
        return f"{len(rows)} products:\n" + "\n".join(out)

    return await _safe(run())


@mcp.tool(annotations=READ_ONLY)
async def get_product(handle: str) -> str:
    """Full details of one guide by its handle (from list_products): description, SEO, tags, price, image."""

    async def run():
        d = await gql(
            """query($h: String!) { productByIdentifier(identifier: { handle: $h }) {
                   title handle status onlineStoreUrl description tags productType vendor
                   seo { title description }
                   featuredMedia { preview { image { url } } }
                   variants(first: 10) { nodes { title price sku } } } }""",
            {"h": handle},
        )
        p = d["productByIdentifier"]
        if not p:
            return f"No product with handle '{handle}'. Use list_products to see handles."
        variants = "\n".join(f"  - {v['title']}: {v['price']}" for v in p["variants"]["nodes"])
        img = (((p.get("featuredMedia") or {}).get("preview") or {}).get("image") or {}).get("url")
        return (
            f"{p['title']} ({p['status']})\nLink: {p['onlineStoreUrl'] or '(not published)'}\n"
            f"Type: {p['productType'] or '-'} | Vendor: {p['vendor']} | Tags: {', '.join(p['tags']) or '-'}\n"
            f"SEO title: {p['seo']['title'] or '-'}\nSEO description: {p['seo']['description'] or '-'}\n"
            f"Image: {img or '-'}\nVariants:\n{variants}\n\nDescription:\n{p['description']}"
        )

    return await _safe(run())


@mcp.tool(annotations=READ_ONLY)
async def list_collections() -> str:
    """List the shop's collections (topic areas) with how many guides each contains."""

    async def run():
        d = await gql(
            """{ collections(first: 100) { nodes { title handle productsCount { count } } } }"""
        )
        rows = d["collections"]["nodes"]
        if not rows:
            return "No collections found."
        return "\n".join(
            f"- {c['title']} (handle: {c['handle']}): {c['productsCount']['count']} products" for c in rows
        )

    return await _safe(run())


ORDERS_QUERY = """query($q: String!, $first: Int!, $after: String) {
  orders(first: $first, after: $after, query: $q, sortKey: CREATED_AT, reverse: true) {
    pageInfo { hasNextPage endCursor }
    nodes {
      name createdAt test cancelledAt displayFinancialStatus
      currentTotalPriceSet { shopMoney { amount currencyCode } }
      lineItems(first: 20) { nodes { title quantity
        originalTotalSet { shopMoney { amount currencyCode } } } }
    } } }"""


def _since(days: int) -> str:
    days = max(1, min(int(days), 365))
    return (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%d")


@mcp.tool(annotations=READ_ONLY)
async def list_orders(days: int = 30, limit: int = 25) -> str:
    """Recent orders from the last `days` days (newest first, max `limit`, up to 100).
    Shows order number, date, total, payment status and guides bought. No customer personal data."""

    async def run():
        n = max(1, min(int(limit), 100))
        d = await gql(ORDERS_QUERY, {"q": f"created_at:>={_since(days)}", "first": n, "after": None})
        rows = d["orders"]["nodes"]
        if not rows:
            return f"No orders in the last {days} days."
        out = []
        for o in rows:
            items = ", ".join(f"{li['quantity']}x {li['title']}" for li in o["lineItems"]["nodes"])
            flags = (" [TEST]" if o["test"] else "") + (" [CANCELLED]" if o["cancelledAt"] else "")
            out.append(
                f"- {o['name']} | {o['createdAt'][:16].replace('T', ' ')} UTC | "
                f"{_money(o['currentTotalPriceSet']['shopMoney'])} | {o['displayFinancialStatus']}{flags}\n  {items}"
            )
        more = "\n(more orders exist - raise limit or use sales_summary)" if d["orders"]["pageInfo"]["hasNextPage"] else ""
        return f"{len(rows)} orders in the last {days} days:\n" + "\n".join(out) + more

    return await _safe(run())


@mcp.tool(annotations=READ_ONLY)
async def sales_summary(days: int = 30) -> str:
    """Sales summary for the last `days` days: order count, revenue and units/revenue per guide.
    Test and cancelled orders are excluded."""

    async def run():
        q = f"created_at:>={_since(days)}"
        after, orders = None, []
        for _ in range(20):  # max 2000 orders
            d = await gql(ORDERS_QUERY, {"q": q, "first": 100, "after": after})
            orders += d["orders"]["nodes"]
            if not d["orders"]["pageInfo"]["hasNextPage"]:
                break
            after = d["orders"]["pageInfo"]["endCursor"]
        real = [o for o in orders if not o["test"] and not o["cancelledAt"]]
        if not real:
            return f"No (non-test) orders in the last {days} days."
        cur = real[0]["currentTotalPriceSet"]["shopMoney"]["currencyCode"]
        revenue = sum(float(o["currentTotalPriceSet"]["shopMoney"]["amount"]) for o in real)
        per = defaultdict(lambda: [0, 0.0])
        for o in real:
            for li in o["lineItems"]["nodes"]:
                per[li["title"]][0] += li["quantity"]
                per[li["title"]][1] += float(li["originalTotalSet"]["shopMoney"]["amount"])
        lines = "\n".join(
            f"- {t}: {u} sold, {r:.2f} {cur}" for t, (u, r) in sorted(per.items(), key=lambda x: -x[1][1])
        )
        return (
            f"Last {days} days: {len(real)} orders, revenue {revenue:.2f} {cur} "
            f"(average {revenue / len(real):.2f} {cur} per order)\nPer guide (before discounts):\n{lines}"
        )

    return await _safe(run())


# ---------------------------------------------------------------- secret path
class SecretPath:
    """Only /<secret>/... reaches MCP. '/' answers 'ok' for Render's health check."""

    def __init__(self, app, secret: str):
        self.app, self.prefix = app, f"/{secret}"

    async def _plain(self, send, status: int, text: bytes):
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", b"text/plain")]})
        await send({"type": "http.response.body", "body": text})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)  # lifespan
        path = scope.get("path", "")
        if path in ("/", "/health"):
            return await self._plain(send, 200, b"ok")
        head = path[: len(self.prefix)]
        if not (hmac.compare_digest(head, self.prefix) and path[len(self.prefix):].startswith("/")):
            return await self._plain(send, 404, b"not found")
        scope = dict(scope)
        scope["path"] = path[len(self.prefix):]
        scope["raw_path"] = scope["path"].encode()
        await self.app(scope, receive, send)


if __name__ == "__main__":
    if len(MCP_SECRET) < 16:
        raise SystemExit("MCP_SECRET must be set (at least 16 characters).")
    app = SecretPath(mcp.streamable_http_app(), MCP_SECRET)
    uvicorn.run(app, host="0.0.0.0", port=PORT)
