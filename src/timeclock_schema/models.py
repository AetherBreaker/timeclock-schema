"""One model per table row (spec §4.2-4.3)."""

# Standard library imports
import base64
from datetime import date, time, timedelta
from decimal import Decimal
from typing import Annotated, Any, Final, Self
from uuid import UUID

# Third party imports
from pydantic import (
  Field,
  SecretBytes,
  SecretStr,
  SerializationInfo,
  StringConstraints,
  field_serializer,
  field_validator,
  model_validator,
)

# First party imports
from timeclock_schema.base import LocalTime, TimeclockModel, UtcDatetime
from timeclock_schema.enums import (
  AfisPrintSource,
  AutoClockOutFrequency,
  BypassReason,
  CorrectionAction,
  EmployeeRole,
  Finger,
  FingerprintChangeAction,
  FingerprintMatcher,
  MatcherName,
  OvertimeEmailKind,
  PunchKind,
  RuleAction,
  ScanOutcome,
  ScanResult,
)

_MASK = "**********"

PHONE_PATTERN: Final = r"^[+]1[0-9]{10}$"
"""A stored phone number: a US number as `+1` and ten digits (`employees.phone`'s check)."""
EMAIL_PATTERN: Final = r"^[^@\s]+@[^@\s]+[.][^@\s]+$"
"""A stored email: something, `@`, something, a dot, something (`employees.email`'s check)."""


class Group(TimeclockModel):
  """`groups` row."""

  id: int
  name: str


class Employee(TimeclockModel):
  """`employees` row."""

  id: int
  first_name: str
  middle_name: str | None = None
  last_name: str
  pin_username: Annotated[str, StringConstraints(pattern=r"^[0-9]+$")]
  pin_hash: SecretStr
  role: EmployeeRole = EmployeeRole.EMPLOYEE
  active: bool = True
  group_id: int = 1
  phone: Annotated[str, StringConstraints(pattern=PHONE_PATTERN)] | None = None
  email: Annotated[str, StringConstraints(pattern=EMAIL_PATTERN)] | None = None
  fingerprint_exempt: bool = False
  """Logs in by PIN alone: no fingerprint step and no override (§6.4)."""
  overtime_emails_to_employee: bool = True
  overtime_emails_to_managers: bool = True
  """Whether the overtime hours emails go to the employee and to their group's managers; a clock's named SELECT doesn't read them."""
  updated_at: UtcDatetime

  @property
  def display_name(self) -> str:
    """First and last name, as the clock shows it; the middle name stays in the database."""
    return f"{self.first_name} {self.last_name}"

  # JSON input needs no validator: SecretStr accepts the revealed string as is.
  @field_serializer("pin_hash", when_used="json")
  def _serialize_pin_hash(self, value: SecretStr, info: SerializationInfo) -> str:
    return value.get_secret_value() if info.context and info.context.get("reveal_secrets") else _MASK


class Fingerprint(TimeclockModel):
  """`fingerprints` row; `template` is libfprint's serialized `FpPrint` (R15)."""

  id: UUID
  employee_id: int
  finger: Finger
  template: SecretBytes
  registered_at: UtcDatetime
  instance_id: str
  db_login: str | None = None

  # Revealed JSON carries the template as base64, since raw bytes aren't valid JSON text; the validator reverses it.
  @field_serializer("template", when_used="json")
  def _serialize_template(self, value: SecretBytes, info: SerializationInfo) -> str:
    return base64.b64encode(value.get_secret_value()).decode() if info.context and info.context.get("reveal_secrets") else _MASK

  @field_validator("template", mode="before")
  @classmethod
  def _decode_template(cls, value: object) -> object:
    return base64.b64decode(value, validate=True) if isinstance(value, str) else value


class AfisPrint(TimeclockModel):
  """`afis_prints` row: one version of a fingerprint's SourceAFIS templates (a scan scores the best of them); one is active."""

  id: UUID
  fingerprint_id: UUID
  templates: tuple[SecretBytes, ...]
  source: AfisPrintSource
  active: bool
  built_at: UtcDatetime
  instance_id: str
  db_login: str | None = None

  # Base64 in revealed JSON, as Fingerprint.template.
  @field_serializer("templates", when_used="json")
  def _serialize_templates(self, value: tuple[SecretBytes, ...], info: SerializationInfo) -> list[str]:
    reveal = bool(info.context and info.context.get("reveal_secrets"))
    return [base64.b64encode(t.get_secret_value()).decode() if reveal else _MASK for t in value]

  @field_validator("templates", mode="before")
  @classmethod
  def _decode_templates(cls, value: object) -> object:
    if isinstance(value, list | tuple):
      return tuple(base64.b64decode(t, validate=True) if isinstance(t, str) else t for t in value)
    return value


class AfisPrintImage(TimeclockModel):
  """`afis_print_images` row: a scan image an `AfisPrint` was built from; biometric."""

  afis_print_id: UUID
  position: int
  image: SecretBytes
  width: int
  height: int
  scan_id: UUID | None = None

  @field_serializer("image", when_used="json")
  def _serialize_image(self, value: SecretBytes, info: SerializationInfo) -> str:
    return base64.b64encode(value.get_secret_value()).decode() if info.context and info.context.get("reveal_secrets") else _MASK

  @field_validator("image", mode="before")
  @classmethod
  def _decode_image(cls, value: object) -> object:
    return base64.b64decode(value, validate=True) if isinstance(value, str) else value


class AfisScanTemplate(TimeclockModel):
  """`afis_scan_templates` row: a confirmed scan's SourceAFIS template; biometric. `template` is None where SourceAFIS couldn't read it."""

  id: UUID
  """The scan's id."""
  fingerprint_id: UUID
  employee_id: int
  at: UtcDatetime
  template: SecretBytes | None = None

  @field_serializer("template", when_used="json")
  def _serialize_template(self, value: SecretBytes | None, info: SerializationInfo) -> str | None:
    if value is None:
      return None
    return base64.b64encode(value.get_secret_value()).decode() if info.context and info.context.get("reveal_secrets") else _MASK

  @field_validator("template", mode="before")
  @classmethod
  def _decode_template(cls, value: object) -> object:
    return base64.b64decode(value, validate=True) if isinstance(value, str) else value


class FingerprintScan(TimeclockModel):
  """`fingerprint_scans` row: one scan, with its best and next-best prints; `probe` and `image` are biometric.

  `result` is the decision. `best_*`, `other_*`, `scores`, `margin` and `old_result` are the old matcher's; `afis_*` are
  SourceAFIS's, null (`afis_scores` empty) where it didn't run. `decided_by` is null where neither answer was taken.
  """

  id: UUID
  at: UtcDatetime
  instance_id: str
  result: ScanResult
  best_fingerprint_id: UUID | None = None
  best_employee_id: int | None = None
  best_finger: Finger | None = None
  best_score: int | None = None
  other_fingerprint_id: UUID | None = None
  other_employee_id: int | None = None
  other_finger: Finger | None = None
  other_score: int | None = None
  scores: dict[UUID, int] = Field(default_factory=dict)
  """Every print's score, by fingerprint id."""
  margin: int
  outcome: ScanOutcome | None = None
  punch_id: UUID | None = None
  retry_message: str | None = None
  probe: SecretBytes | None = None
  image: SecretBytes | None = None
  image_width: int | None = None
  image_height: int | None = None
  received_at: UtcDatetime | None = None
  db_login: str | None = None
  old_result: ScanResult | None = None
  afis_best_fingerprint_id: UUID | None = None
  afis_best_employee_id: int | None = None
  afis_best_finger: Finger | None = None
  afis_best_score: float | None = None
  afis_other_fingerprint_id: UUID | None = None
  afis_other_employee_id: int | None = None
  afis_other_finger: Finger | None = None
  afis_other_score: float | None = None
  afis_scores: dict[UUID, float] = Field(default_factory=dict)
  """Every print's SourceAFIS score, by fingerprint id."""
  afis_result: ScanResult | None = None
  afis_ms: int | None = None
  matcher_setting: FingerprintMatcher | None = None
  decided_by: MatcherName | None = None


class Punch(TimeclockModel):
  """`punches` row."""

  id: UUID
  employee_id: int
  kind: PunchKind
  at: UtcDatetime
  instance_id: str
  automatic: bool = False
  received_at: UtcDatetime | None = None
  db_login: str | None = None
  edit_id: UUID | None = None  # the page save that added it


class PunchCorrection(TimeclockModel):
  """`punch_corrections` row; for each punch the newest correction wins."""

  id: UUID
  punch_id: UUID
  action: CorrectionAction
  new_at: UtcDatetime | None = None
  new_kind: PunchKind | None = None
  note: str = ""
  recorded_at: UtcDatetime
  db_login: str | None = None
  edit_id: UUID | None = None  # the page save that wrote it

  @model_validator(mode="after")
  def _check_new_values(self) -> Self:
    has_new_value = self.new_at is not None or self.new_kind is not None
    if self.action is CorrectionAction.AMEND and not has_new_value:
      raise ValueError("an amend needs new_at or new_kind")
    if self.action is CorrectionAction.VOID and has_new_value:
      raise ValueError("a void takes neither new_at nor new_kind")
    return self


class FingerprintChange(TimeclockModel):
  """`fingerprint_changes` row: a print added, replaced or removed, with the approving admin (none for a first add)."""

  id: UUID
  employee_id: int
  finger: Finger
  action: FingerprintChangeAction
  approved_by: int | None = None
  pin_only: bool | None = None
  at: UtcDatetime
  instance_id: str
  received_at: UtcDatetime | None = None
  db_login: str | None = None


class FingerprintBypass(TimeclockModel):
  """`fingerprint_bypasses` row: a PIN login without a fingerprint (R23.5).

  An override names its punch, its manager and whether the manager used a PIN alone; an admin's or exempt employee's
  login names neither of the last two, and a punch only when its PIN authorized one (the table's check).
  """

  id: UUID
  punch_id: UUID | None = None
  employee_id: int
  manager_id: int | None = None
  reason: BypassReason
  pin_only: bool | None = None
  at: UtcDatetime
  instance_id: str
  received_at: UtcDatetime | None = None
  db_login: str | None = None

  @model_validator(mode="after")
  def _check_reason(self) -> Self:
    if self.reason.is_override and None in {self.punch_id, self.manager_id, self.pin_only}:
      raise ValueError("an override names its punch, manager and pin_only")
    if not self.reason.is_override and (self.manager_id is not None or self.pin_only is not None):
      raise ValueError("a PIN login names no manager and no pin_only")
    return self


class Edit(TimeclockModel):
  """`edits` row: one save from the shift corrections page, with its note."""

  id: UUID
  note: str = ""
  db_login: str | None = None
  recorded_at: UtcDatetime


class EmployeeChange(TimeclockModel):
  """`employee_changes` row: one changed employee column, from any login; a PIN change is field "pin" with no values."""

  id: UUID
  employee_id: int
  field: str
  old_value: str | None = None
  new_value: str | None = None
  edit_id: UUID | None = None
  db_login: str
  recorded_at: UtcDatetime


class Editor(TimeclockModel):
  """`backend.editors` row: an account let into the shift corrections page. Only production's rows are read."""

  email: str
  employee_id: int | None = None
  developer: bool = False


class RuleRow(TimeclockModel):
  """`rules` row, targeting exactly one group or one employee (R34)."""

  id: int
  kind: str
  params: dict[str, Any] = Field(default_factory=dict)
  group_id: int | None = None
  employee_id: int | None = None
  on_violation: RuleAction
  updated_at: UtcDatetime

  @model_validator(mode="after")
  def _check_one_target(self) -> Self:
    if (self.group_id is None) == (self.employee_id is None):
      raise ValueError("a rule needs exactly one of group_id and employee_id")
    return self


class BusinessHours(TimeclockModel):
  """`config.business_hours` row (R40.3)."""

  id: int
  weekday: Annotated[int, Field(ge=1, le=7)]
  """ISO weekday, 1 = Monday."""
  opens: LocalTime
  closes: LocalTime

  @model_validator(mode="after")
  def _check_order(self) -> Self:
    if self.opens >= self.closes:
      raise ValueError("opens must be earlier than closes")
    return self


class Settings(TimeclockModel):
  """The one `config.settings` row; its `id` column is ignored."""

  auto_clock_out_enabled: bool = True
  auto_clock_out_run_time: LocalTime = time(23, 0)
  auto_clock_out_stamp_time: LocalTime = time(23, 0)
  auto_clock_out_frequency: AutoClockOutFrequency = AutoClockOutFrequency.DAILY
  lunches_enabled: bool = True
  breaks_enabled: bool = True
  """Business-wide switches for starting a lunch or a break (ending one is always offered); a per-group override may come later."""
  paid_break_minutes: Annotated[int, Field(ge=0)] = 30
  """Paid break time allowed per local day; break time beyond it is unpaid (§4.5)."""
  break_limit_minutes: Annotated[int, Field(ge=0)] = 15
  """Paid time allowed per break, exactly: a break's time beyond it is unpaid, and only its paid part counts against
  `paid_break_minutes`. 0: no per-break limit."""
  max_breaks_per_day: Annotated[int, Field(ge=0)] = 2
  """Breaks an employee is expected to take in a local day; the shift corrections page flags a shift holding one past
  it (never blocking anything). 0: no limit."""
  break_grace_minutes: Annotated[int, Field(ge=0)] = 15
  """How far past `break_limit_minutes` a break may run before the shift corrections page flags it as long; never
  blocks anything."""
  lunch_expected_minutes: Annotated[int, Field(ge=0)] = 30
  """A lunch's expected longest length; payroll never reads it, only the shift corrections page's long-lunch flag."""
  lunch_grace_minutes: Annotated[int, Field(ge=0)] = 15
  """How far past `lunch_expected_minutes` a lunch may run before the shift corrections page flags it as long."""
  weekly_hours_alert: Annotated[Decimal, Field(gt=0, max_digits=6, decimal_places=2)] = Decimal(40)
  """The weekly hours alert's limit in hours, worked plus paid breaks (§6.11); it never restricts anyone."""
  overtime_warning_minutes: Annotated[int, Field(gt=0)] = 30
  """How long before `weekly_hours_alert`'s limit the overtime warning email goes out; less than the limit."""
  save_scan_images: bool = True
  """Whether the clocks store each scan's image in `fingerprint_scans`."""
  fingerprint_match_margin: Annotated[int, Field(ge=0)] = 20
  """How far the best score must beat the best of a different employee's to count as a match."""
  fingerprint_match_min_score: Annotated[int, Field(ge=0)] = 45
  """The lowest best score that counts as a match; 40 or less leaves the reader's own threshold (40) in charge."""
  registration_min_detail_points: Annotated[int, Field(ge=0)] = 20
  """Registration: the fewest detail points a press may have (a light or partial press has fewer)."""
  registration_max_detail_points: Annotated[int, Field(ge=0)] = 120
  """Registration: the most detail points a press may have (a smudged or noisy press has more); at least the fewest."""
  registration_centre_tolerance: Annotated[int, Field(ge=0)] = 100
  """Registration: how far in pixels a press's detail points' centroid may sit from the reader window's centre."""
  registration_agreement_bar: Annotated[int, Field(ge=0)] = 41
  """Registration: the score against another press of the same registration at which a press agrees with it."""
  registration_agreement_needed: Annotated[int, Field(ge=0, le=4)] = 1
  """Registration: how many of the other 4 kept presses each press must agree with."""
  registration_resemblance_bar: Annotated[int, Field(ge=0)] = 40
  """Registration: the score against another person's press at which a new press resembles it."""
  fingerprint_matcher: FingerprintMatcher = FingerprintMatcher.OLD
  """Which matcher decides a scan."""
  afis_match_min_score: Annotated[float, Field(ge=0)] = 40.0
  """The lowest SourceAFIS best score that counts as a match."""
  afis_match_margin: Annotated[float, Field(ge=0)] = 0.0
  """How far the best SourceAFIS score must beat the best of a different employee's to count as a match."""
  afis_refine_wait_days: Annotated[int, Field(ge=0)] = 7
  """How many days old a confirmed scan must be before refinement may build a SourceAFIS version from it."""
  afis_refine_scans: Annotated[int, Field(ge=1)] = 5
  """How many recent confirmed scans a rebuilt SourceAFIS version is made from."""
  afis_refine_screen_bar: Annotated[float, Field(gt=0)] = 40.0
  """Refinement's wrong-person screen: a candidate version is rejected when another employee's scan scores this or more on it.

  Raising it loosens the screen.
  """
  afis_refine_weekly: bool = False
  """Whether a refine run is also requested weekly (Monday 03:00); runs are otherwise requested by hand."""
  afis_centre_tolerance: Annotated[int, Field(ge=0)] = 80
  """SourceAFIS registration: how far in pixels a press's detail points' centroid may sit from the reader window's centre."""
  afis_min_detail_points: Annotated[int, Field(ge=0)] = 15
  """SourceAFIS registration: the fewest detail points a press may have."""
  afis_max_detail_points: Annotated[int, Field(ge=0)] = 80
  """SourceAFIS registration: the most detail points a press may have; at least the fewest."""
  afis_agreement_bar: Annotated[float, Field(ge=0)] = 40.0
  """SourceAFIS registration: the score against another press of the same registration at which a press agrees with it."""
  afis_agreement_needed: Annotated[int, Field(ge=0, le=4)] = 1
  """SourceAFIS registration: how many of the other 4 kept presses each press must agree with; fewer than `afis_refine_scans`."""
  afis_resemblance_bar: Annotated[float, Field(ge=0)] = 35.0
  """SourceAFIS registration: the score against another person's confirmed scan at which a new press resembles it."""
  afis_resemblance_days: Annotated[int, Field(ge=0)] = 28
  """SourceAFIS registration: how many days back another person's confirmed scans are screened against."""

  @model_validator(mode="after")
  def _check_detail_points(self) -> Self:
    if self.registration_max_detail_points < self.registration_min_detail_points:
      raise ValueError("registration_max_detail_points must be at least registration_min_detail_points")
    if self.afis_max_detail_points < self.afis_min_detail_points:
      raise ValueError("afis_max_detail_points must be at least afis_min_detail_points")
    return self

  @model_validator(mode="after")
  def _check_agreement_needed(self) -> Self:
    if self.afis_agreement_needed >= self.afis_refine_scans:
      raise ValueError("afis_agreement_needed must be less than afis_refine_scans")
    return self

  @model_validator(mode="after")
  def _check_warning_lead(self) -> Self:
    if self.overtime_warning_minutes >= self.weekly_hours_alert * 60:
      raise ValueError("overtime_warning_minutes must be less than weekly_hours_alert in minutes")
    return self


class AutoClockOutRun(TimeclockModel):
  """`backend.auto_clock_out_runs` row: one scheduled automatic clock-out; `ran_at` and `closed` stay None until it runs."""

  id: int
  scheduled_for: UtcDatetime
  scheduled_tz: str
  stamp: UtcDatetime
  ran_at: UtcDatetime | None = None
  closed: int | None = None


class ScheduledRun(TimeclockModel):
  """`backend.scheduled_runs` row: a catch-up job's last completed run; `period` is the run's own label, `scheduled_for` its due instant."""

  name: str
  period: str
  scheduled_for: UtcDatetime
  completed_at: UtcDatetime


class ReportRecipient(TimeclockModel):
  """`backend.report_recipients` row: one address a scheduled report's entry sends to. Only production's rows are read."""

  report: str
  email: str


class ReportSend(TimeclockModel):
  """`backend.report_sends` row: a developer's request to send a report's week now, and its outcome."""

  id: int
  report: str
  week_start: date
  recipients: list[str]
  requested_by: str
  requested_at: UtcDatetime
  status: str
  finished_at: UtcDatetime | None = None
  error: str | None = None


class ReportSchedule(TimeclockModel):
  """`backend.report_schedules` row: a scheduled report's cron line, in the backend's zone. Only production's rows are read."""

  report: str
  cron: str


class GroupManagerEmail(TimeclockModel):
  """`backend.group_manager_emails` row: an address a group's overtime emails copy its managers on. Only production's rows are read."""

  group_name: str
  email: Annotated[str, StringConstraints(pattern=EMAIL_PATTERN)]


class OvertimeEmail(TimeclockModel):
  """`backend.overtime_emails` row: one overtime hours email; `week_of` is the week's local Monday.

  A warning holds only `warning_line`, a reached email both lines, a reset neither and the kinds it `resets`.
  """

  id: int
  employee_id: int
  week_of: date
  kind: OvertimeEmailKind
  warning_line: timedelta | None = None
  reached_line: timedelta | None = None
  resets: tuple[OvertimeEmailKind, ...] | None = None
  total: timedelta
  subject: str
  body: str
  created_at: UtcDatetime


class OvertimeEmailCopy(TimeclockModel):
  """`backend.overtime_email_copies` row: one address an email went to; `sent_at` or `error` once tried, never both."""

  email_id: int
  address: str
  sent_at: UtcDatetime | None = None
  error: str | None = None
