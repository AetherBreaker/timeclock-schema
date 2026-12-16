-- timeclock-schema 0034: SourceAFIS registration rules and targeted refine runs (design 2026-12-16). A registration's presses
-- are screened by SourceAFIS against each other (agreement) and against other people's confirmed scans (resemblance); these
-- settings steer that. The defaults are the old matcher's registration rules' counterparts, kept apart because SourceAFIS's
-- scores and detail-point counts run on other scales.
ALTER TABLE config.settings
  ADD COLUMN afis_centre_tolerance  integer NOT NULL DEFAULT 80 CHECK (afis_centre_tolerance >= 0),
  ADD COLUMN afis_min_detail_points integer NOT NULL DEFAULT 15 CHECK (afis_min_detail_points >= 0),
  ADD COLUMN afis_max_detail_points integer NOT NULL DEFAULT 80 CHECK (afis_max_detail_points >= 0),
  ADD COLUMN afis_agreement_bar     double precision NOT NULL DEFAULT 40 CHECK (afis_agreement_bar >= 0),
  ADD COLUMN afis_agreement_needed  integer NOT NULL DEFAULT 1 CHECK (afis_agreement_needed BETWEEN 0 AND 4),
  ADD COLUMN afis_resemblance_bar   double precision NOT NULL DEFAULT 35 CHECK (afis_resemblance_bar >= 0),
  ADD COLUMN afis_resemblance_days  integer NOT NULL DEFAULT 28 CHECK (afis_resemblance_days >= 0),
  ADD CONSTRAINT settings_afis_detail_points CHECK (afis_max_detail_points >= afis_min_detail_points),
  -- A press agrees with the others kept from its registration, so it can't need as many as a refine builds from.
  ADD CONSTRAINT settings_afis_agreement_needed CHECK (afis_agreement_needed < afis_refine_scans);

-- SourceAFIS templates of the confirmed punch scans, filled by the backend and mirrored by the clocks to screen a new
-- registration against other people's recent scans. `id` is the scan's, which is what notify_change reads. No FK on
-- fingerprint_id, as in fingerprint_scans: a re-registered finger's scans keep screening. NULL template: SourceAFIS
-- couldn't read the image, recorded so it is never retried. The backend writes it; editors get nothing.
CREATE TABLE afis_scan_templates (
  id             uuid PRIMARY KEY REFERENCES fingerprint_scans (id) ON DELETE CASCADE,
  fingerprint_id uuid NOT NULL,
  employee_id    bigint NOT NULL,
  at             timestamptz NOT NULL,
  template       bytea
);
CREATE INDEX afis_scan_templates_at ON afis_scan_templates (at);
CREATE TRIGGER afis_scan_templates_notify AFTER INSERT OR UPDATE OR DELETE ON afis_scan_templates
  FOR EACH ROW EXECUTE FUNCTION notify_change();
GRANT SELECT ON afis_scan_templates TO timeclock_clock_access;

-- 0012's prune, extended: the templates live as long as the scans' own biometrics (28 days), under the same try-lock.
CREATE OR REPLACE FUNCTION prune_scan_biometrics() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
  IF pg_try_advisory_xact_lock(7461726504) THEN
    UPDATE fingerprint_scans SET probe = NULL, image = NULL, image_width = NULL, image_height = NULL
    WHERE at < now() - interval '28 days' AND (probe IS NOT NULL OR image IS NOT NULL);
    DELETE FROM afis_scan_templates WHERE at < now() - interval '28 days';
  END IF;
  RETURN NULL;
END $$;

-- Refine runs name the fingers to rebuild, and only the owner requests one. A run waiting or running predates targeting and
-- has no fingers, so it is failed. The new checks are NOT VALID so the finished runs, which have none, stay; they bind every
-- new row.
UPDATE backend.afis_refine_runs
SET status = 'failed', error = 'superseded by targeted runs (migration 0034)', finished_at = now()
WHERE status IN ('pending', 'running');
ALTER TABLE backend.afis_refine_runs ADD COLUMN fingerprint_ids uuid[];
ALTER TABLE backend.afis_refine_runs
  ADD CONSTRAINT afis_refine_runs_fingers CHECK (fingerprint_ids IS NOT NULL AND cardinality(fingerprint_ids) >= 1) NOT VALID;
ALTER TABLE backend.afis_refine_runs DROP CONSTRAINT afis_refine_runs_requested_by_check;
ALTER TABLE backend.afis_refine_runs ADD CONSTRAINT afis_refine_runs_owner CHECK (requested_by = 'owner') NOT VALID;
