-- Member 3 experiment only. Both targets are session-local benchmark tables.

CREATE INDEX ix_requests_agency_created_candidate
ON pg_temp.service_requests (agency_code, created_at DESC, request_id DESC);
