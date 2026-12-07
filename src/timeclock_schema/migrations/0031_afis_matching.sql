-- timeclock-schema 0031: the SourceAFIS switchover (design 2026-12-07): which matcher decides a scan, SourceAFIS's own
-- settings, both matchers' answers on every scan row, and a `scan_log` that follows whichever matcher decided. A clock's
-- settings SELECT names its own columns, so it never sees the new ones until its app ships the matching side.

-- `old` is libfprint's bozorth3. `sourceafis` decides by SourceAFIS, falling back to the old matcher's match only for a
-- print without an active SourceAFIS version; `sourceafis_any` falls back to it for any print.
CREATE TYPE fingerprint_matcher AS ENUM ('old', 'sourceafis', 'sourceafis_any');
-- Which matcher's answer a scan took.
CREATE TYPE matcher_name AS ENUM ('sourceafis', 'old');

-- afis_match_min_score and afis_match_margin are SourceAFIS's counterparts of fingerprint_match_min_score and
-- fingerprint_match_margin (0024, 0011), which keep steering the old matcher. The refine settings steer the backend's job
-- that rebuilds a print's SourceAFIS version from its own confirmed scans: how old a scan must be to qualify, scans used,
-- the score at which another employee's scan rejects a candidate version, and whether a run is requested weekly.
ALTER TABLE config.settings
  ADD COLUMN fingerprint_matcher    fingerprint_matcher NOT NULL DEFAULT 'old',
  ADD COLUMN afis_match_min_score   double precision NOT NULL DEFAULT 40 CHECK (afis_match_min_score >= 0),
  ADD COLUMN afis_match_margin      double precision NOT NULL DEFAULT 0 CHECK (afis_match_margin >= 0),
  ADD COLUMN afis_refine_wait_days  integer NOT NULL DEFAULT 7 CHECK (afis_refine_wait_days >= 0),
  ADD COLUMN afis_refine_scans      integer NOT NULL DEFAULT 5 CHECK (afis_refine_scans >= 1),
  ADD COLUMN afis_refine_screen_bar double precision NOT NULL DEFAULT 40 CHECK (afis_refine_screen_bar > 0),
  ADD COLUMN afis_refine_weekly     boolean NOT NULL DEFAULT false;

-- `result` is now the decision; best_*, other_*, scores and margin stay the old matcher's, and old_result is what it alone
-- concluded. afis_* are SourceAFIS's, as best_*/other_*/scores. All stay NULL (afis_scores '{}') on a scan from before the
-- switch, or without an image. matcher_setting is the setting the scan ran under; decided_by is NULL where no matcher's
-- answer was taken (a pre-switch row, or SourceAFIS rejected it).
ALTER TABLE fingerprint_scans
  ADD COLUMN old_result               scan_result,
  ADD COLUMN afis_best_fingerprint_id uuid,
  ADD COLUMN afis_best_employee_id    bigint,
  ADD COLUMN afis_best_finger         finger,
  ADD COLUMN afis_best_score          double precision,
  ADD COLUMN afis_other_fingerprint_id uuid,
  ADD COLUMN afis_other_employee_id   bigint,
  ADD COLUMN afis_other_finger        finger,
  ADD COLUMN afis_other_score         double precision,
  ADD COLUMN afis_scores              jsonb NOT NULL DEFAULT '{}',
  ADD COLUMN afis_result              scan_result,
  ADD COLUMN afis_ms                  integer CHECK (afis_ms >= 0),
  ADD COLUMN matcher_setting          fingerprint_matcher,
  ADD COLUMN decided_by               matcher_name;

GRANT INSERT (old_result, afis_best_fingerprint_id, afis_best_employee_id, afis_best_finger, afis_best_score,
              afis_other_fingerprint_id, afis_other_employee_id, afis_other_finger, afis_other_score, afis_scores,
              afis_result, afis_ms, matcher_setting, decided_by) ON fingerprint_scans TO timeclock_clock_access;

-- The shown matcher is decided_by, else the one the setting names (a SourceAFIS scan it rejected has no decider, but its
-- AFIS answer is what to show). The first columns keep their names and order; their score types widen to double
-- precision, which CREATE OR REPLACE can't do. Names are NULL, not '', where there is no employee. No grants, as 0011.
DROP VIEW scan_log;
CREATE VIEW scan_log AS
SELECT s.at, s.instance_id, s.result,
       nullif(concat_ws(' ', CASE WHEN shown.afis THEN ae.first_name ELSE e.first_name END,
                             CASE WHEN shown.afis THEN ae.middle_name ELSE e.middle_name END,
                             CASE WHEN shown.afis THEN ae.last_name ELSE e.last_name END), '') AS employee_name,
       CASE WHEN shown.afis THEN s.afis_best_finger ELSE s.best_finger END AS finger,
       CASE WHEN shown.afis THEN s.afis_best_score ELSE s.best_score::double precision END AS score,
       nullif(concat_ws(' ', CASE WHEN shown.afis THEN ao.first_name ELSE o.first_name END,
                             CASE WHEN shown.afis THEN ao.middle_name ELSE o.middle_name END,
                             CASE WHEN shown.afis THEN ao.last_name ELSE o.last_name END), '') AS other_name,
       CASE WHEN shown.afis THEN s.afis_other_finger ELSE s.other_finger END AS other_finger,
       CASE WHEN shown.afis THEN s.afis_other_score ELSE s.other_score::double precision END AS other_score,
       CASE WHEN shown.afis THEN s.afis_best_score - s.afis_other_score ELSE s.margin::double precision END AS margin,
       s.outcome, p.kind AS punch_kind, s.retry_message, s.image IS NOT NULL AS has_image, s.scores, s.id,
       s.decided_by, s.matcher_setting, s.old_result,
       nullif(concat_ws(' ', e.first_name, e.middle_name, e.last_name), '') AS old_employee_name,
       s.best_finger AS old_finger, s.best_score::double precision AS old_score,
       s.afis_result,
       nullif(concat_ws(' ', ae.first_name, ae.middle_name, ae.last_name), '') AS afis_employee_name,
       s.afis_best_finger AS afis_finger, s.afis_best_score AS afis_score, s.afis_ms, s.afis_scores
FROM fingerprint_scans s
CROSS JOIN LATERAL (
  SELECT coalesce(s.decided_by::text, CASE WHEN s.matcher_setting IN ('sourceafis', 'sourceafis_any') THEN 'sourceafis' ELSE 'old' END)
         = 'sourceafis' AS afis
) shown
LEFT JOIN employees e ON e.id = s.best_employee_id
LEFT JOIN employees o ON o.id = s.other_employee_id
LEFT JOIN employees ae ON ae.id = s.afis_best_employee_id
LEFT JOIN employees ao ON ao.id = s.afis_other_employee_id
LEFT JOIN punches p ON p.id = s.punch_id
ORDER BY s.at DESC;
