-- Member 3 experiment only. This is deliberately not a migration.
-- Apply one candidate, benchmark it, collect storage, then remove it.

CREATE INDEX ix_requests_agency_created_candidate
ON service_requests (agency_code, created_at DESC, request_id DESC);

-- After the experiment:
-- DROP INDEX IF EXISTS ix_requests_agency_created_candidate;
