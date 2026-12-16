# Stage 6 test-only fixtures

Everything under `tests/fixtures/stage6/` is **TEST-ONLY** synthetic data.

- `test_only_catalogs/catalogs/` holds fabricated pricing/hardware/model catalog
  entries used exclusively by stage-6 cost-snapshot tests.
- These prices are not real quotes, are not sourced, and must never be copied
  into the production `catalogs/` directory or a production cost snapshot.
- Fixture items are marked by `source_url` URLs under
  `https://example.invalid/test-only/...`; production snapshots
  (`origin=production`) reject items carrying that marker.
- Formal `catalogs/pricing.yaml` and `catalogs/hardware.yaml` stay with
  `items: []` (unknown values stay unknown, never zero).

Load with:

```python
from app.services.catalog_loader import load_pricing_catalog, load_hardware_catalog

root = "tests/fixtures/stage6/test_only_catalogs"
pricing = load_pricing_catalog(root)
hardware = load_hardware_catalog(root)
```
