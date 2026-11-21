# NYC 311 ERD — `0001_nyc311_snapshot`

Each row of `service_requests` is one **published request**, not one caller, incident address or status transition. The solid line contributes to the agency PK; dashed lines are non-identifying FKs. The qualifier `nullable` refers to stored attributes, **not** an estimated source null rate.

```mermaid
erDiagram
    data_sources ||..o{ service_requests : identifies_feed
    data_sources ||--o{ agencies : scopes_code
    agencies |o..o{ service_requests : reported_responder
    categories |o..o{ service_requests : reported_problem

    data_sources {
        integer source_id PK
        text source_key UK
        text dataset_url
    }
    agencies {
        integer source_id PK,FK
        text agency_code PK
        text display_name "nullable, reviewed label"
    }
    categories {
        integer category_id PK
        text category_label UK
    }
    service_requests {
        bigint request_id PK
        integer source_id FK
        text external_request_id "unique with source_id"
        text agency_code FK "nullable, with source_id"
        text reported_agency_name "nullable, as published"
        integer category_id FK "nullable"
        text category_detail "nullable"
        text status "nullable, current only"
        timestamp created_at "nullable, wall time"
        timestamp closed_at "nullable, wall time"
        timestamp resolution_action_updated_at "nullable, wall time"
        text administrative_area "nullable, NYC borough"
        text community_board "nullable, NYC-specific"
        text postal_code "nullable"
        text submission_channel "nullable"
        geography position "nullable, Point SRID 4326"
        timestamptz source_row_updated_at "nullable, portal system field"
        timestamptz source_observed_at
        timestamptz ingested_at
        text mapping_version
    }
```

| Parent → child | Cardinality / why |
|---|---|
| `data_sources` → `service_requests` | One feed per request; a registered source can have 0..N requests. One NYC feed seeded. `UNIQUE(source_id, external_request_id)` identifies the published case, not a new case per extraction. |
| `data_sources` → `agencies` | Each agency code belongs to exactly one feed; its primary key is `(source_id, agency_code)`. A feed can have 0..N codes. |
| `agencies` → `service_requests` | 0..1 scoped code per request; 0..N requests per code. The FK uses both `source_id` and `agency_code`; null code means no reference. A name without a code is preserved on the request, not guessed from a dictionary. |
| `categories` → `service_requests` | 0..1 **exact first-level problem label** per request; 0..N requests per label. Not a hierarchy of agencies. The same label can occur with different agencies. Optional detail is an attribute of the request in category context. |

Many agencies and many categories can co-occur **across requests**: each fact records the particular combination. No independent agency–category permission list, descriptor catalogue, location entity or source-to-city relationship. See [physical types, constraints and alternatives](schema-design.md).
