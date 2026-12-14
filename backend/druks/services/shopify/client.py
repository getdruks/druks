import httpx

from druks.services.client import ServiceClient

from .exceptions import ShopifyError

# Shopify changes its Admin API in a new version every three months, and supports each version
# for at least 12 months. Each call names this version, so an answer keeps its shape.
API_VERSION = "2026-10"
# Shopify refuses a query that can cost more than 1,000 points, and each node of a page adds to
# the cost. So a list asks for 100 nodes a page, though Shopify gives up to 250.
PRODUCTS = """
query ($query: String, $after: String) {
  products(first: 100, after: $after, query: $query) {
    nodes { id title handle status tags descriptionHtml updatedAt }
    pageInfo { hasNextPage endCursor }
  }
}
"""
ORDERS = """
query ($query: String, $after: String) {
  orders(first: 100, after: $after, query: $query, reverse: true) {
    nodes {
      id name processedAt displayFinancialStatus displayFulfillmentStatus
      totalPriceSet { shopMoney { amount currencyCode } }
    }
    pageInfo { hasNextPage endCursor }
  }
}
"""
PRODUCT_UPDATE = """
mutation ($product: ProductUpdateInput!) {
  productUpdate(product: $product) {
    product { id title handle status tags descriptionHtml updatedAt }
    userErrors { field message }
  }
}
"""


class ShopifyClient(ServiceClient):
    """Shopify's GraphQL Admin API at one store, as the app that the store installed. Each call
    sends a query of Shopify's GraphQL with its variables, and returns Shopify's answer. A list
    returns the nodes of each page, in order."""

    name = "Shopify"
    error = ShopifyError

    def __init__(self, shop: str, access_token: str) -> None:
        self.url = f"https://{shop}.myshopify.com/admin/api/{API_VERSION}"
        self.headers = {"x-shopify-access-token": access_token}

    def get_error_message(self, response: httpx.Response) -> str:
        errors = response.json()["errors"]
        if type(errors) is str:
            return errors
        if type(errors) is dict:
            # Shopify names each parameter of a request that it could not read.
            return "; ".join(f"{name}: {problem}" for name, problem in errors.items())
        return "; ".join(error["message"] for error in errors)

    async def query(self, query: str, variables: dict | None = None) -> dict:
        """The ``data`` of Shopify's answer to ``query``, a query or a mutation of the GraphQL
        Admin API: ``POST /graphql.json``. Shopify answers an error of the query with HTTP 200
        and ``errors``, such as THROTTLED when the store has too few points left for the cost
        of the query. Such an answer raises ShopifyError too."""
        response = await self.send(
            "POST", "/graphql.json", json={"query": query, "variables": variables or {}}
        )
        answer = response.json()
        if answer.get("errors"):
            raise ShopifyError(
                f"{self.name} answered POST {self.url}/graphql.json with errors: "
                f"{self.get_error_message(response)}"
            )
        return answer["data"]

    async def list_nodes(self, query: str, key: str, variables: dict) -> list[dict]:
        """The nodes of each page of the connection ``key`` that ``query`` reads, in order.
        ``query`` takes the cursor ``$after``, and reads the ``nodes`` and the ``pageInfo`` of
        the connection."""
        page = (await self.query(query, variables))[key]
        nodes = page["nodes"]
        while page["pageInfo"]["hasNextPage"]:
            cursor = {"after": page["pageInfo"]["endCursor"]}
            page = (await self.query(query, {**variables, **cursor}))[key]
            nodes += page["nodes"]
        return nodes

    async def list_products(self, query: str | None = None) -> list[dict]:
        """The products that ``query`` finds, in the order of their IDs: the ``products``
        query. Each product has its ID, title, handle, status, tags, HTML description and the
        time of its last change. ``query`` is Shopify's search syntax, such as
        ``tag:sale status:active``. With no query, each product of the store."""
        return await self.list_nodes(PRODUCTS, "products", {"query": query})

    async def list_orders(self, query: str | None = None) -> list[dict]:
        """The orders that ``query`` finds, the last processed first: the ``orders`` query.
        Each order has its ID, name, time of processing, financial and fulfillment status, and
        total price in the currency of the store, and no data of its customer. ``query`` is
        Shopify's search syntax, such as ``created_at:>=2026-12-01``. Shopify gives only the
        orders of the last 60 days."""
        return await self.list_nodes(ORDERS, "orders", {"query": query})

    async def update_product(self, product: dict) -> dict:
        """Set the fields of ``product``, Shopify's ``ProductUpdateInput``, on the product of its
        ``id``, and return the product with the fields that ``list_products`` gives: the
        ``productUpdate`` mutation. ``tags`` replaces each tag of the product. A user error of
        the mutation, such as a blank title, raises ShopifyError. Shopify documents no
        idempotency key for ``productUpdate``, so an update that runs again sets the same
        fields again."""
        payload = (await self.query(PRODUCT_UPDATE, {"product": product}))["productUpdate"]
        reasons = []
        for error in payload["userErrors"]:
            # A user error names the field of the input that it is about, or no field.
            field = ".".join(error["field"] or [])
            reasons.append(f"{field}: {error['message']}" if field else error["message"])
        if reasons:
            raise ShopifyError(f"Shopify refused productUpdate: {'; '.join(reasons)}")
        return payload["product"]
