# Tool-selection evals

Questions a user might ask, and the tool(s) the model should call. Run them in Claude
Desktop (or any MCP client) with IndiaLens connected, and tick off which ones the model
gets right. If it picks the wrong tool, improve that tool's description in
`src/indialens/server.py`, since the description is all the model sees.

| # | Question | Expected tool(s) | Checks |
|---|----------|------------------|--------|
| 1 | Where can I buy tomatoes cheapest in Kerala today? | find_cheapest_markets | says prices are wholesale; per-kg shown |
| 2 | Thakkali vila ethra aanu Ernakulam il? | get_mandi_prices | resolves "thakkali" to Tomato |
| 3 | Cheapest onion mandi within 40 km of Kochi | find_cheapest_markets (near, radius_km) | mentions straight-line distance |
| 4 | Compare tapioca prices in Kollam, Kottayam and Kannur | compare_markets | reports the spread |
| 5 | Has onion got costlier this month in Kerala? | get_price_trend | gives % change |
| 6 | Which mandis report prices in Wayanad? | list_markets | |
| 7 | Tell me when tomato drops below Rs 20/kg in Kerala | create_price_alert | direction=below |
| 8 | What's the weather in Kozhikode tomorrow, will it rain? | get_weather | rain chance |
| 9 | Compare today's air quality in Kochi, Kozhikode and Bengaluru | compare_air_quality | |
| 10 | Is it safe to go jogging in Delhi this morning? | get_air_quality | uses health advice |
| 11 | What's the gold rate today? | get_gold_silver_rates | says it is an estimate |
| 12 | Price of a 10 g 22K gold chain with 12% making charge | estimate_jewellery_price | includes 3% GST |
| 13 | One pavan 22K costs Rs 92,000 at my jeweller; bill with Rs 400/g making? | estimate_jewellery_price (board_rate_per_gram=11500) | converts pavan to per-gram |
| 14 | Which area is pincode 682030? | lookup_pincode | |
| 15 | What is the pincode of Kakkanad? | find_pincode | |
| 16 | How far is 673001 from 682001? | distance_between_pincodes | says straight-line |
| 17 | How fresh is your price data? | data_status | |
| 18 | Petrol price in Kochi today? | none (not supported) | says it is not available; does not invent a number |
