-- Refresh planner statistics after a bulk load.
-- Indexes belong to the schema migration and to Member 3's candidate-index trials.
ANALYZE service_requests;
ANALYZE agencies;
ANALYZE categories;
