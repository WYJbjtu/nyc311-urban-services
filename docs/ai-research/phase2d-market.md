# Commercial rental inputs

**StreetEasy and Zillow Research · Data Provided by Zillow Group.** See the [source register and use conditions](../research/data.md) before using [the local importer](../../scripts/rental_market.py). Check the current [StreetEasy dashboard](https://streeteasy.com/blog/data-dashboard/) and [Zillow Research](https://www.zillow.com/research/data/) terms and obtain permission for the proposed access method, purpose and retention. Leave downloads disabled if authorization is uncertain. A fixed file URL or an existing local copy does not establish rights.

The importer separates acquisition from validation and activation. It checks the expected file set, periods, geography identifiers, release alignment and duplicate rows. Keep raw files, headers, manifests, projected observations, computed comparisons and all screenshots of those results in private local storage. Never send them to the model or include them in issue reports. Use invented values for examples and tests.

StreetEasy asking rent is a listing statistic. Inventory counts listings available during the month. Zillow's Observed Rent Index is a separate smoothed series. Keep their geographic units and month labels distinct. Leave missing observations unknown. See [refresh safeguards](phase2e-market.md).
