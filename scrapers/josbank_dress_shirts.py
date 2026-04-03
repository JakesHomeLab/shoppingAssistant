#!/usr/bin/env python3
"""
josbank_dress_shirts.py
Scrapes Jos. A. Bank dress shirts filtered by:
  Fit: Slim Fit | Material: Cotton | Size: 15 1/2 X 34/35

Strategy:
  1. Firefox loads /f/fit/Slim+Fit/material/Cotton (path-based facets).
  2. A JS click on the hidden size checkbox adds the third filter via client-side routing.
  3. Basic product data (name, image, URL, price, availability) is extracted from the grid.
  4. Each product page is visited to capture the variant catEntryId for the target size
     (needed for the direct Add-to-Cart POST to AjaxRESTOrderItemAdd).

Usage:
  python scrapers/josbank_dress_shirts.py          # normal run
  python scrapers/josbank_dress_shirts.py --debug  # also save debug_screenshot.png + debug_page.html
"""

import asyncio
import json
import re
import sys
from pathlib import Path

from playwright.async_api import async_playwright

DEBUG = "--debug" in sys.argv

# Two-filter path URL (Fit + Material) — confirmed to work
BASE_FILTERED_URL = (
    "https://www.josbank.com/c/dress-shirts/all-shirts"
    "/f/fit/Slim+Fit/material/Cotton"
)

# Size filter checkbox on the listing page
SIZE_CHECKBOX_SELECTOR = "[data-text='15 1/2 X 34/35']"

# Target sizes tried in order on the product detail page
# Prefer exact "34" match (spec), fall back to "34/35" range
TARGET_SIZES = ["15 1/2 X 34", "15 1/2 X 34/35"]

# HCL Commerce constants
STORE_ID  = "13452"
CATALOG_ID = "14052"
CART_ENDPOINT = "https://www.josbank.com/AjaxRESTOrderItemAdd"

OUTPUT_JS = Path(__file__).parent.parent / "products.js"

# ── Helpers ──────────────────────────────────────────────────────────────────

def clean_price(text: str) -> str:
    m = re.search(r"\$[\d,]+(?:\.\d{2})?", text.replace("\xa0", "").replace("\n", ""))
    return m.group(0) if m else text.strip()


def normalise_availability(content: str) -> str:
    c = content.lower()
    if "outofstock" in c or "discontinued" in c:
        return "out"
    if "limitedavailability" in c:
        return "low"
    return "in"


# ── catEntryId fetcher ────────────────────────────────────────────────────────

async def fetch_cat_entry_id(page, product_url: str) -> tuple[str, str] | tuple[None, None]:
    """
    Visit a product page, click the best matching size button, then intercept
    the catEntryId sent to AjaxRESTOrderItemAdd when Add to Bag is clicked.
    Returns (size_label, cat_entry_id) or (None, None).
    """
    captured = {}

    async def on_request(req):
        if "AjaxRESTOrderItemAdd" in req.url and req.method == "POST":
            body = req.post_data or ""
            for part in body.split("&"):
                if part.startswith("catEntryId="):
                    captured["id"] = part.split("=", 1)[1]

    page.on("request", on_request)

    try:
        await page.goto(product_url, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_timeout(5000)
    except Exception:
        pass

    size_used = None
    for size in TARGET_SIZES:
        found = await page.evaluate(f"""
            () => {{
                const btn = document.querySelector('[data-value="{size}"]');
                if (btn) {{ btn.click(); return true; }}
                return false;
            }}
        """)
        if found:
            size_used = size
            break

    if not size_used:
        page.remove_listener("request", on_request)
        return None, None

    await page.wait_for_timeout(500)

    # Click Add to Bag to trigger the request we're intercepting
    await page.evaluate("""
        () => {
            const btn = document.querySelector('.js-add-to-cart, .add-to-bag');
            if (btn) btn.click();
        }
    """)
    await page.wait_for_timeout(3000)

    page.remove_listener("request", on_request)
    return size_used, captured.get("id")


# ── Scraper ──────────────────────────────────────────────────────────────────

async def scrape() -> list[dict]:
    async with async_playwright() as pw:
        # Firefox bypasses the HTTP/2 rejection that blocks Chromium on this site
        browser = await pw.firefox.launch(headless=True)
        context = await browser.new_context(
            viewport={"width": 1280, "height": 900},
            extra_http_headers={"Accept-Language": "en-US,en;q=0.9"},
        )
        await context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
        page = await context.new_page()

        print(f"Loading: {BASE_FILTERED_URL}")
        try:
            await page.goto(BASE_FILTERED_URL, wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            print(f"  goto warning: {e}", file=sys.stderr)

        # Wait for the product grid to render
        await page.wait_for_timeout(8000)

        # Accept cookie/consent banner if present
        for sel in (
            "button:has-text('Accept')",
            "button:has-text('Accept All')",
            "#onetrust-accept-btn-handler",
        ):
            try:
                btn = page.locator(sel).first
                if await btn.count() > 0:
                    await btn.click(timeout=3000)
                    await page.wait_for_timeout(500)
                    break
            except Exception:
                pass

        # Apply the size filter via JavaScript click on the hidden checkbox
        result = await page.evaluate(f"""
            () => {{
                const cb = document.querySelector("{SIZE_CHECKBOX_SELECTOR}");
                if (!cb) return 'not found';
                cb.click();
                return 'clicked: ' + cb.getAttribute('data-text');
            }}
        """)
        print(f"Size filter: {result}")

        if "not found" in result:
            print("  Warning: size checkbox not found, scraping without size filter",
                  file=sys.stderr)
        else:
            # Wait for client-side routing to re-render the product grid
            await page.wait_for_timeout(6000)

        if DEBUG:
            await page.screenshot(
                path=str(Path(__file__).parent.parent / "debug_screenshot.png"),
                full_page=False,
            )
            html = await page.content()
            (Path(__file__).parent.parent / "debug_page.html").write_text(html, encoding="utf-8")
            print(f"  Debug files saved ({len(html):,} chars)")

        # ── Extract products ──────────────────────────────────────────────
        items = await page.locator("div[data-productid]").all()
        print(f"Found {len(items)} product cards")

        products = []
        for item in items:
            try:
                prod_id = await item.get_attribute("data-productid") or ""

                # Product page URL
                link = item.locator(
                    f"a#CatalogEntryViewDetailsLink_{prod_id}, "
                    f"a.prod-image-pgp, a.js-prod-image-pgp"
                ).first
                product_url = await link.get_attribute("href") or ""
                if product_url and not product_url.startswith("http"):
                    product_url = "https://www.josbank.com" + product_url

                # Name
                name_el = item.locator(
                    "div.product_name h2 a, div[itemprop='name'] h2 a"
                ).first
                name = (
                    (await name_el.inner_text()).strip()
                    if await name_el.count() > 0
                    else ""
                )

                # Image — prefer the loaded src, then data-src
                img_el = item.locator(
                    f"img#productThumbNailImage_{prod_id}, picture img, img.image"
                ).first
                image = ""
                if await img_el.count() > 0:
                    image = (
                        await img_el.get_attribute("src") or
                        await img_el.get_attribute("data-src") or ""
                    )
                # Normalise image preset to a consistent size
                if image and "josbank.com" in image:
                    image = re.sub(r"\?\$[^$]*\$", "?$browse_thumbnail$", image)

                # Current price (machine-readable meta tag)
                price_meta = item.locator("meta[itemprop='price']").first
                price = ""
                if await price_meta.count() > 0:
                    val = await price_meta.get_attribute("content") or ""
                    if val:
                        try:
                            price = f"${float(val):.2f}"
                        except ValueError:
                            price = f"${val}"

                # Original / crossed-out price
                orig_price = None
                orig_el = item.locator("span.product-price-orig").first
                if await orig_el.count() > 0:
                    orig_text = (await orig_el.inner_text()).strip()
                    orig_clean = clean_price(orig_text)
                    if orig_clean and orig_clean != price:
                        orig_price = orig_clean

                # Availability
                avail_meta = item.locator("meta[itemprop='availability']").first
                availability = "in"
                if await avail_meta.count() > 0:
                    avail_content = await avail_meta.get_attribute("content") or ""
                    availability = normalise_availability(avail_content)

                if name or product_url:
                    products.append({
                        "id": prod_id,
                        "name": name,
                        "image": image,
                        "productUrl": product_url,
                        "price": price,
                        "originalPrice": orig_price,
                        "availability": availability,
                        "catEntryId": None,   # filled in below
                        "sizeLabel": None,
                    })

            except Exception as e:
                print(f"  Warning: could not parse item — {e}", file=sys.stderr)

        # ── Visit each PDP to get the variant catEntryId ──────────────────
        print(f"\nFetching catEntryId for each product ({len(products)} pages)...")
        for p in products:
            if not p["productUrl"]:
                continue
            size_label, cat_id = await fetch_cat_entry_id(page, p["productUrl"])
            p["catEntryId"] = cat_id
            p["sizeLabel"]  = size_label
            status = f"{size_label} → {cat_id}" if cat_id else "not found"
            print(f"  {p['name'][:45]:<45} {status}")

        await browser.close()
        return products


# ── products.js template ──────────────────────────────────────────────────────

JS_TEMPLATE = """\
/* AUTO-GENERATED by scrapers/josbank_dress_shirts.py — do not edit by hand */

const products = {data};

/* ── Filter ────────────────────────────────────────────── */
function filterProducts(query) {{
  const q = query.toLowerCase();
  const rows = document.querySelectorAll("#product-rows tr[data-name]");
  rows.forEach(row => {{
    row.style.display = row.dataset.name.includes(q) ? "" : "none";
  }});
}}

/* ── Availability helpers ──────────────────────────────── */
function availabilityBadge(status) {{
  const map = {{
    in:  {{ cls: "badge-in",  label: "In Stock" }},
    low: {{ cls: "badge-low", label: "Low Stock" }},
    out: {{ cls: "badge-out", label: "Out of Stock" }}
  }};
  const {{ cls, label }} = map[status] || map.out;
  return `<span class="badge ${{cls}}">${{label}}</span>`;
}}

/* ── Render ────────────────────────────────────────────── */
function renderProducts() {{
  const tbody = document.getElementById("product-rows");
  if (!tbody) return;

  if (!products.length) {{
    tbody.innerHTML = `
      <tr>
        <td colspan="5" style="text-align:center;padding:2rem;color:#888;">
          No products found.
        </td>
      </tr>`;
    return;
  }}

  tbody.innerHTML = products.map(p => {{
    const priceHTML = p.originalPrice
      ? `<span class="original">${{p.originalPrice}}</span><span class="sale">${{p.price}}</span>`
      : p.price;

    const imgTag = `<img
      src="${{p.image}}"
      alt="${{p.name}}"
      onerror="this.src='placeholder.svg'"
    />`;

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
          ${{p.id ? `<span class="sku">SKU: ${{p.id}}</span>` : ""}}
        </td>
        <td class="price-cell">${{priceHTML}}</td>
        <td>${{availabilityBadge(p.availability)}}</td>
        <td class="filters-cell">
          <span class="filter-chip">Cotton</span>
          <span class="filter-chip">Slim Fit</span>
          <span class="filter-chip">${{p.sizeLabel || "15½ × 34/35"}}</span>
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
        print("\nNo products scraped — products.js not updated.", file=sys.stderr)
        sys.exit(1)

    print(f"\n── {len(products)} products ──")
    for p in products:
        sale = f"  (was {p['originalPrice']})" if p["originalPrice"] else ""
        print(f"  [{p['availability']}] {p['name'][:55]:<55} {p['price']}{sale}")

    js_data = json.dumps(products, indent=2, ensure_ascii=False)
    OUTPUT_JS.write_text(JS_TEMPLATE.format(data=js_data), encoding="utf-8")
    print(f"\n✓ Written to {OUTPUT_JS}")


if __name__ == "__main__":
    asyncio.run(main())
