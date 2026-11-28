# Kindly Guides MCP server for ChatGPT

Lets ChatGPT read the Kindly Guides Shopify shop (read-only) and ask Claude.

| Tool | What it does |
|---|---|
| `shop_overview` | Shop name, domain, plan, number of guides and orders |
| `list_products` | All guides with status, price, handle, link |
| `get_product` | Full details of one guide (description, SEO, image) |
| `list_collections` | Collections and product counts |
| `list_orders` | Recent orders (no customer personal data) |
| `sales_summary` | Revenue and units per guide for a period (test orders excluded) |
| `ask_claude` | Ask Claude a question |

Nothing can be changed in the shop – the Shopify app only gets read scopes.

## 1. Shopify app (once)

1. Shopify Admin → Settings → Apps → *Develop apps* → **Build apps in Dev Dashboard**.
2. Create app, name: `ChatGPT MCP`.
3. New version → Access scopes: `read_products`, `read_orders` → Release.
4. Install the app on the Kindly Guides store.
5. App → Settings: copy **Client ID** and **Client secret**.

## 2. Render

1. Render → New → Blueprint → choose this GitHub repo (or the existing service picks up the new commit).
2. Fill in `SHOPIFY_CLIENT_ID`, `SHOPIFY_CLIENT_SECRET`, `ANTHROPIC_API_KEY`.
   `MCP_SECRET` is generated automatically (existing service: Environment → add `MCP_SECRET` with a long random value).
3. Deploy. `https://<app>.onrender.com/health` must show `ok`.

## 3. ChatGPT

1. ChatGPT → Settings → Apps / Connectors → Advanced → Developer mode on
   (newer accounts: chatgpt.com/plugins → Add → Create custom MCP server).
2. URL: `https://<app>.onrender.com/<MCP_SECRET>/mcp`
3. Authentication: **No authentication** (the secret in the URL protects it).
4. In a chat: enable the connector and ask e.g. "How many guides did I sell in the last 30 days?"

**Never share the URL** – whoever has it can read shop data and use your Claude credit.
If it leaks: change `MCP_SECRET` on Render and update the URL in ChatGPT.

Note: Payhip sales only appear here if the order also exists in Shopify.
