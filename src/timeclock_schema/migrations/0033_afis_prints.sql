-- timeclock-schema 0033: SourceAFIS prints (design 2026-12-07). Each fingerprint keeps one active SourceAFIS version (the
-- templates a scan is scored against) and one previous version for undo, plus the images each version was built from. A hold
-- stops the backend's refine job rebuilding a finger after the owner undoes it.

CREATE TYPE afis_print_source AS ENUM ('registration', 'scans');

CREATE TABLE afis_prints (
  id             uuid PRIMARY KEY,
  fingerprint_id uuid NOT NULL REFERENCES fingerprints (id) ON DELETE CASCADE,
  templates      bytea[] NOT NULL CHECK (cardinality(templates) >= 1),
  source         afis_print_source NOT NULL,
  active         boolean NOT NULL,
  built_at       timestamptz NOT NULL,
  instance_id    text NOT NULL,
  received_at    timestamptz NOT NULL DEFAULT now(),
  db_login       text NOT NULL DEFAULT session_user
);
CREATE UNIQUE INDEX afis_prints_one_active ON afis_prints (fingerprint_id) WHERE active;
CREATE INDEX afis_prints_fingerprint_id ON afis_prints (fingerprint_id);
-- No uniqueness on inactive versions: a swap passes through two inactive rows, and a non-deferrable unique index is checked
-- row by row. The refine job keeps one previous version.
CREATE TRIGGER afis_prints_notify AFTER INSERT OR UPDATE OR DELETE ON afis_prints FOR EACH ROW EXECUTE FUNCTION notify_change();

-- No notify: the clocks never read images.
CREATE TABLE afis_print_images (
  afis_print_id uuid NOT NULL REFERENCES afis_prints (id) ON DELETE CASCADE,
  position      smallint NOT NULL CHECK (position >= 0),
  image         bytea NOT NULL,
  width         integer NOT NULL CHECK (width > 0),
  height        integer NOT NULL CHECK (height > 0),
  scan_id       uuid,
  received_at   timestamptz NOT NULL DEFAULT now(),
  db_login      text NOT NULL DEFAULT session_user,
  PRIMARY KEY (afis_print_id, position)
);

CREATE TABLE afis_holds (
  fingerprint_id uuid PRIMARY KEY REFERENCES fingerprints (id) ON DELETE CASCADE,
  held_at        timestamptz NOT NULL DEFAULT now()
);

-- Nothing to editors. A clock's DELETE FROM fingerprints cascades as the table owner, so it needs no grant here.
GRANT SELECT, INSERT (id, fingerprint_id, templates, source, active, built_at, instance_id) ON afis_prints TO timeclock_clock_access;
GRANT SELECT (afis_print_id, position), INSERT (afis_print_id, position, image, width, height, scan_id) ON afis_print_images
  TO timeclock_clock_access;

-- Rebuilds and undos are the system's own changes, so like a first registration they need no approver.
ALTER TABLE fingerprint_changes DROP CONSTRAINT fingerprint_changes_check1;
ALTER TABLE fingerprint_changes
  ADD CONSTRAINT fingerprint_changes_approval CHECK (action IN ('add', 'rebuild', 'undo') OR approved_by IS NOT NULL);

CREATE TABLE backend.afis_refine_runs (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  requested_at timestamptz NOT NULL DEFAULT now(),
  requested_by text NOT NULL DEFAULT 'owner' CHECK (requested_by IN ('owner', 'weekly')),
  status       text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'running', 'done', 'failed')),
  started_at   timestamptz,
  finished_at  timestamptz,
  results      jsonb,
  error        text
);

-- A channel of its own, as report_sends' (0027): the clocks never hear it, and a ping only means "look".
CREATE FUNCTION backend.ping_afis_refine_runs() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  PERFORM pg_notify('afis_refine_runs', NEW.id::text);
  RETURN NULL;
END $$;
CREATE TRIGGER afis_refine_runs_ping AFTER INSERT ON backend.afis_refine_runs
  FOR EACH ROW EXECUTE FUNCTION backend.ping_afis_refine_runs();

-- Run by the owner in psql. One undo reverts a finger's SourceAFIS print one step: with an active and a previous version they
-- swap; with only an active one it is deactivated (the finger then has no SourceAFIS print); with only a previous one it is
-- reactivated. Every undo holds the finger so the refine job leaves it alone. Locks the versions first, so a concurrent
-- refine write waits and then sees the undone state.
CREATE FUNCTION backend.afis_undo(fingerprint uuid) RETURNS text LANGUAGE plpgsql
SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  current_id  uuid;
  previous_id uuid;
  outcome     text;
BEGIN
  PERFORM 1 FROM public.afis_prints p WHERE p.fingerprint_id = fingerprint FOR UPDATE;
  SELECT p.id INTO current_id FROM public.afis_prints p WHERE p.fingerprint_id = fingerprint AND p.active;
  SELECT p.id INTO previous_id FROM public.afis_prints p WHERE p.fingerprint_id = fingerprint AND NOT p.active
  ORDER BY p.built_at DESC LIMIT 1;

  IF current_id IS NOT NULL AND previous_id IS NOT NULL THEN
    -- Deactivate first: the one-active unique index is checked row by row.
    UPDATE public.afis_prints SET active = false WHERE id = current_id;
    UPDATE public.afis_prints SET active = true WHERE id = previous_id;
    outcome := 'swapped';
  ELSIF current_id IS NOT NULL THEN
    UPDATE public.afis_prints SET active = false WHERE id = current_id;
    outcome := 'uncovered';
  ELSIF previous_id IS NOT NULL THEN
    UPDATE public.afis_prints SET active = true WHERE id = previous_id;
    outcome := 'restored';
  ELSE
    RAISE EXCEPTION 'fingerprint % has no SourceAFIS print to undo', fingerprint;
  END IF;

  INSERT INTO public.afis_holds (fingerprint_id) VALUES (fingerprint) ON CONFLICT DO NOTHING;
  INSERT INTO public.fingerprint_changes (id, employee_id, finger, action, at, instance_id)
  SELECT gen_random_uuid(), f.employee_id, f.finger, 'undo', now(), 'database' FROM public.fingerprints f WHERE f.id = fingerprint;
  RETURN outcome;
END $$;
REVOKE EXECUTE ON FUNCTION backend.afis_undo(uuid) FROM PUBLIC;
