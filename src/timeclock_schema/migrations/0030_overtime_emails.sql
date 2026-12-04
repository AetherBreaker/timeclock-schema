-- timeclock-schema 0030: what the backend's overtime hours emails need (design 2026-12-04 §6): the warning's lead time, a
-- pair of per-employee switches, each group's manager addresses, and a record of every email sent. Nothing reads them
-- until the backend ships its side. A clock's settings and employees SELECTs name their own columns, so they never see
-- the new ones.

-- How long before weekly_hours_alert's limit the warning email goes out; it stays under the limit, or it would never
-- precede it.
ALTER TABLE config.settings
  ADD COLUMN overtime_warning_minutes integer NOT NULL DEFAULT 30 CHECK (overtime_warning_minutes > 0),
  ADD CONSTRAINT settings_overtime_warning_before_limit CHECK (overtime_warning_minutes < weekly_hours_alert * 60);

-- Who an employee's overtime emails go to. The page edits them, but not an editor's own (as role and group, 0016).
ALTER TABLE employees
  ADD COLUMN overtime_emails_to_employee boolean NOT NULL DEFAULT true,
  ADD COLUMN overtime_emails_to_managers boolean NOT NULL DEFAULT true;

CREATE OR REPLACE FUNCTION refuse_own_settings() RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
  own bigint := backend.editor_employee_id(current_user);
BEGIN
  IF OLD.id = own AND (NEW.role, NEW.group_id, NEW.fingerprint_exempt, NEW.active, NEW.overtime_emails_to_employee,
                       NEW.overtime_emails_to_managers)
                      IS DISTINCT FROM (OLD.role, OLD.group_id, OLD.fingerprint_exempt, OLD.active,
                                        OLD.overtime_emails_to_employee, OLD.overtime_emails_to_managers) THEN
    RAISE insufficient_privilege
      USING MESSAGE = 'you can''t change your own role, group, fingerprint exemption, active status or overtime emails';
  END IF;
  RETURN NEW;
END $$;

GRANT SELECT (overtime_emails_to_employee, overtime_emails_to_managers),
      UPDATE (overtime_emails_to_employee, overtime_emails_to_managers) ON employees TO timeclock_editor_access;

-- The addresses a group's overtime emails copy its managers on. Edited by hand, and only production's rows are read, as
-- backend.editors (0014); the backend's own login is the only user, so there are no grants (as 0021). group_name
-- follows a group's rename (0026's email check).
CREATE TABLE backend.group_manager_emails (
  group_name text NOT NULL REFERENCES groups (name) ON UPDATE CASCADE ON DELETE CASCADE,
  email      text NOT NULL CHECK (email = lower(email) AND email ~ E'^[^@\\s]+@[^@\\s]+[.][^@\\s]+$'),
  PRIMARY KEY (group_name, email)
);

-- One row per overtime email: `week_of` is the week's local Monday; a warning holds the warning line, a reached email
-- both lines, and a reset neither but the kinds it withdraws. No grants, as above.
CREATE TABLE backend.overtime_emails (
  id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  employee_id  bigint NOT NULL REFERENCES employees (id) ON DELETE CASCADE ON UPDATE CASCADE,
  week_of      date NOT NULL,
  kind         text NOT NULL CHECK (kind IN ('warning', 'reached', 'reset')),
  warning_line interval,
  reached_line interval,
  resets       text[] CHECK (resets <@ ARRAY['warning', 'reached']),
  total        interval NOT NULL,
  subject      text NOT NULL,
  body         text NOT NULL,
  created_at   timestamptz NOT NULL DEFAULT now(),
  CHECK (CASE kind
    WHEN 'warning' THEN warning_line IS NOT NULL AND reached_line IS NULL AND resets IS NULL
    WHEN 'reached' THEN warning_line IS NOT NULL AND reached_line IS NOT NULL AND resets IS NULL
    ELSE warning_line IS NULL AND reached_line IS NULL AND coalesce(cardinality(resets), 0) > 0
  END)
);
CREATE INDEX overtime_emails_week ON backend.overtime_emails (week_of, employee_id);

-- Each address an email went to, and whether it got there: `sent_at` or `error`, neither while unsent.
CREATE TABLE backend.overtime_email_copies (
  email_id bigint NOT NULL REFERENCES backend.overtime_emails (id) ON DELETE CASCADE,
  address  text NOT NULL,
  sent_at  timestamptz,
  error    text,
  PRIMARY KEY (email_id, address),
  CHECK (sent_at IS NULL OR error IS NULL)
);
