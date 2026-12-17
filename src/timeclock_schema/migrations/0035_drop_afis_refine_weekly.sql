-- timeclock-schema 0035: refinement runs only for the fingers a request names (owner, 2026-12-15), so the weekly run
-- over everyone is gone. Every clock reads settings by named columns and stopped reading this one in timeclock-system
-- 0.16.0, before this ran; the backend stopped scheduling it in 0.31.0.

ALTER TABLE config.settings DROP COLUMN afis_refine_weekly;
