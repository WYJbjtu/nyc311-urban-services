# Reviewing a rental refresh

Read the [commercial input restrictions](phase2d-market.md) before any network check. Reconfirm permitted use and access on the day of acquisition. A successful metadata check provides no authorization to fetch the payload. Review provider revisions, file identity, dates, storage and the intended use separately. Keep refresh logs private, including differences between editions.

On an authorized installation, use the [research maintenance entry point](../../scripts/research.sh) for a single source. The offline check is `bash scripts/research.sh verify-data market`. It reads the selected edition and checks its source files. Keep the previous approved version until validation completes. Recheck the selected edition in Data Status after restarting.

HUD Small Area Fair Market Rents use ZIP-level fiscal-year schedules. Metropolitan Fair Market Rents cover a larger HUD area. Preserve their effective dates and revision status. Neither is a replacement for an unavailable commercial observation. See [data coverage](../research/data.md).
