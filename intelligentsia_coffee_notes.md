# intelligentsia_coffee.py — Fix Notes

## Problem
Flavor notes in `intelligentsia_products.js` were incorrect. For example, Seasonal Select showed `"Caramel + Stone Fruit"` when the product page lists `"Maraschino Cherry"`, `"Pomegranate"`, and `"Tamarind"`.

## Root Causes

### 1. Wrong priority: DOM collection-card notes
The collection page cards display abbreviated marketing notes (e.g. `"Caramel + Stone Fruit"`). These were being used as the primary flavor source, overriding more accurate data.

**Fix:** Removed DOM card notes (`dom_notes`) from the flavor priority chain entirely. They are still scraped for product type classification tags but no longer used as a flavor source.

### 2. Wrong fallback: `body_html` from the JSON API
`fetch_all_tags()` fell back to parsing the `body_html` field from `/collections/coffee/products.json` when no Shopify `flavor profile:` tag existed. The `body_html` contains the same abbreviated marketing descriptions as the collection cards.

**Fix:** Removed the `extract_flavor_from_html()` fallback from `fetch_all_tags()`. Only Shopify tags with a `flavor profile:` prefix are now used from the API.

### 3. Wrong selector: tag name vs. class name
`fetch_flavor_from_product_page()` was querying `"pv-description__flavor-text"` as a tag name (no dot). The actual HTML uses `<p class="pv-description__flavor-text">` — a `<p>` element with a CSS class.

**Fix:** Changed the selector to `".pv-description__flavor-text"` (with the leading dot).

### 4. Incomplete coverage: only missing products visited the product page
The scraper only visited individual product pages for products that had *no* flavor notes from the API. Products like Seasonal Select had a stale `flavor profile: Caramel + Stone Fruit` Shopify tag, so they were never checked against their actual product page.

**Fix:** The scraper now visits every product page unconditionally. Product page notes are the definitive source. API tag notes are only kept as a fallback if the product page returns nothing (e.g. bundle pages that use a different layout).

## Correct Flavor Note Source
Flavor notes are read from `<p class="pv-description__flavor-text">` elements on each individual product page. Bundle pages do not use this layout and fall back to whatever the API provides.
