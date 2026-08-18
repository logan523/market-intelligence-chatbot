# Data Dictionary — Market Intelligence

**Index:** `market_research_index`
**Record Count:** ~28.6 million properties (28,610,844 as of April 6, 2026)
**Elasticsearch Version:** 8.x

---

## Document Fields

36 fields are whitelisted for chatbot queries (defined in `backend/services/elasticsearch.py`). The live ES index has 43 top-level fields + 5 nested subfields; some fields are not exposed to the chatbot.

### Property Identification

| Field | ES Type | Description | Source |
|-------|---------|-------------|--------|
| `propertyid` | long | Internal property identifier | Raw data |
| `apn` | keyword | Assessor's Parcel Number | County records |
| `mls_propertyid` | long | MLS property identifier | MLS feed |
| `address` | keyword | Property street address (mapped from `situsfullstreetaddress`) | Raw data |

### Location

| Field | ES Type | Description | Source |
|-------|---------|-------------|--------|
| `city` | keyword | City name — **ALL UPPERCASE** (e.g., `"AUSTIN"`, `"FLOWER MOUND"`) | Raw data |
| `county_name` | keyword | County name — **Title Case, NO "County" suffix** (e.g., `"Travis"`, `"Denton"`, `"Harris"`) | Raw data |
| `county_namelsad` | keyword | County name with legal/statistical area description (e.g., "Harris County") | Raw data |
| `state` | keyword | Two-letter state abbreviation — **UPPERCASE** (e.g., `"TX"`) | Raw data |
| `zip` | keyword | ZIP code (mapped from `situszip5`) | Raw data |
| `fips` | keyword | FIPS county code (5-digit) | Raw data |
| `location` | geo_point | Latitude/longitude coordinates | Raw data |

### Property Characteristics

| Field | ES Type | Description | Source | Notes |
|-------|---------|-------------|--------|-------|
| `lotsizeacres` | double | Lot size in acres (county records) | County records | Fallback if `mls_lotsizeacres` is null |
| `calc_acres` | double | Calculated acreage | Derived | Last fallback in acreage chain |
| `vacant` | boolean | Whether the parcel is vacant land | County records | |
| `land_locked` | boolean | Whether the parcel has no road access | Derived | |
| `road_frontage` | double | Road frontage measurement | Derived | Units unconfirmed |
| `fema_cover_percentage` | float | Percentage of parcel in FEMA flood zone (0-100) | Computed from FEMA overlay | |
| `wetlands_cover_percentage` | float | Percentage of parcel covered by wetlands (0-100) | Computed from wetlands overlay | |
| `out_of_state` | boolean | Whether the owner lives out of state | Derived from owner address vs parcel | |

### MLS Listing Data

| Field | ES Type | Description | Source |
|-------|---------|-------------|--------|
| `mls_price` | double | Current or last listed MLS price (USD) | MLS feed |
| `mls_priceperacre` | double | Price per acre (USD). **CONFIRMED:** `mls_price / mls_lotsizeacres` | Derived |
| `mls_lotsizeacres` | double | **PRIMARY acreage field.** Lot size in acres (from MLS). Fallback: `lotsizeacres` → `calc_acres` | MLS feed |
| `mls_lotsizesqft` | double | Lot size in square feet (from MLS listing) | MLS feed |
| `mls_sqft` | double | Building square footage | MLS feed |
| `mls_beds` | float | Number of bedrooms | MLS feed |
| `mls_baths` | float | Number of bathrooms (supports half-baths like 2.5) | MLS feed |
| `mls_dom` | integer | Days on market | MLS feed |
| `mls_hometype.keyword` | keyword | Property type — **TEXT LABELS** (see enum table below) | MLS feed |
| `mls_status` | keyword | Current MLS listing status — **case-sensitive** (see enum table below) | MLS feed |
| `mls_status_sub` | keyword | MLS sub-status — **8 exact values** (see enum table below) | MLS feed |
| `mls_photos` | keyword | MLS listing photo URL(s) | MLS feed |
| `mls_lastsolddate` | date (epoch_millis) | Date of most recent sale | MLS feed |
| `mls_statuschangingdate` | date (epoch_millis) | Date the MLS status last changed | MLS feed |

### Owner Information

| Field | ES Type | Description | Source |
|-------|---------|-------------|--------|
| `ownername1full` | keyword | Primary owner full name | County records |

### Internal

| Field | ES Type | Description | Source |
|-------|---------|-------------|--------|
| `import_version` | long | Data import batch version | Internal |

---

## Nested Fields — `mls_history`

The `mls_history` field is an Elasticsearch `nested` type containing an array of MLS event records per property. Each event represents a status change, price change, listing, or sale.

| Field | ES Type | Description |
|-------|---------|-------------|
| `mls_history.eventDate` | date | Date of the MLS event |
| `mls_history.eventDateString` | keyword | Date as a display string |
| `mls_history.eventDescription` | keyword | Description of the event (e.g., "Listed", "Sold", "Price Change") |
| `mls_history.mlsDescription` | keyword | MLS-provided description text |
| `mls_history.price` | long | Price associated with this event (USD, whole dollars) |

**Querying nested fields** requires `nested` queries with a `path` of `mls_history`:
```json
{
  "query": {
    "nested": {
      "path": "mls_history",
      "query": {
        "bool": {
          "must": [
            {"match": {"mls_history.eventDescription": "Sold"}}
          ]
        }
      }
    }
  }
}
```

---

## Enum Values — `mls_hometype.keyword`

**As of April 12, 2026:** Property types are stored as **text labels** in the `mls_hometype.keyword` field (replaces old `mls_propertytype`). Coverage is **94.5%** (~28.4M of ~30M records). Dev team reports 100% target reached — remaining ~1.6M may be non-MLS records.

### Canonical Labels (from ES aggregation, April 12 2026)

| Label | Record Count | Description |
|-------|-------------|-------------|
| House | ~20,939,057 | Single-family residential |
| **Land** | ~2,862,271 | Lots and vacant land (chatbot default) |
| Condo | ~1,821,610 | Condominium |
| Townhouse | ~1,317,664 | Townhouse / rowhouse |
| MultiFamily | ~588,633 | Multi-unit residential |
| Other | ~474,371 | Miscellaneous |
| Mobile | ~315,764 | Mobile / manufactured home |
| Co-op | ~60,431 | Cooperative housing |

> **Default behavior:** The chatbot defaults to **Land** for all queries unless the user explicitly asks about other property types.

> **Note:** Enum values are fetched dynamically at backend startup and injected into the system prompt. The normalizer maps common aliases (e.g., "lot" → "Land", "coop" → "Co-op") to canonical labels.

---

## Enum Values — `state`

51 state/territory abbreviations are present in the index (50 states + DC). Values are standard two-letter USPS abbreviations:

`AL`, `AK`, `AZ`, `AR`, `CA`, `CO`, `CT`, `DC`, `DE`, `FL`, `GA`, `HI`, `ID`, `IL`, `IN`, `IA`, `KS`, `KY`, `LA`, `ME`, `MD`, `MA`, `MI`, `MN`, `MS`, `MO`, `MT`, `NE`, `NV`, `NH`, `NJ`, `NM`, `NY`, `NC`, `ND`, `OH`, `OK`, `OR`, `PA`, `PR`, `RI`, `SC`, `SD`, `TN`, `TX`, `UT`, `VT`, `VA`, `WA`, `WV`, `WI`, `WY`

> **Note:** Puerto Rico (`PR`) is included in the index.

---

## Enum Values — `mls_status`

**⚠️ Case-sensitive keyword field.** The chatbot pipeline includes a normalizer (`normalize_status_values`) that auto-corrects common case mistakes before query execution.

| Value (exact) | Description | Notes |
|---------------|-------------|-------|
| `"active"` | Currently listed for sale | **lowercase** — `"Active"` returns 0 results |
| `"sold"` | Sale completed | lowercase variant |
| `"Sold"` | Sale completed | Title Case variant |
| `"Closed"` | Transaction closed | Title Case — distinct from "Sold" in some MLS systems |

For sold queries, always use a terms array: `["sold", "Sold", "Closed"]` to catch all variants.

---

## Enum Values — `mls_status_sub`

8 exact values exist in the data:

| Value (exact) | Category | Record Count |
|---------------|----------|--------------|
| `"Sold (MLS)"` | Sold | ~13,780,000 |
| `"Listed"` | Active | ~2,089,000 |
| `"Listing Removed"` | Removed | ~835,000 |
| `"Pending"` | Under contract | ~637,000 |
| `"Relisted"` | Active | ~285,000 |
| `"Delisted"` | Removed | ~112,000 |
| `"Contingent"` | Under contract | ~96,000 |
| `"Coming Soon"` | Active | ~15,700 |

> **Note:** No other values exist. Earlier documentation referenced "Price Changed" and "Rental Removed" but these are not present in the actual data.

---

## Date Field Notes

Both date fields (`mls_lastsolddate`, `mls_statuschangingdate`) are stored as `epoch_millis` in Elasticsearch.

**When querying with string dates**, you must include the `format` parameter:
```json
{
  "range": {
    "mls_statuschangingdate": {
      "gte": "2026-03-01",
      "lte": "2026-03-31",
      "format": "yyyy-MM-dd"
    }
  }
}
```

**For relative dates**, Elasticsearch date math works directly:
```json
{
  "range": {
    "mls_lastsolddate": {
      "gte": "now-30d"
    }
  }
}
```

---

## Derived Market Metrics (from team's data points doc)

These metrics are computed by the Market Intelligence platform and should be supported by the chatbot:

| Metric | Formula | Description |
|--------|---------|-------------|
| **STR** (Sell-Through Rate) | `sold / (sold + active) * 100` | Percentage of total inventory that has sold |
| **AR** (Absorption Rate) | `(sold * 30 / period_days) / active * 100` | How fast active inventory is being absorbed per month |
| **MoS** (Months of Supply) | `active / (sold * 30 / period_days)` | How many months of inventory remain at current sell rate |
| **DOM** (Days on Market) | `percentile(mls_dom, 50)` | Median days on market |
| **Median PPA** | `percentile(mls_priceperacre, 50)` | Median price per acre |
| **Median Price** | `percentile(mls_price, 50)` | Median listing/sale price |

### Parcel Breakdown Categories (used in Market Analysis)

| Category | Filter |
|----------|--------|
| Total | `count(propertyid)` |
| Vacant | `vacant = true` |
| Non-vacant | `vacant = false` |
| Out of State | `out_of_state = true` |
| Held < 5yr | `mls_lastsolddate >= now-5y` |
| Held < 10yr | `mls_lastsolddate >= now-10y` |
| Held < 20yr | `mls_lastsolddate >= now-20y` |
| Vacant % | `vacant / total * 100` |

### Data NOT in Elasticsearch (separate sources)

| Data | Source | Notes |
|------|--------|-------|
| Population | Census ACS 5-year | Not queryable via chatbot |
| Population Density | Census ACS 5-year | People per sq mile |
| Population Change | Census ACS 5-year | YoY or multi-year |
| Distance (miles) | Geo distance | Computed at query time via ES `geo_distance`, not a stored field |

---

## Query Normalization Pipeline

The LLM generates ES queries based on natural language, but keyword fields require exact-match values. The pipeline includes normalizers that auto-correct common mismatches before query execution.

**Location:** `backend/services/elasticsearch.py` — called from `backend/services/pipeline.py` in `_generate_with_correction()`

| Field | Problem | Normalizer | Example |
|-------|---------|------------|---------|
| `mls_status` | LLM generates `"Active"` instead of `"active"` | `normalize_status_values()` — maps known wrong-case values to correct case | `"Active"` → `"active"`, `"SOLD"` → `"sold"` |
| `city` | Data is ALL CAPS, LLM generates Title Case | `normalize_field_values()` — `.upper()` on all city values | `"Austin"` → `"AUSTIN"` |
| `county_name` | Data has no "County" suffix, LLM adds it | `normalize_field_values()` — strips `" County"` suffix | `"Travis County"` → `"Travis"` |
| `state` | LLM might generate lowercase | `normalize_field_values()` — `.upper()` on all state values | `"tx"` → `"TX"` |
| `mls_hometype.keyword` | LLM may use aliases like "lot", "residential" | `normalize_field_values()` — maps aliases to canonical labels ("Land", "House", etc.) | `"lot"` → `"Land"`, `"coop"` → `"Co-op"` |

> **For the stakeholder's dev team:** If the underlying data format changes (e.g., city values become Title Case, or property types get text labels), update both the system prompt (`backend/prompts/system.py`) and the normalizers (`backend/services/elasticsearch.py`). The normalizers are recursive and handle `term`, `terms`, `match`, `wildcard`, and `prefix` query types.

---

## Data Quality Notes

The following fields have unconfirmed definitions or derivation formulas:

| Field | Question |
|-------|----------|
| `calc_acres` | **ANSWERED:** Fallback field. Primary is `mls_lotsizeacres` → `lotsizeacres` → `calc_acres` |
| `fema_cover_percentage` | Computed from FEMA overlay? What spatial method? |
| `land_locked` | Computed algorithmically or manually tagged? |
| `mls_priceperacre` | **CONFIRMED:** Formula is `mls_price / mls_lotsizeacres` (derived) |
| `out_of_state` | Computed by comparing owner mailing address to parcel state? |
| `road_frontage` | Units: feet? meters? Source: county GIS or manual? |
| `vacant` | From county land use codes or manual classification? |
| `wetlands_cover_percentage` | Computed from NWI/wetlands overlay? What spatial method? |

These fields are functional in the chatbot but their exact semantics should be confirmed with the data engineering team.

---

## Index Statistics

| Metric | Value |
|--------|-------|
| Total documents | 28,610,844 (as of April 6, 2026) |
| Index name | `market_research_index` |
| Refresh interval | Default (1s) |
| Top-level fields in ES | 43 |
| Nested subfields | 5 (under `mls_history`) |
| Whitelisted for chatbot | 36 (+ 5 nested = 41 total queryable) |
| Fields in ES but not whitelisted | 7 (`coalesce`, `county_redfin_url`, `mls_hometype`, `maxx`, `maxy`, `minx`, `miny`) |
