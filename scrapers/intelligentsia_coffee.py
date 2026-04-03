#!/usr/bin/env python3
"""
intelligentsia_coffee.py
Scrapes Intelligentsia Coffee products from intelligentsia.com/collections/coffee
Filtered by CoffeeType: Blend, Single Origin, Special Selection, Seasonal Blend

Strategy:
  1. Load each collection page with Firefox (handles Cloudflare).
  2. Extract product data from window.ShopifyAnalytics.meta.products.
  3. Extract coffee-type tags and flavor notes from .pi DOM elements.
  4. Fetch /collections/coffee/products.json for full product tags (flavor notes).
  5. Paginate until a page yields 0 new products.

Usage:
  python scrapers/intelligentsia_coffee.py          # normal run
  python scrapers/intelligentsia_coffee.py --debug  # also save debug screenshot
"""

import asyncio
import json
import re
import sys
from pathlib import Path

from playwright.async_api import async_playwright

DEBUG = "--debug" in sys.argv
DEBUG_TAGS = "--debug-tags" in sys.argv

BASE_URL = "https://www.intelligentsia.com"
COLLECTION_URL = f"{BASE_URL}/collections/coffee"

OUTPUT_JS = Path(__file__).parent.parent / "intelligentsia_products.js"

# Shopify tag prefix used by Intelligentsia for flavor profile notes
FLAVOR_PREFIX_RE = re.compile(r'^flavor[- _]profile[:\s]+(.+)$', re.IGNORECASE)


# ── Helpers ──────────────────────────────────────────────────────────────────

def clean_image(url: str) -> str:
    return ("https:" + url) if url.startswith("//") else url


def format_price(value) -> str:
    try:
        cents = float(value)
        if cents > 500:
            cents = cents / 100
        return f"${cents:.2f}"
    except (ValueError, TypeError):
        return str(value) if value else ""


def extract_flavor_note(tag: str) -> str | None:
    """Return the flavor note value if the tag is a Flavor Profile tag, else None."""
    m = FLAVOR_PREFIX_RE.match(tag.strip())
    return m.group(1).strip() if m else None


# Matches a "Flavor Profile:" line in body_html — requires an explicit colon
# after "Flavor Profile" (possibly separated by a closing HTML tag).
# Examples matched:
#   <strong>Flavor Profile</strong>: Maraschino Cherry, Pomegranate
#   Flavor Profile: Chocolate · Molasses
# NOT matched:
#   Flavor Profile Variety Bundle (no colon — product name, not a label)
FLAVOR_HTML_RE = re.compile(
    r'Flavor\s+Profile\s*(?:<[^>]+>)?\s*:\s*([^<\n]{3,})',
    re.IGNORECASE
)


def extract_flavor_from_html(body_html: str) -> list[str]:
    """Parse flavor notes out of a Shopify product's body_html field."""
    if not body_html:
        return []
    m = FLAVOR_HTML_RE.search(body_html)
    if not m:
        return []
    raw = m.group(1).strip()
    # Split on · or , only — preserve + within notes like "Apple + Raw Sugar"
    notes = [n.strip() for n in re.split(r'[·,]', raw) if n.strip()]
    return notes


def classify_by_tags(tags: list[str]) -> str:
    lower_tags = [t.lower() for t in tags]
    for t in lower_tags:
        if "seasonal" in t:
            return "Seasonal Blend"
        if "single origin" in t or "single-origin" in t:
            return "Single Origin"
        if "blend" in t:
            return "Blend"
    return "Special Selection"


def classify_by_name(name: str, handle: str) -> str:
    lower = (name + " " + handle).lower()
    if "seasonal" in lower:
        return "Seasonal Blend"
    if "blend" in lower:
        return "Blend"
    if "single" in lower or "origin" in lower:
        return "Single Origin"
    return "Special Selection"


# ── Fetch flavor notes from collection JSON API ───────────────────────────────

async def fetch_all_tags(page) -> dict[str, list[str]]:
    """
    Fetch product tags for the entire coffee collection via the Shopify JSON API.
    Returns {handle: [flavor_note, ...]} for products that have flavor notes.
    """
    tags_by_handle: dict[str, list[str]] = {}
    api_page = 1

    while True:
        api_url = f"{BASE_URL}/collections/coffee/products.json?limit=250&page={api_page}"
        print(f"  Fetching tags: {api_url}")

        data = await page.evaluate(f"""
            async () => {{
                try {{
                    const r = await fetch("{api_url}");
                    if (!r.ok) return null;
                    return await r.json();
                }} catch(e) {{ return null; }}
            }}
        """)

        if not data or not data.get("products"):
            break

        for product in data["products"]:
            handle = product.get("handle", "")
            raw_tags = product.get("tags", [])
            # tags may come as a comma-separated string on some Shopify versions
            if isinstance(raw_tags, str):
                raw_tags = [t.strip() for t in raw_tags.split(",")]
            notes = [n for t in raw_tags if t and (n := extract_flavor_note(t))]
            # Do NOT fall back to body_html: it contains abbreviated marketing notes
            # (e.g. "Caramel + Stone Fruit") that differ from the real tasting notes
            # on the product page. Products without tag-based notes will be fetched
            # individually via fetch_flavor_from_product_page.
            if DEBUG_TAGS and raw_tags and not notes:
                print(f"    no flavor notes for '{product.get('title', handle)}': {raw_tags}")
            if handle and notes:
                tags_by_handle[handle] = notes

        if len(data["products"]) < 250:
            break
        api_page += 1

    print(f"  Tags fetched for {len(tags_by_handle)} products")
    return tags_by_handle


# ── Collection scraper ────────────────────────────────────────────────────────

async def scrape_collection(page, url: str, flavor_tags: dict[str, list[str]]) -> dict[str, dict]:
    """
    Scrape all pages of a collection URL.
    Returns a dict keyed by product handle.
    """
    results: dict[str, dict] = {}
    page_num = 1

    while True:
        paged_url = f"{url}?page={page_num}"
        print(f"  {paged_url}")
        try:
            await page.goto(paged_url, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"    goto warning: {e}", file=sys.stderr)

        await page.wait_for_timeout(6000)

        # ── Extract product data from ShopifyAnalytics ────────────────────────
        analytics_products = await page.evaluate("""
            () => {
                try {
                    const meta = window.ShopifyAnalytics && window.ShopifyAnalytics.meta;
                    if (meta && Array.isArray(meta.products)) {
                        return meta.products;
                    }
                } catch(e) {}
                return [];
            }
        """)

        if not analytics_products:
            html = await page.content()
            match = re.search(r'"products"\s*:\s*(\[.*?\])', html, re.DOTALL)
            if match:
                try:
                    analytics_products = json.loads(match.group(1))
                    print(f"    (extracted from page source: {len(analytics_products)} products)")
                except json.JSONDecodeError:
                    pass

        if not analytics_products:
            if DEBUG:
                html = await page.content()
                debug_path = Path(__file__).parent.parent / f"debug_intelligentsia_page{page_num}.html"
                debug_path.write_text(html, encoding="utf-8")
                print(f"    No products found — page source saved to {debug_path.name}")
            break

        # ── Extract category tags + tasting notes from DOM ───────────────────
        dom_tags = await page.evaluate("""
            () => {
                const out = {};
                // Selectors that may contain tasting/flavor notes on a product card
                const noteSelectors = [
                    ".pi__tasting-notes",
                    ".pi__notes",
                    ".pi__description",
                    ".pi__subtitle",
                    "[class*='tasting']",
                    "[class*='flavor']",
                    "[class*='notes']",
                ];
                document.querySelectorAll(".pi").forEach(card => {
                    const link = card.querySelector("a[href*='/products/']");
                    if (!link) return;
                    const m = link.getAttribute("href").match(/\\/products\\/([^?#/]+)/);
                    if (!m) return;
                    const handle = m[1];
                    const tags = Array.from(
                        card.querySelectorAll(".pi__tags li.pi__tag, .pi__tags .pi__tag")
                    ).map(el => el.textContent.trim()).filter(Boolean);

                    // Try to find tasting notes in common card sub-elements
                    let notes = [];
                    for (const sel of noteSelectors) {
                        const el = card.querySelector(sel);
                        if (el) {
                            const text = el.textContent.trim();
                            if (text) {
                                notes = text.split(/[·,]/).map(s => s.trim()).filter(Boolean);
                                break;
                            }
                        }
                    }

                    out[handle] = { tags, notes };
                });
                return out;
            }
        """)

        print(f"    {len(analytics_products)} analytics products, {len(dom_tags)} DOM tag sets")

        new_count = 0
        for item in analytics_products:
            handle = item.get("handle", "")
            if not handle or handle in results:
                continue

            variants = item.get("variants", [])
            variant = variants[0] if variants else {}

            price_raw = variant.get("price", item.get("price", ""))
            compare_raw = variant.get("compare_at_price") or item.get("compareAtPrice")

            price = format_price(price_raw)
            original_price = None
            if compare_raw:
                try:
                    cp = float(compare_raw)
                    pp = float(price_raw) if price_raw else 0
                    if cp > 500:
                        cp = cp / 100
                    if pp > 500:
                        pp = pp / 100
                    if cp > pp:
                        original_price = f"${cp:.2f}"
                except (ValueError, TypeError):
                    pass

            card_data = dom_tags.get(handle, {})
            tags = card_data.get("tags", []) if isinstance(card_data, dict) else card_data
            dom_notes = card_data.get("notes", []) if isinstance(card_data, dict) else []

            coffee_type = classify_by_tags(tags) if tags else classify_by_name(
                item.get("name", ""), handle
            )

            image = item.get("featured_image", {})
            image_url = clean_image(
                image.get("url", "") if isinstance(image, dict) else (str(image) if image else "")
            )

            name = item.get("name", variant.get("name", handle))
            # Priority: JSON API tag-based notes > product-page visit (fallback below)
            # DOM card notes are collection-page teasers and are intentionally ignored.
            flavor_notes = flavor_tags.get(handle, [])

            results[handle] = {
                "id": str(item.get("id", "")),
                "variantId": str(variant.get("id", "")),
                "name": name,
                "flavorNotes": flavor_notes,
                "image": image_url,
                "productUrl": f"{BASE_URL}/products/{handle}",
                "price": price,
                "originalPrice": original_price,
                "coffeeType": coffee_type,
            }
            new_count += 1

        print(f"    {new_count} new products (total so far: {len(results)})")

        if new_count == 0 or len(analytics_products) < 24:
            break
        page_num += 1

    return results


# ── Product-page flavor scraper ───────────────────────────────────────────────

async def fetch_flavor_from_product_page(page, product_url: str) -> list[str]:
    """
    Visit a product page and extract flavor notes from the custom element:
      <pv-description__flavor-text>
    Returns a list of flavor strings, or [] if none found.
    """
    try:
        await page.goto(product_url, wait_until="domcontentloaded", timeout=60000)
    except Exception as e:
        print(f"    goto warning ({product_url}): {e}", file=sys.stderr)
        return []

    # Wait for flavor elements to appear, up to 10 s
    try:
        await page.wait_for_selector(".pv-description__flavor-text", timeout=10000)
    except Exception:
        pass  # element may not exist on every product page (e.g. bundles)

    notes = await page.evaluate("""
        () => Array.from(
            document.querySelectorAll(".pv-description__flavor-text")
        ).map(el => el.textContent.trim()).filter(Boolean)
    """)

    return notes or []


# ── Main scrape ───────────────────────────────────────────────────────────────

async def scrape() -> list[dict]:
    async with async_playwright() as pw:
        browser = await pw.firefox.launch(headless=True)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
        )
        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
        page = await context.new_page()

        # First, load the collection page so cookies/session are set, then fetch tags
        print(f"\nLoading collection page for session…")
        await page.goto(COLLECTION_URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(4000)

        print(f"\nFetching flavor notes via JSON API…")
        flavor_tags = await fetch_all_tags(page)

        print(f"\nScraping: {COLLECTION_URL}")
        all_products = await scrape_collection(page, COLLECTION_URL, flavor_tags)

        # ── Fetch definitive flavor notes from every product page ────────────
        # Product pages are the ground truth; JSON API tags can be stale.
        print(f"\nFetching flavor notes from {len(all_products)} product pages…")
        for p in all_products.values():
            print(f"  {p['productUrl']}")
            notes = await fetch_flavor_from_product_page(page, p["productUrl"])
            if notes:
                p["flavorNotes"] = notes
                print(f"    → {notes}")
            elif p["flavorNotes"]:
                print(f"    → (page empty, keeping API notes: {p['flavorNotes']})")

        if DEBUG:
            await page.screenshot(
                path=str(Path(__file__).parent.parent / "debug_intelligentsia.png"),
                full_page=False,
            )
            print("  Debug screenshot saved")

        await browser.close()
        return list(all_products.values())


# ── intelligentsia_products.js template ──────────────────────────────────────

JS_TEMPLATE = """\
/* AUTO-GENERATED by scrapers/intelligentsia_coffee.py — do not edit by hand */

const products = {data};

/* ── Filter ────────────────────────────────────────────── */
function filterProducts(query) {{
  const q = query.toLowerCase();
  const rows = document.querySelectorAll("#product-rows tr[data-name]");
  rows.forEach(row => {{
    row.style.display = row.dataset.name.includes(q) ? "" : "none";
  }});
}}

/* ── Render ────────────────────────────────────────────── */
function renderProducts() {{
  const tbody = document.getElementById("product-rows");
  if (!tbody) return;

  if (!products.length) {{
    tbody.innerHTML = `
      <tr>
        <td colspan="4" style="text-align:center;padding:2rem;color:#888;">
          No products found.
        </td>
      </tr>`;
    return;
  }}

  tbody.innerHTML = products.map(p => {{
    const priceHTML = p.originalPrice
      ? `<span class="original">${{p.originalPrice}}</span><span class="sale">${{p.price}}</span>`
      : p.price;

    const imgTag = p.image
      ? `<img src="${{p.image}}" alt="${{p.name}}" onerror="this.src='placeholder.svg'" />`
      : `<img src="placeholder.svg" alt="${{p.name}}" />`;

    const notesHTML = p.flavorNotes && p.flavorNotes.length
      ? `<span class="flavor-notes">${{p.flavorNotes.join(" · ")}}</span>`
      : "";

    return `
      <tr data-name="${{p.name.toLowerCase()}}">
        <td class="img-cell">
          <a href="${{p.productUrl}}" target="_blank" rel="noopener noreferrer">
            ${{imgTag}}
          </a>
        </td>
        <td class="name-cell">
          <a href="${{p.productUrl}}" target="_blank" rel="noopener noreferrer"
             style="text-decoration:none;color:inherit;">
            ${{p.name}}
          </a>
          ${{notesHTML}}
        </td>
        <td class="price-cell">${{priceHTML}}</td>
        <td class="filters-cell">
          <span class="filter-chip">${{p.coffeeType || "Coffee"}}</span>
        </td>
      </tr>
    `;
  }}).join("");
}}

renderProducts();
"""


# ── Main ──────────────────────────────────────────────────────────────────────

async def main():
    products = await scrape()

    if not products:
        print("\nNo products scraped — intelligentsia_products.js not updated.", file=sys.stderr)
        sys.exit(1)

    print(f"\n── {len(products)} products ──")
    for p in products:
        sale = f"  (was {p['originalPrice']})" if p["originalPrice"] else ""
        notes = f"  [{', '.join(p['flavorNotes'][:3])}]" if p["flavorNotes"] else ""
        print(f"  [{p['coffeeType']:<20}] {p['name'][:45]:<45} {p['price']}{sale}{notes}")

    js_data = json.dumps(products, indent=2, ensure_ascii=False)
    OUTPUT_JS.write_text(JS_TEMPLATE.format(data=js_data), encoding="utf-8")
    print(f"\n✓ Written to {OUTPUT_JS}")


if __name__ == "__main__":
    asyncio.run(main())
