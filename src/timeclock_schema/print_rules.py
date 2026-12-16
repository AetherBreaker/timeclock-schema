"""Registration's and refinement's decisions on fingerprints: judge the presses, then the finger.

Pure and matcher-free: callers measure and score (bozorth3's int scores or SourceAFIS's floats), the rules decide. Every
bar comes from a `Bars`, so a settings change applies from the next session.
"""

# Standard library imports
import logging
import math
import statistics
from collections.abc import Iterable, Mapping, Sequence  # noqa: TC003  # the dataclass annotations are evaluated at runtime
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Final, Self
from uuid import UUID  # noqa: TC003  # the dataclass annotations are evaluated at runtime

# First party imports
from timeclock_schema.enums import Finger  # noqa: TC001  # the dataclass annotations are evaluated at runtime

if TYPE_CHECKING:
  # First party imports
  from timeclock_schema.models import Settings

LOGGER = logging.getLogger(__name__)

PRESSES: Final = 5  # presses in a template
SCAN_DAYS: Final = 28  # the scan log's retention (migration 0012): a longer window counts as this


class Failure(StrEnum):
  """Why a press is replaced.

  A press failing its own checks (`press_failure`) is replaced as soon as it's judged; `DISAGREES` waits for `PRESSES`
  kept presses, since a later press may yet agree with it. A registration never gives up (owner, 2026-11-17): it ends
  on a passing set, the press timeout or Cancel.
  """

  OFF_CENTRE = "off centre"
  TOO_FEW = "too few detail points"
  TOO_MANY = "too many detail points"
  DISAGREES = "disagrees"


@dataclass(frozen=True)
class Bars:
  """The numbers the rules judge by, for either matcher."""

  centre_tolerance: float
  min_detail_points: int
  max_detail_points: int
  agreement_bar: float
  agreement_needed: int
  resemblance_bar: float

  @classmethod
  def bozorth3(cls, settings: Settings) -> Self:
    """The old matcher's: the `registration_*` columns."""
    return cls(
      settings.registration_centre_tolerance,
      settings.registration_min_detail_points,
      settings.registration_max_detail_points,
      settings.registration_agreement_bar,
      settings.registration_agreement_needed,
      settings.registration_resemblance_bar,
    )

  @classmethod
  def sourceafis(cls, settings: Settings) -> Self:
    """SourceAFIS's: the `afis_*` columns."""
    return cls(
      settings.afis_centre_tolerance,
      settings.afis_min_detail_points,
      settings.afis_max_detail_points,
      settings.afis_agreement_bar,
      settings.afis_agreement_needed,
      settings.afis_resemblance_bar,
    )


def off_centre(points: Iterable[Sequence[float]], width: float, height: float) -> float:
  """The distance from the centroid of the points' first two coordinates to the frame's centre; nan with no points."""
  xs, ys = [], []
  for point in points:
    xs.append(point[0])
    ys.append(point[1])
  if not xs:
    return math.nan
  return math.hypot(statistics.fmean(xs) - width / 2, statistics.fmean(ys) - height / 2)


def press_failure(detail_points: int, off_centre: float, bars: Bars) -> Failure | None:
  """The checks a press needs no other press for: its distance from centre, then its detail-point count.

  Centre first, as `Failure` orders them: a touch at the edge is both off centre and short of detail, and centring fixes
  both. No points at all is too few whatever the bars (the offset is then nan, which no tolerance rejects).
  """
  if detail_points == 0:
    return Failure.TOO_FEW
  if off_centre > bars.centre_tolerance:
    return Failure.OFF_CENTRE
  if detail_points < bars.min_detail_points:
    return Failure.TOO_FEW
  if detail_points > bars.max_detail_points:
    return Failure.TOO_MANY
  return None


def disagreeing(agreement: Sequence[Sequence[float]], bars: Bars) -> frozenset[int]:
  """The rows scoring the agreement bar against fewer than `agreement_needed` of the other rows; the diagonal is ignored."""
  return frozenset(
    i
    for i, row in enumerate(agreement)
    if sum(score >= bars.agreement_bar for j, score in enumerate(row) if j != i) < bars.agreement_needed
  )


@dataclass(frozen=True)
class OtherRef:
  """Another person's print by identity alone: what a session knows of it until a press resembles it."""

  print_id: UUID
  employee_id: int
  finger: Finger


@dataclass(frozen=True)
class OtherPrint:
  """Another person's print, as the rules judge it."""

  print_id: UUID
  employee_id: int
  finger: Finger
  measures: tuple[tuple[int, float], ...]  # each template's (or bozorth3 press's) detail points and offset from centre
  agreement: tuple[tuple[float, ...], ...]  # its templates against each other; the diagonal is ignored


def failing(other: OtherPrint, bars: Bars) -> frozenset[int]:
  """Indexes of `other`'s templates failing their own checks or agreement, judged as a registration judges its own presses."""
  return frozenset(
    i for i, (points, offset) in enumerate(other.measures) if press_failure(points, offset, bars) is not None
  ) | disagreeing(other.agreement, bars)


def counting_pairs[K](
  other: OtherPrint,
  failing: frozenset[int],
  prints: Mapping[K, Sequence[float]],
  scans: Mapping[K, float],
  bar: float,
) -> tuple[bool, dict[K, float]]:
  """Which resemblances to `other` count, and whether its print is careless: `(flag, counting)`.

  `prints[k]` is member k's score against each of `other`'s templates, `scans[k]` its best against `other`'s confirmed
  scans. Flag `other` when a print pair reaches `bar` and most templates fail or every print pair is on a failing one,
  so no careless print fails someone's presses. `counting` maps each member with a counting pair to its best counting
  score: print pairs on passing templates (none when most fail) and every scan pair. A scan is no part of a print, so
  scan pairs never flag; they count because they show `other`'s everyday punches resemble the member.
  """
  mostly = len(failing) * 2 > len(other.measures)
  hits = {k: [j for j, score in enumerate(row) if score >= bar] for k, row in prints.items()}
  flag = any(hits.values()) and (mostly or all(j in failing for js in hits.values() for j in js))
  counting: dict[K, float] = {}
  for k in prints.keys() | scans.keys():
    scores = [] if mostly else [prints[k][j] for j in hits.get(k, ()) if j not in failing]
    if (scan := scans.get(k)) is not None and scan >= bar:
      scores.append(scan)
    if scores:
      counting[k] = max(scores)
  return flag, counting


@dataclass(frozen=True)
class Press[P]:
  """One captured press, scored on the matcher threads."""

  press_id: int  # the session's capture count, from 0
  detail_points: int
  off_centre: float
  vs_session: Mapping[int, float]  # agreement with each earlier press by press_id: the higher of both directions' scores
  vs_prints: Mapping[UUID, tuple[float, ...]]  # score against each template of each other person's print, by print id
  vs_scans: Mapping[UUID, float]  # best score against each other finger's confirmed scans, by print id
  # An other finger's print is attached when a template or a scan of it reaches the resemblance bar: how a session learns it.
  resembled: Mapping[UUID, OtherPrint]
  payload: P = field(repr=False)  # R15: biometric capture data the rules never read


@dataclass(frozen=True)
class NextPress:
  """Ask for another press; `failure` says why one was dropped (None while the first presses come in)."""

  failure: Failure | None


@dataclass(frozen=True)
class TooSimilar:
  """Case C: the finger as a whole resembles `other`; an admin allows or rejects it. `chosen`, `flagged` as `Done`.

  `also_similar`: the other prints it resembles as a whole, most resembling first. With `other` and `flagged`, every
  print its kept presses resemble.
  """

  other: OtherPrint
  chosen: tuple[int, ...]
  flagged: tuple[OtherPrint, ...]
  also_similar: tuple[OtherPrint, ...]


@dataclass(frozen=True)
class Done:
  """The kept presses (`chosen`, by press_id) pass; the `flagged` prints need re-registering (case B)."""

  chosen: tuple[int, ...]
  flagged: tuple[OtherPrint, ...]


type Verdict = NextPress | TooSimilar | Done


class Session[P]:
  """One registration's presses: each checked alone as it comes, then together once `PRESSES` are kept."""

  def __init__(self, others: Sequence[OtherRef], bars: Bars) -> None:
    """`others`: every print but the registrant's (a re-registration's old print, their other fingers), in gallery order.

    A print's measures and agreement only matter once a press resembles it, so they arrive on the first press that does
    (`Press.resembled`), kept or replaced, and its failing templates are worked out then.
    """
    self._others = others
    self._known: dict[UUID, OtherPrint] = {}
    self._failing: dict[UUID, frozenset[int]] = {}
    self._bars = bars
    self._kept: list[Press[P]] = []
    self._presses: list[Press[P]] = []  # every press added, kept or replaced, for `best`
    self._replaced = 0

  @property
  def kept(self) -> tuple[Press[P], ...]:
    """The presses kept so far, in order; after `Done` or `TooSimilar`, the ones to merge."""
    return tuple(self._kept)

  @property
  def replaced(self) -> int:
    """How many presses were dropped and asked for again, for any `Failure`."""
    return self._replaced

  @property
  def resembled(self) -> frozenset[UUID]:
    """Every other finger some press scored the resemblance bar against, by a print or a scan.

    The registrant may be identified as it.
    """
    bar = self._bars.resemblance_bar
    return frozenset(
      pid
      for p in self._presses
      for pid in p.vs_prints.keys() | p.vs_scans.keys()
      if any(x >= bar for x in p.vs_prints.get(pid, ())) or p.vs_scans.get(pid, -math.inf) >= bar
    )

  def pressed(self, press_ids: Sequence[int]) -> tuple[Press[P], ...]:
    """The presses made with these ids (a verdict's `chosen`), in that order."""
    by_id = {p.press_id: p for p in self._presses}
    return tuple(by_id[i] for i in press_ids)

  def best(self) -> tuple[Press[P], ...]:
    """The `PRESSES` best of every press so far, in order, for an admin's forced save; none of the checks apply to it.

    Ranked by agreement alone: how many of the other presses each agrees with, then its scores, best first.
    """
    bar = self._bars.agreement_bar

    def rank(p: Press[P]) -> tuple[int, list[float]]:
      scores = sorted(
        (q.vs_session.get(p.press_id, p.vs_session.get(q.press_id, 0)) for q in self._presses if q is not p), reverse=True
      )
      return sum(x >= bar for x in scores), scores

    return tuple(sorted(sorted(self._presses, key=rank, reverse=True)[:PRESSES], key=lambda p: p.press_id))

  def add(self, press: Press[P]) -> Verdict:  # noqa: C901, PLR0912, PLR0915  # one decision, read top to bottom
    """Replace `press` at once if it fails its own checks, else keep it; once `PRESSES` are kept, judge them together.

    Of the kept presses agreeing with too few others, the one agreeing least is replaced; with none, the finger is judged
    as a whole against other people's fingers. Resemblance pairs a kept press with another person's template or confirmed
    scan scoring at least the resemblance bar. Per other finger, `counting_pairs` says which pairs count and whether its
    print is careless (case B: flagged, so no careless existing print can fail the registrant's presses). On the counting
    pairs: one kept press alone is replaced (case A). Of several, each agreeing with fewer than `agreement_needed` of the
    kept presses that don't resemble it is the registrant's own stray press, replaced as in A; with none, or with every
    kept press resembling it, the finger resembles it (case C). A flagged finger is still judged on what counts.
    """
    bars = self._bars
    for pid, other in press.resembled.items():
      if pid not in self._known:
        self._known[pid], self._failing[pid] = other, failing(other, bars)
    self._presses.append(press)
    verdict: Verdict = NextPress(None)
    outcome = "waiting for more presses"
    if (own := press_failure(press.detail_points, press.off_centre, bars)) is not None:
      # Its own checks need no other press: replaced as it comes, so the count and advice don't wait for five.
      self._replaced += 1
      verdict, outcome = NextPress(own), f"replacing press {press.press_id}: {own}"
    else:
      self._kept.append(press)
    kept = self._kept
    # agreement[i][j]: press i's with press j, by press_id.
    agreement = {
      p.press_id: {q.press_id: q.vs_session.get(p.press_id, p.vs_session.get(q.press_id, 0)) for q in kept if q is not p} for p in kept
    }
    if len(kept) >= PRESSES:  # only when this press was kept: a replaced one leaves fewer
      ids = [p.press_id for p in kept]
      disagree = {ids[i] for i in disagreeing([[agreement[i].get(j, 0) for j in ids] for i in ids], bars)}
      flagged: list[OtherPrint] = []
      similar: list[tuple[float, OtherPrint]] = []
      if not disagree:
        for ref in self._others:
          prints = {p.press_id: p.vs_prints.get(ref.print_id, ()) for p in kept}
          scans = {p.press_id: p.vs_scans[ref.print_id] for p in kept if ref.print_id in p.vs_scans}
          if not any(x >= bars.resemblance_bar for x in (*scans.values(), *(x for row in prints.values() for x in row))):
            continue
          if (other := self._known.get(ref.print_id)) is None:  # the matcher attaches every print at the bar
            LOGGER.warning("Registration: print %s is resembled but none of its templates arrived; not judged", ref.print_id)
            continue
          flag, counting = counting_pairs(other, self._failing[ref.print_id], prints, scans, bars.resemblance_bar)
          if flag:
            flagged.append(other)
          if not counting:
            continue
          if len(new := set(counting)) == 1:
            disagree.add(new.pop())  # case A: the message for a press whose own checks pass
          elif len(new) < len(kept) and (
            strays := [
              i for i in new if sum(a >= bars.agreement_bar for j, a in agreement[i].items() if j not in new) < bars.agreement_needed
            ]
          ):
            disagree.update(strays)  # the registrant's own stray presses
          else:
            similar.append((max(counting.values()), other))
      chosen = tuple(ids)
      if disagree:
        # Lowest agreement: the best score, then the next best (two strays agreeing only with each other tie on the best);
        # a tie goes to the earlier press.
        worst = min((i for i in chosen if i in disagree), key=lambda i: sorted(agreement[i].values(), reverse=True))
        self._replaced += 1
        self._kept = [p for p in kept if p.press_id != worst]
        verdict, outcome = NextPress(Failure.DISAGREES), f"replacing press {worst}: {Failure.DISAGREES}"
      elif similar:
        similar.sort(key=lambda pair: pair[0], reverse=True)  # stable: equal scores keep the gallery's order
        other, *rest = (o for _, o in similar)
        verdict, outcome = TooSimilar(other, chosen, tuple(flagged), tuple(rest)), f"too similar to print {other.print_id}"
      else:
        verdict, outcome = Done(chosen, tuple(flagged)), "done"
      if flagged:
        outcome += f"; re-register {', '.join(str(p.print_id) for p in flagged)}"
    others = {o.print_id for o in self._others}
    best_print = max((x for pid in others for x in press.vs_prints.get(pid, ())), default=None)
    best_scan = max((press.vs_scans[pid] for pid in others if pid in press.vs_scans), default=None)
    best_own = max(
      (q.vs_session.get(press.press_id, press.vs_session.get(q.press_id, 0)) for q in kept if q is not press), default=None
    )
    own_text, print_text, scan_text = (None if x is None else f"{x:.1f}" for x in (best_own, best_print, best_scan))
    LOGGER.info(
      "Registration press %d: %d detail points, %.0f px off centre, best own %s, best other print %s, best other scan %s; %s",
      press.press_id,
      press.detail_points,
      press.off_centre,
      own_text,
      print_text,
      scan_text,
      outcome,
    )
    return verdict
