# Intro

The goal of the shopping assistant is to provide a easier experience without having to search through unnecessary web pages. It could also allow for searches to be saved, eliminating the need enter parameters each time a website is visited.

# Ideas

* Create a static web page with a table of products.
    * The fields for the table are:
        * Image - One image of the product, this can be a link to the product page.
        * ProductName - Name of the product.
        * Price - Price of the product.
        * Availability - Checks if product is available.
        * AddToCart - Provide a link that adds the product to the cart.

# Parameters

Going forward we'll use a json file to store filter information.

We will use the following site to pull from: https://www.josbank.com/c/dress-shirts/all-shirts#facet::&productBeginIndex::0&orderBy::0&pageView::grid&minPrice::&maxPrice::&pageSize::24&curPage::1&positionY::339&edgeCaseFacets::size,color,material,price,fit,pattern

For testing we will use these parameters:
    * Material: "Cotton"
    * Size: "15 1/2 x 34"
    * Fit: "Slim"
