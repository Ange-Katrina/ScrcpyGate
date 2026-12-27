-- Keep the active proof-of-work challenges and the original audit chain.
DROP TABLE IF EXISTS login_challenges;
DROP TABLE IF EXISTS viewer_watch_sessions;
DROP TABLE IF EXISTS access_ip_summary;
DROP TABLE IF EXISTS audit_alerts;
DROP INDEX IF EXISTS idx_access_records_country;
ALTER TABLE access_records DROP COLUMN country;
ALTER TABLE access_records DROP COLUMN geo_db_epoch;

DELETE FROM settings
WHERE key GLOB 'geo_*' OR key GLOB '_geo_*' OR key IN (
    '_access_log_dropped_total', '_access_log_last_drop_ts',
    'ui_system_name', 'ui_language', 'ui_theme_mode',
    'session_token_hash_v1', 'video_adaptive', 'video_quality_migration_version',
    'auto_stop_time', 'auto_stop_minutes', 'disconnect_seconds', 'unwatched_seconds'
);

UPDATE settings SET value = json_remove(value,
    '$.VIEWER_WATCH_RETENTION_DAYS', '$.ADB_ROTATION_RESTART_FALLBACK', '$.ADB_ROTATION_POLL_INTERVAL')
WHERE key = 'runtime_options_v1' AND json_valid(value);
