# Standard library imports
import base64
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

# Third party imports
import pytest
from pydantic import ValidationError

# First party imports
from timeclock_schema.base import REVEAL
from timeclock_schema.enums import (
  AfisPrintSource,
  AutoClockOutFrequency,
  BypassReason,
  CorrectionAction,
  EmployeeRole,
  Finger,
  FingerprintMatcher,
  MatcherName,
  PunchKind,
  RuleAction,
  ScanOutcome,
  ScanResult,
)
from timeclock_schema.models import (
  AfisPrint,
  AfisPrintImage,
  AfisScanTemplate,
  AutoClockOutRun,
  BusinessHours,
  Employee,
  Fingerprint,
  FingerprintBypass,
  FingerprintScan,
  Group,
  Punch,
  PunchCorrection,
  RuleRow,
  Settings,
)

T = datetime(2026, 10, 27, 12, 0, tzinfo=UTC)


def test_punch_normalizes_to_utc():
  p = Punch(
    id=uuid4(),
    employee_id=1,
    kind=PunchKind.CLOCK_IN,
    at=datetime(2026, 10, 27, 8, 0, tzinfo=ZoneInfo("America/New_York")),
    instance_id="1",
  )
  assert p.at == T and p.at.utcoffset() == timedelta(0)


def test_naive_datetime_rejected():
  with pytest.raises(ValidationError):
    Punch(id=uuid4(), employee_id=1, kind=PunchKind.CLOCK_IN, at=datetime(2026, 10, 27, 12, 0), instance_id="1")  # noqa: DTZ001


def test_local_time_rejects_tzinfo():
  with pytest.raises(ValidationError):
    BusinessHours(id=1, weekday=1, opens=time(8, tzinfo=UTC), closes=time(17))


def test_business_hours_bounds():
  BusinessHours(id=1, weekday=7, opens=time(8), closes=time(17))
  for bad in ({"weekday": 0}, {"weekday": 8}, {"opens": time(17), "closes": time(8)}):
    with pytest.raises(ValidationError):
      BusinessHours.model_validate({"id": 1, "weekday": 1, "opens": time(8), "closes": time(17)} | bad)


def test_correction_amend_needs_a_new_value_and_void_takes_none():
  base = {"id": uuid4(), "punch_id": uuid4(), "recorded_at": T}
  PunchCorrection.model_validate(base | {"action": CorrectionAction.AMEND, "new_at": T})
  PunchCorrection.model_validate(base | {"action": CorrectionAction.VOID})
  with pytest.raises(ValidationError):
    PunchCorrection.model_validate(base | {"action": CorrectionAction.AMEND})
  with pytest.raises(ValidationError):
    PunchCorrection.model_validate(base | {"action": CorrectionAction.VOID, "new_kind": PunchKind.CLOCK_OUT})


def test_rule_row_needs_exactly_one_target():
  base = {"id": 1, "kind": "k", "on_violation": RuleAction.WARN, "updated_at": T}
  RuleRow.model_validate(base | {"group_id": 1})
  with pytest.raises(ValidationError):
    RuleRow.model_validate(base)
  with pytest.raises(ValidationError):
    RuleRow.model_validate(base | {"group_id": 1, "employee_id": 2})


def test_employee_pin_username_digits_only():
  with pytest.raises(ValidationError):
    Employee.model_validate(
      {"id": 1, "first_name": "A", "last_name": "B", "pin_username": "12a", "pin_hash": "$2a$06$x", "updated_at": T}
    )


def test_fingerprint_template_masked_unless_revealed():
  f = Fingerprint.model_validate(
    {"id": uuid4(), "employee_id": 1, "finger": "left_index", "template": b"\x00secret-bytes", "registered_at": T, "instance_id": "1"}
  )
  encoded = base64.b64encode(b"\x00secret-bytes").decode()
  for text in (repr(f), str(f), f.model_dump_json()):
    assert "secret-bytes" not in text and encoded not in text
  assert encoded in f.model_dump_json(context=REVEAL)
  assert Fingerprint.model_validate_json(f.model_dump_json(context=REVEAL)).template.get_secret_value() == b"\x00secret-bytes"


def test_fingerprint_needs_a_finger():
  base = {"id": uuid4(), "employee_id": 1, "template": b"t", "registered_at": T, "instance_id": "1"}
  with pytest.raises(ValidationError):
    Fingerprint.model_validate(base)
  assert Fingerprint.model_validate({**base, "finger": "right_little"}).finger is Finger.RIGHT_LITTLE


def test_pin_hash_masked_unless_revealed():
  e = Employee.model_validate(
    {"id": 1, "first_name": "A", "last_name": "B", "pin_username": "12", "pin_hash": "$2a$06$abcdef", "updated_at": T}
  )
  assert "abcdef" not in repr(e) and "abcdef" not in e.model_dump_json()
  assert "abcdef" in e.model_dump_json(context=REVEAL)


def test_settings_defaults_match_the_seed_row():
  s = Settings()
  assert (s.auto_clock_out_enabled, s.auto_clock_out_run_time, s.auto_clock_out_stamp_time) == (True, time(23), time(23))
  assert s.auto_clock_out_frequency is AutoClockOutFrequency.DAILY
  assert (s.lunches_enabled, s.breaks_enabled) == (True, True)
  assert (s.paid_break_minutes, s.weekly_hours_alert, s.max_breaks_per_day) == (30, Decimal(40), 2)
  assert (s.break_grace_minutes, s.lunch_expected_minutes, s.lunch_grace_minutes) == (15, 30, 15)
  assert "subtract_lunch" not in Settings.model_fields


def test_settings_new_columns_default_when_absent():
  # A clock's SELECT names its own columns (0.2.0's five), so 0.3.0's columns can be absent from a row it loads.
  old_row = {
    "auto_clock_out_enabled": True,
    "auto_clock_out_run_time": time(23),
    "auto_clock_out_stamp_time": time(23),
    "subtract_lunch": False,  # dropped in 0.4.0; ignored like any unknown column
  }
  s = Settings.model_validate(old_row)
  assert (s.auto_clock_out_frequency, s.lunches_enabled, s.breaks_enabled) == (AutoClockOutFrequency.DAILY, True, True)
  s = Settings.model_validate({**old_row, "auto_clock_out_frequency": "daily", "lunches_enabled": False, "breaks_enabled": False})
  assert (s.auto_clock_out_frequency, s.lunches_enabled, s.breaks_enabled) == (AutoClockOutFrequency.DAILY, False, False)
  with pytest.raises(ValidationError):
    Settings.model_validate({"auto_clock_out_frequency": "weekly"})
  assert Settings.model_validate(old_row).paid_break_minutes == Settings().paid_break_minutes
  for bad in (
    {"paid_break_minutes": -1},
    {"weekly_hours_alert": 0},
    {"weekly_hours_alert": "40.125"},
    {"max_breaks_per_day": -1},
    {"break_grace_minutes": -1},
    {"lunch_expected_minutes": -1},
    {"lunch_grace_minutes": -1},
  ):
    with pytest.raises(ValidationError):
      Settings.model_validate(bad)
  assert Settings.model_validate_json(Settings(weekly_hours_alert=Decimal("37.5")).model_dump_json()).weekly_hours_alert == Decimal(
    "37.5"
  )


def test_employee_role():
  base = {
    "id": 1,
    "first_name": "Ann",
    "last_name": "Lee",
    "pin_username": "12",
    "pin_hash": "x",
    "updated_at": datetime(2026, 10, 27, tzinfo=UTC),
  }
  assert Employee.model_validate(base).role is EmployeeRole.EMPLOYEE
  assert Employee.model_validate({**base, "role": "admin"}).role is EmployeeRole.ADMIN
  # A pre-0.3.0 payload's is_manager is ignored (extra="ignore"): it no longer grants anything.
  assert Employee.model_validate({**base, "is_manager": True}).role is EmployeeRole.EMPLOYEE
  assert "is_manager" not in Employee.model_fields
  with pytest.raises(ValidationError):
    Employee.model_validate({**base, "role": "owner"})


def test_auto_clock_out_run_row():
  ny = ZoneInfo("America/New_York")
  run = AutoClockOutRun(
    id=1,
    scheduled_for=datetime(2026, 10, 27, 23, 0, tzinfo=ny),
    scheduled_tz="America/New_York",
    stamp=datetime(2026, 10, 27, 22, 0, tzinfo=ny),
  )
  assert (run.ran_at, run.closed) == (None, None)
  assert run.scheduled_for == datetime(2026, 10, 28, 3, 0, tzinfo=UTC)
  assert run.scheduled_for.tzinfo is UTC


def test_settings_accept_a_stamp_after_the_run_time():
  # No stamp <= run rule (owner, 2026-10-27, superseding R41.3).
  s = Settings(auto_clock_out_run_time=time(2), auto_clock_out_stamp_time=time(23))
  assert (s.auto_clock_out_run_time, s.auto_clock_out_stamp_time) == (time(2), time(23))


def test_unknown_columns_are_ignored():
  assert Group.model_validate({"id": 1, "name": "default", "added_later": 5}) == Group(id=1, name="default")


def test_employee_contact_fields():
  base = {"id": 10001, "first_name": "Ann", "last_name": "Lee", "pin_username": "10001", "pin_hash": "x", "updated_at": T}
  e = Employee.model_validate(base)
  assert (e.phone, e.email, e.fingerprint_exempt) == (None, None, False)
  e = Employee.model_validate({**base, "phone": "+15551234567", "email": "ann@example.com", "fingerprint_exempt": True})
  assert (e.phone, e.email, e.fingerprint_exempt) == ("+15551234567", "ann@example.com", True)
  for bad in ({"phone": "555-123-4567"}, {"phone": "+15551234567\n"}, {"email": "ann@example"}, {"email": "a n@b.co"}):
    with pytest.raises(ValidationError):
      Employee.model_validate(base | bad)


def test_bypass_reason_ties_the_optional_columns():
  base = {"id": uuid4(), "employee_id": 1, "at": T, "instance_id": "1"}
  override = {"punch_id": uuid4(), "manager_id": 2, "pin_only": False}
  for reason in (BypassReason.OVERRIDE_NO_FINGERPRINT, BypassReason.OVERRIDE_FINGERPRINT_SKIPPED):
    assert FingerprintBypass.model_validate(base | override | {"reason": reason}).reason.is_override
    for missing in override:
      with pytest.raises(ValidationError):
        FingerprintBypass.model_validate(base | {k: v for k, v in override.items() if k != missing} | {"reason": reason})
  for reason in (BypassReason.ADMIN_PIN_LOGIN, BypassReason.EXEMPT_PIN_LOGIN):
    assert not FingerprintBypass.model_validate(base | {"reason": reason}).reason.is_override
    FingerprintBypass.model_validate(base | {"reason": reason, "punch_id": uuid4()})  # a PIN rescan's punch
    for extra in ({"manager_id": 2}, {"pin_only": True}):
      with pytest.raises(ValidationError):
        FingerprintBypass.model_validate(base | extra | {"reason": reason})


def test_employee_names():
  # First and last are required, the middle name optional; the clock shows first and last.
  base = {"id": 1, "first_name": "Ann", "last_name": "Lee", "pin_username": "12", "pin_hash": "x", "updated_at": T}
  e = Employee.model_validate(base)
  assert (e.first_name, e.middle_name, e.last_name, e.display_name) == ("Ann", None, "Lee", "Ann Lee")
  assert Employee.model_validate(base | {"middle_name": "Beth"}).display_name == "Ann Lee"
  for missing in ("first_name", "last_name"):
    with pytest.raises(ValidationError):
      Employee.model_validate({k: v for k, v in base.items() if k != missing})


def test_settings_scan_defaults():
  s = Settings()
  assert (s.save_scan_images, s.fingerprint_match_margin, s.fingerprint_match_min_score) == (True, 20, 45)
  with pytest.raises(ValidationError):
    Settings(fingerprint_match_margin=-1)
  with pytest.raises(ValidationError):
    Settings(fingerprint_match_min_score=-1)


def test_settings_registration_defaults():
  s = Settings()
  assert (
    s.registration_min_detail_points,
    s.registration_max_detail_points,
    s.registration_centre_tolerance,
    s.registration_agreement_bar,
    s.registration_agreement_needed,
    s.registration_resemblance_bar,
  ) == (20, 120, 100, 41, 1, 40)


def test_settings_afis_rule_defaults():
  s = Settings()
  assert (
    s.afis_centre_tolerance,
    s.afis_min_detail_points,
    s.afis_max_detail_points,
    s.afis_agreement_bar,
    s.afis_agreement_needed,
    s.afis_resemblance_bar,
    s.afis_resemblance_days,
  ) == (80, 15, 80, 40.0, 1, 35.0, 28)


def test_afis_scan_template_masks_template():
  data = {"id": uuid4(), "fingerprint_id": uuid4(), "employee_id": 1, "at": T, "template": b"\x01\x02"}
  t = AfisScanTemplate.model_validate(data)
  assert "x01" not in repr(t)
  assert base64.b64encode(b"\x01\x02").decode() not in t.model_dump_json()
  back = AfisScanTemplate.model_validate_json(t.model_dump_json(context=REVEAL))
  assert back.template is not None and back.template.get_secret_value() == b"\x01\x02"
  assert AfisScanTemplate.model_validate({**data, "template": None}).template is None


def test_settings_have_no_rescan_cap():
  # A registration never gives up (owner, 2026-11-17): the cap on disagreeing presses is gone.
  assert "registration_disagreement_retries" not in Settings.model_fields


@pytest.mark.parametrize(
  "values",
  [
    {"registration_min_detail_points": -1},
    {"registration_min_detail_points": 50, "registration_max_detail_points": 49},
    {"registration_centre_tolerance": -1},
    {"registration_agreement_bar": -1},
    {"registration_agreement_needed": -1},
    {"registration_agreement_needed": 5},
    {"registration_resemblance_bar": -1},
    {"afis_min_detail_points": 50, "afis_max_detail_points": 49},
    {"afis_agreement_needed": 5},
    {"afis_agreement_needed": 3, "afis_refine_scans": 3},
    {"afis_resemblance_days": -1},
    {"afis_centre_tolerance": -1},
  ],
)
def test_settings_registration_bounds(values: dict[str, int]):
  with pytest.raises(ValidationError):
    Settings.model_validate(values)


def test_fingerprint_scan_round_trips():
  fingerprint_id = uuid4()
  data = {
    "id": uuid4(),
    "at": T,
    "instance_id": "1",
    "result": "matched",
    "best_fingerprint_id": fingerprint_id,
    "best_employee_id": 1,
    "best_finger": "left_index",
    "best_score": 90,
    "other_fingerprint_id": uuid4(),
    "other_employee_id": 2,
    "other_finger": "right_thumb",
    "other_score": 50,
    "scores": {fingerprint_id: 40},
    "margin": 15,
    "outcome": "punched",
    "punch_id": uuid4(),
    "retry_message": "m",
    "probe": b"probe",
    "image": b"image",
    "image_width": 160,
    "image_height": 120,
    "received_at": T,
    "db_login": "clock",
  }
  scan = FingerprintScan.model_validate(data)
  assert (scan.result, scan.outcome, scan.best_finger) == (ScanResult.MATCHED, ScanOutcome.PUNCHED, Finger.LEFT_INDEX)
  assert scan.image is not None and scan.image.get_secret_value() == b"image"
  assert scan.scores == {fingerprint_id: 40}
  assert FingerprintScan.model_validate(scan.model_dump()) == scan


def test_new_fields_default_for_older_readers():
  punch = Punch(id=uuid4(), employee_id=1, kind=PunchKind.CLOCK_IN, at=T, instance_id="1")
  correction = PunchCorrection(id=uuid4(), punch_id=punch.id, action=CorrectionAction.VOID, recorded_at=T)
  assert (punch.edit_id, correction.db_login, correction.edit_id) == (None, None, None)


def test_settings_overtime_warning_minutes_bounds():
  with pytest.raises(ValidationError):
    Settings(overtime_warning_minutes=0)
  with pytest.raises(ValidationError):
    Settings(weekly_hours_alert=Decimal(1), overtime_warning_minutes=60)
  Settings(weekly_hours_alert=Decimal(1), overtime_warning_minutes=59)


def test_settings_afis_defaults():
  s = Settings()
  assert (s.fingerprint_matcher, s.afis_match_min_score, s.afis_match_margin) == (FingerprintMatcher.OLD, 40.0, 0.0)
  assert (s.afis_refine_wait_days, s.afis_refine_scans, s.afis_refine_screen_bar) == (7, 5, 40.0)
  assert "afis_refine_weekly" not in Settings.model_fields
  with pytest.raises(ValidationError):
    Settings(afis_refine_scans=0)


def test_fingerprint_scan_afis_fields_round_trip():
  best, other = uuid4(), uuid4()
  scan = FingerprintScan(
    id=uuid4(),
    at=T,
    instance_id="1",
    result=ScanResult.MATCHED,
    margin=15,
    old_result=ScanResult.NO_MATCH,
    afis_best_fingerprint_id=best,
    afis_best_employee_id=1,
    afis_best_finger=Finger.LEFT_INDEX,
    afis_best_score=41.5,
    afis_other_fingerprint_id=other,
    afis_other_employee_id=2,
    afis_other_finger=Finger.RIGHT_THUMB,
    afis_other_score=12.25,
    afis_scores={best: 41.5, other: 12.25},
    afis_result=ScanResult.MATCHED,
    afis_ms=37,
    matcher_setting=FingerprintMatcher.SOURCEAFIS,
    decided_by=MatcherName.SOURCEAFIS,
  )
  back = FingerprintScan.model_validate_json(scan.model_dump_json())
  assert back == scan
  assert all(isinstance(k, UUID) for k in back.afis_scores)


def test_afis_print_and_image_round_trip_revealed():
  print_id = uuid4()
  p = AfisPrint.model_validate(
    {
      "id": print_id,
      "fingerprint_id": uuid4(),
      "templates": [b"\x00one", b"two"],
      "source": "registration",
      "active": True,
      "built_at": T,
      "instance_id": "1",
    }
  )
  assert p.source is AfisPrintSource.REGISTRATION
  assert "one" not in p.model_dump_json() and base64.b64encode(b"\x00one").decode() not in p.model_dump_json()
  back = AfisPrint.model_validate_json(p.model_dump_json(context=REVEAL))
  assert [t.get_secret_value() for t in back.templates] == [b"\x00one", b"two"]

  img = AfisPrintImage.model_validate({"afis_print_id": print_id, "position": 0, "image": b"\x01\x02", "width": 384, "height": 290})
  assert base64.b64encode(b"\x01\x02").decode() not in img.model_dump_json()
  back_img = AfisPrintImage.model_validate_json(img.model_dump_json(context=REVEAL))
  assert back_img.image.get_secret_value() == b"\x01\x02" and back_img.scan_id is None
