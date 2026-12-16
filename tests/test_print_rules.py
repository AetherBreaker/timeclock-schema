# Standard library imports
import logging
import math
from uuid import UUID, uuid4

# Third party imports
import pytest

# First party imports
from timeclock_schema.enums import Finger
from timeclock_schema.models import Settings
from timeclock_schema.print_rules import (
  PRESSES,
  Bars,
  Done,
  Failure,
  NextPress,
  OtherPrint,
  OtherRef,
  Press,
  Session,
  TooSimilar,
  counting_pairs,
  disagreeing,
  failing,
  off_centre,
  press_failure,
)

S = Settings()
B = Bars.bozorth3(S)
GOOD = 100  # an agreement score far above the bar
LOW = B.agreement_bar - 1
SIMILAR = B.resemblance_bar
ODD = 2  # the press a test makes fail
FAR = B.centre_tolerance + 1.0  # an offset past the centring tolerance
HALF_DIAGONAL = 5.0  # both off_centre cases below are 5 from the centre

type Shape = tuple[int, float]
"""A press's (detail points, offset from centre)."""


def shape(n: int = 40, off: float = 0.0) -> Shape:
  return n, off


KNOWN: dict[UUID, OtherPrint] = {}  # every print `other` made, so a press can carry the ones it resembles


def press(
  press_id: int,
  *,
  measured: Shape | None = None,
  vs_session: dict[int, float] | None = None,
  vs_prints: dict[UUID, tuple[float, ...]] | None = None,
  vs_scans: dict[UUID, float] | None = None,
  resembled: dict[UUID, OtherPrint] | None = None,
) -> Press[bytes]:
  """A press agreeing with every earlier one unless `vs_session` says otherwise.

  Unless `resembled` is given, it carries every print `other` made that it scores the resemblance bar against, by a print
  or a scan, as the matcher's threads attach them.
  """
  vs_prints, vs_scans = vs_prints or {}, vs_scans or {}
  if resembled is None:
    resembled = {
      pid: KNOWN[pid]
      for pid in vs_prints.keys() | vs_scans.keys()
      if pid in KNOWN and max(*vs_prints.get(pid, (0,)), vs_scans.get(pid, 0)) >= SIMILAR
    }
  detail_points, offset = measured or shape()
  return Press(
    press_id=press_id,
    detail_points=detail_points,
    off_centre=offset,
    vs_session=dict.fromkeys(range(press_id), GOOD) | (vs_session or {}),
    vs_prints=vs_prints,
    vs_scans=vs_scans,
    resembled=resembled,
    payload=b"probe-secret",
  )


def other(failing: frozenset[int] = frozenset()) -> OtherPrint:
  """Another person's 5-template print; templates in `failing` agree with none of the others."""
  agreement = tuple(tuple(-1 if i == j else LOW if failing & {i, j} else GOOD for j in range(PRESSES)) for i in range(PRESSES))
  made = OtherPrint(uuid4(), 99, Finger.RIGHT_INDEX, (shape(),) * PRESSES, agreement)
  KNOWN[made.print_id] = made
  return made


def start(*others: OtherPrint) -> Session[bytes]:
  """A session over `others`' identities alone, in this order, as `RegisterGallery` gives them."""
  return Session(tuple(OtherRef(o.print_id, o.employee_id, o.finger) for o in others), B)


def run(session: Session[bytes], presses: list[Press[bytes]]) -> list[NextPress | TooSimilar | Done]:
  return [session.add(p) for p in presses]


def test_first_five_unjudged():
  assert run(start(), [press(i) for i in range(PRESSES - 1)]) == [NextPress(None)] * (PRESSES - 1)


def test_clean_set_done():
  x = other()
  low = {x.print_id: (SIMILAR - 1,) * PRESSES}
  assert run(start(x), [press(i, vs_prints=low) for i in range(PRESSES)])[-1] == Done(chosen=(0, 1, 2, 3, 4), flagged=())


@pytest.mark.parametrize(
  ("measured", "failure"),
  [
    (shape(B.min_detail_points - 1), Failure.TOO_FEW),
    (shape(B.max_detail_points + 1), Failure.TOO_MANY),
    (shape(off=FAR), Failure.OFF_CENTRE),
  ],
)
def test_failing_press_replaced_at_once(measured: Shape, failure: Failure):
  # Its own checks need no other press: the count rises and its advice shows before five are in (owner, 2026-11-17).
  session = start()
  presses = [press(i, measured=measured if i == ODD else None) for i in range(PRESSES)]
  assert run(session, presses) == [NextPress(None)] * ODD + [NextPress(failure)] + [NextPress(None)] * (PRESSES - ODD - 1)
  assert (session.replaced, [p.press_id for p in session.kept]) == (1, [0, 1, 3, 4])
  assert session.add(press(5)) == Done(chosen=(0, 1, 3, 4, 5), flagged=())


def test_a_first_press_failing_is_replaced_before_any_other():
  session = start()
  assert session.add(press(0, measured=shape(off=FAR))) == NextPress(Failure.OFF_CENTRE)
  assert (session.replaced, session.kept) == (1, ())


def test_disagreeing_press_replaced():
  session = start()
  presses = [press(i) for i in range(4)] + [press(4, vs_session=dict.fromkeys(range(4), LOW))]
  assert run(session, presses)[-1] == NextPress(Failure.DISAGREES)
  assert session.add(press(5, vs_session={4: LOW})) == Done(chosen=(0, 1, 2, 3, 5), flagged=())


def test_edge_touch_is_off_centre_before_short_of_detail():
  edge = shape(B.min_detail_points - 1, FAR)
  presses = [press(i, measured=edge if i == ODD else None) for i in range(PRESSES)]
  assert run(start(), presses)[ODD] == NextPress(Failure.OFF_CENTRE)


def test_own_check_failures_go_at_once_disagreement_at_five():
  # 1 and 2 fail their own checks and go as they come; 3 agrees with none of the others, which only five kept can show.
  session = start()
  presses = [
    press(0),
    press(1, measured=shape(B.min_detail_points - 1)),
    press(2, measured=shape(off=FAR)),
    press(3, vs_session=dict.fromkeys(range(3), LOW)),
    press(4, vs_session={3: LOW}),
    press(5, vs_session={3: LOW}),
    press(6, vs_session={3: LOW}),
  ]
  assert run(session, presses) == [
    NextPress(None),
    NextPress(Failure.TOO_FEW),
    NextPress(Failure.OFF_CENTRE),
    NextPress(None),
    NextPress(None),
    NextPress(None),
    NextPress(Failure.DISAGREES),
  ]
  assert session.add(press(7, vs_session={3: LOW})) == Done(chosen=(0, 4, 5, 6, 7), flagged=())


def test_press_check_failures_never_give_up():
  free = [
    (shape(B.min_detail_points - 1), Failure.TOO_FEW),
    (shape(off=FAR), Failure.OFF_CENTRE),
    (shape(B.max_detail_points + 1), Failure.TOO_MANY),
  ]
  n = len(free) * 4
  session = start()
  run(session, [press(i) for i in range(PRESSES - 1)])
  verdicts = run(session, [press(PRESSES - 1 + k, measured=free[k % len(free)][0]) for k in range(n)])
  assert verdicts == [NextPress(free[k % len(free)][1]) for k in range(n)]
  assert session.add(press(PRESSES - 1 + n)) == Done(chosen=(0, 1, 2, 3, PRESSES - 1 + n), flagged=())
  assert session.replaced == n


def test_disagreeing_presses_never_end_the_registration():
  # No cap on rescans (owner, 2026-11-17): a registration ends on a passing set, the press timeout or Cancel.
  n = 20
  session = start()
  run(session, [press(i) for i in range(PRESSES - 1)])
  strays = [press(i, vs_session=dict.fromkeys(range(i), LOW)) for i in range(PRESSES - 1, PRESSES - 1 + n)]
  assert run(session, strays) == [NextPress(Failure.DISAGREES)] * n
  last = PRESSES - 1 + n
  assert session.add(press(last)) == Done(chosen=(0, 1, 2, 3, last), flagged=())
  assert session.replaced == n


def test_best_presses_ranked_by_agreement_alone():
  # 0-2 agree with each other; 3 is off centre but agrees with them; 4 and 6 agree with nothing, 6 the lower.
  session = start()
  run(
    session,
    [
      press(0),
      press(1),
      press(2),
      press(3, measured=shape(off=FAR)),
      press(4, vs_session=dict.fromkeys(range(4), LOW)),
      press(5, vs_session={4: LOW}),
      press(6, vs_session=dict.fromkeys(range(6), LOW) | {0: LOW - 10}),
    ],
  )
  assert tuple(p.press_id for p in session.best()) == (0, 1, 2, 3, 5)


def test_resembled_lists_every_print_some_press_resembles():
  x, y, z = uuid4(), uuid4(), uuid4()
  session = start()
  run(session, [press(0, vs_prints={x: (0, SIMILAR), y: (SIMILAR - 1,) * PRESSES}), press(1, vs_prints={z: (SIMILAR,)})])
  assert session.resembled == {x, z}


def test_single_press_resemblance_is_a():
  x = other()
  session = start(x)
  presses = [press(i, vs_prints={x.print_id: (SIMILAR, 0, 0, 0, 0)} if i == ODD else None) for i in range(PRESSES)]
  assert run(session, presses)[-1] == NextPress(Failure.DISAGREES)
  assert session.add(press(5)) == Done(chosen=(0, 1, 3, 4, 5), flagged=())


def test_stray_press_elsewhere_is_b_not_a():
  x = other(failing=frozenset({3}))
  on_stray = {x.print_id: (0, 0, 0, SIMILAR, 0)}
  presses = [press(i, vs_prints=on_stray if i in {2, 4} else None) for i in range(PRESSES)]
  assert run(start(x), presses)[-1] == Done(chosen=(0, 1, 2, 3, 4), flagged=(x,))


def test_whole_finger_resembles_is_c():
  # 0 and 1 resemble them and agree with 2-4, which don't: the finger as a whole resembles them.
  x = other()
  on_x = {x.print_id: (0, 0, SIMILAR, 0, SIMILAR)}
  presses = [press(i, vs_prints=on_x if i in {0, 1} else None) for i in range(PRESSES)]
  assert run(start(x), presses)[-1] == TooSimilar(other=x, chosen=(0, 1, 2, 3, 4), flagged=(), also_similar=())


@pytest.mark.parametrize(
  "like_x",
  [{0: (SIMILAR, 0, 0, 0, 0), 1: (SIMILAR, 0, 0, 0, 0)}, {0: (SIMILAR, SIMILAR, 0, 0, 0), 1: (0, 0, SIMILAR, 0, SIMILAR)}],
  ids=["one of their presses", "several of their presses"],
)
def test_own_stray_presses_behind_a_resemblance_are_replaced(like_x: dict[int, tuple[int, ...]]):
  # 0 and 1 resemble them and agree with each other, but not with 2-4: the registrant's own stray presses, not C. The
  # one agreeing less goes first.
  x = other()
  stray = {0: LOW, 1: LOW - 10}
  presses = [
    press(i, vs_session=None if i in like_x else stray, vs_prints={x.print_id: like_x[i]} if i in like_x else None)
    for i in range(PRESSES)
  ]
  session = start(x)
  assert run(session, presses)[-1] == NextPress(Failure.DISAGREES)
  assert [p.press_id for p in session.kept] == [0, 2, 3, 4]


def test_every_press_resembling_is_c():
  # No kept press stands apart from the resemblance to judge the others against.
  x = other()
  presses = [press(i, vs_prints={x.print_id: (SIMILAR, 0, 0, 0, 0)}) for i in range(PRESSES)]
  assert run(start(x), presses)[-1] == TooSimilar(other=x, chosen=(0, 1, 2, 3, 4), flagged=(), also_similar=())


def test_too_similar_keeps_flags():
  x, careless = other(), other(failing=frozenset({0, 1, 2}))
  on_both = {x.print_id: (SIMILAR, SIMILAR, 0, 0, 0), careless.print_id: (SIMILAR,) * PRESSES}
  presses = [press(i, vs_prints=on_both if i in {0, 1} else None) for i in range(PRESSES)]
  assert run(start(x, careless), presses)[-1] == TooSimilar(other=x, chosen=(0, 1, 2, 3, 4), flagged=(careless,), also_similar=())


def test_too_similar_carries_every_resembled_print():
  # The registrant's finger may later be identified as any print it resembles, so the verdict carries each.
  x, y, z, careless = other(), other(), other(), other(failing=frozenset({0, 1, 2}))
  on_all = {
    x.print_id: (SIMILAR, SIMILAR, 0, 0, 0),
    y.print_id: (SIMILAR + 2, 0, 0, 0, 0),
    z.print_id: (0, SIMILAR + 1, 0, 0, 0),
    careless.print_id: (SIMILAR,) * PRESSES,
  }
  presses = [press(i, vs_prints=on_all if i in {0, 1} else None) for i in range(PRESSES)]
  assert run(start(x, y, z, careless), presses)[-1] == TooSimilar(
    other=y, chosen=(0, 1, 2, 3, 4), flagged=(careless,), also_similar=(z, x)
  )


def test_stray_pairs_left_out_of_c():
  # One new press on their stray press, two on healthy ones: C from the healthy pairs, and the print isn't flagged too.
  x = other(failing=frozenset({3}))
  on_x = {0: (0, 0, 0, SIMILAR, 0), 1: (SIMILAR, 0, 0, 0, 0), 2: (0, SIMILAR, 0, 0, 0)}
  presses = [press(i, vs_prints={x.print_id: on_x[i]} if i in on_x else None) for i in range(PRESSES)]
  assert run(start(x), presses)[-1] == TooSimilar(other=x, chosen=(0, 1, 2, 3, 4), flagged=(), also_similar=())


def test_stray_pairs_left_out_of_a():
  # Two new presses on their stray press, one on a healthy one: that one alone resembles them (A); the stray pairs
  # never count against the registrant, so once it's replaced the print is flagged (B).
  x = other(failing=frozenset({3}))
  on_stray, on_healthy = {x.print_id: (0, 0, 0, SIMILAR, 0)}, {x.print_id: (SIMILAR, 0, 0, 0, 0)}
  session = start(x)
  presses = [press(i, vs_prints=on_stray if i in {0, 1} else on_healthy if i == ODD else None) for i in range(PRESSES)]
  assert run(session, presses)[-1] == NextPress(Failure.DISAGREES)
  assert [p.press_id for p in session.kept] == [0, 1, 3, 4]
  assert session.add(press(5)) == Done(chosen=(0, 1, 3, 4, 5), flagged=(x,))


def test_stray_resemblance_through_a_replacement_is_b():
  # Review Focus 1: a press like their stray press, then, after another press is replaced, its replacement like it too.
  x = other(failing=frozenset({3}))
  on_stray = {x.print_id: (0, 0, 0, SIMILAR, 0)}
  light = shape(B.min_detail_points - 1)
  session = start(x)
  presses = [press(i, measured=light if i == PRESSES - 1 else None, vs_prints=on_stray if i == ODD else None) for i in range(PRESSES)]
  assert run(session, presses)[-1] == NextPress(Failure.TOO_FEW)
  assert session.add(press(5, vs_prints=on_stray)) == Done(chosen=(0, 1, 2, 3, 5), flagged=(x,))


def test_careless_other_print_is_b():
  x = other(failing=frozenset({0, 1, 2}))
  on_x = {x.print_id: (0, 0, SIMILAR, 0, SIMILAR)}
  presses = [press(i, vs_prints=on_x if i in {0, 1} else None) for i in range(PRESSES)]
  assert run(start(x), presses)[-1] == Done(chosen=(0, 1, 2, 3, 4), flagged=(x,))


def test_own_prints_excluded():
  # The caller leaves the registrant's prints out of `others`; scores against them are ignored.
  own = uuid4()
  presses = [press(i, vs_prints={own: (GOOD,) * PRESSES}) for i in range(PRESSES)]
  assert run(start(other()), presses)[-1] == Done(chosen=(0, 1, 2, 3, 4), flagged=())


def test_no_gallery():
  session = start()
  presses = [press(i, measured=shape(off=FAR) if i == 0 else None) for i in range(PRESSES)]
  assert run(session, presses) == [NextPress(Failure.OFF_CENTRE)] + [NextPress(None)] * (PRESSES - 1)
  assert session.add(press(5)) == Done(chosen=(1, 2, 3, 4, 5), flagged=())


def test_session_follows_its_bars():
  presses = [press(i) for i in range(PRESSES)]
  assert run(Session((), Bars.bozorth3(Settings(registration_agreement_bar=GOOD + 1))), presses)[-1] == NextPress(Failure.DISAGREES)
  assert run(Session((), Bars.bozorth3(Settings(registration_min_detail_points=41))), presses)[-1] == NextPress(Failure.TOO_FEW)
  loose = Bars.bozorth3(Settings(registration_agreement_needed=0, registration_agreement_bar=GOOD + 1))
  assert run(Session((), loose), presses)[-1] == Done(chosen=(0, 1, 2, 3, 4), flagged=())


def test_kept_follows_replacements():
  session = start()
  run(session, [press(i, measured=shape(off=FAR) if i == 1 else None) for i in range(PRESSES)])
  assert [p.press_id for p in session.kept] == [0, 2, 3, 4]


def test_reprs_hide_biometrics():
  # R15: a press's payload is biometric, like a probe.
  assert "probe-secret" not in repr(press(0))


def test_logs_each_press(caplog: pytest.LogCaptureFixture):
  with caplog.at_level(logging.INFO, logger="timeclock_schema.print_rules"):
    run(start(), [press(i) for i in range(PRESSES)])
  assert len(caplog.records) == PRESSES
  assert "40 detail points" in caplog.records[0].getMessage()
  assert "done" in caplog.records[-1].getMessage()
  assert "probe-secret" not in caplog.text


def test_session_needs_no_other_prints_up_front():
  # Only identities up front: five agreeing presses that resemble nobody pass without any other print's templates.
  refs = tuple(OtherRef(uuid4(), 99, Finger.RIGHT_INDEX) for _ in range(3))
  presses = [press(i, vs_prints={r.print_id: (SIMILAR - 1,) * PRESSES for r in refs}) for i in range(PRESSES)]
  assert run(Session(refs, B), presses)[-1] == Done(chosen=(0, 1, 2, 3, 4), flagged=())


def test_a_resembled_prints_failing_templates_come_from_the_press():
  # Case B from the print the presses brought: its stray template 3 is all they resemble.
  x = other(failing=frozenset({3}))
  on_stray = {x.print_id: (0, 0, 0, SIMILAR, 0)}
  presses = [press(i, vs_prints=on_stray if i in {2, 4} else None) for i in range(PRESSES)]
  assert presses[2].resembled == {x.print_id: x}
  assert run(start(x), presses)[-1] == Done(chosen=(0, 1, 2, 3, 4), flagged=(x,))


def test_a_print_first_resembled_by_a_replaced_press_is_still_known():
  # Press 2 brings x and is replaced (off centre); press 5 resembles x too but brings nothing: x is already known.
  x = other()
  on_x = {x.print_id: (SIMILAR, 0, 0, 0, 0)}
  off = shape(off=FAR)
  presses = [press(i, measured=off if i == ODD else None, vs_prints=on_x if i == ODD else None) for i in range(PRESSES)]
  s = start(x)
  assert run(s, presses)[ODD] == NextPress(Failure.OFF_CENTRE)
  assert s.add(press(5, vs_prints=on_x, resembled={})) == NextPress(Failure.DISAGREES)


# The shared rules' own pieces


def test_bars_from_settings():
  assert Bars.bozorth3(Settings()) == Bars(100, 20, 120, 41, 1, 40)
  assert Bars.sourceafis(Settings()) == Bars(80, 15, 80, 40.0, 1, 35.0)


def test_off_centre_is_the_centroids_distance():
  assert off_centre([(0, 0), (10, 0)], 10, 10) == HALF_DIAGONAL
  assert off_centre([(3, 4, 99)], 0, 0) == HALF_DIAGONAL
  assert math.isnan(off_centre([], 10, 10))


def test_press_failure_order():
  assert press_failure(0, math.nan, B) == Failure.TOO_FEW
  assert press_failure(B.min_detail_points - 1, FAR, B) == Failure.OFF_CENTRE
  assert press_failure(B.max_detail_points + 1, 0.0, B) == Failure.TOO_MANY
  assert press_failure(40, 0.0, B) is None


def test_disagreeing_ignores_the_diagonal():
  # The diagonal scores far above the bar yet counts for nothing; row 2 agrees with nobody.
  matrix = [[GOOD, GOOD, LOW], [GOOD, GOOD, LOW], [LOW, LOW, GOOD]]
  assert disagreeing(matrix, B) == {2}


def test_counting_pairs_on_passing_templates():
  x = other(failing=frozenset({3}))
  prints = {"on passing": (SIMILAR + 5, 0, 0, 0, 0), "on stray": (0, 0, 0, SIMILAR, 0), "both": (0, SIMILAR, 0, SIMILAR + 2, 0)}
  flag, counting = counting_pairs(x, frozenset({3}), prints, {}, SIMILAR)
  assert (flag, counting) == (False, {"on passing": SIMILAR + 5, "both": SIMILAR})


def test_counting_pairs_mostly_failing_flags_and_counts_no_print_pair():
  x = other(failing=frozenset({0, 1, 2}))
  assert counting_pairs(x, frozenset({0, 1, 2}), {"a": (0, 0, 0, 0, SIMILAR)}, {}, SIMILAR) == (True, {})


def test_counting_pairs_only_on_failing_templates_flags():
  x = other(failing=frozenset({3}))
  assert counting_pairs(x, frozenset({3}), {"a": (0, 0, 0, SIMILAR, 0), "b": (0,) * 5}, {}, SIMILAR) == (True, {})


def test_scan_pairs_count_and_never_flag():
  x = other(failing=frozenset({0, 1, 2}))
  scans = {"a": SIMILAR + 5.0, "b": SIMILAR - 1.0}
  assert counting_pairs(x, frozenset({0, 1, 2}), {"a": (0,) * 5, "b": (0,) * 5}, scans, SIMILAR) == (False, {"a": SIMILAR + 5.0})
  # With print pairs on a failing template too, the print flags but the scan pair still counts, at its own score.
  assert counting_pairs(x, frozenset({0, 1, 2}), {"a": (SIMILAR,) * 5}, scans, SIMILAR) == (True, {"a": SIMILAR + 5.0})


def test_scan_pair_alone_is_case_a():
  x = other()
  session = start(x)
  presses = [press(i, vs_scans={x.print_id: SIMILAR + 1.0} if i == ODD else None) for i in range(PRESSES)]
  assert run(session, presses)[-1] == NextPress(Failure.DISAGREES)
  assert [p.press_id for p in session.kept] == [0, 1, 3, 4]


def test_scan_pairs_on_every_press_is_case_c():
  x = other()
  presses = [press(i, vs_scans={x.print_id: SIMILAR + 1.0}) for i in range(PRESSES)]
  assert run(start(x), presses)[-1] == TooSimilar(other=x, chosen=(0, 1, 2, 3, 4), flagged=(), also_similar=())


def test_scan_resemblance_never_flags():
  # The other finger's templates mostly fail, but two presses' scan pairs alone flag nothing: they count, and make C.
  x = other(failing=frozenset({0, 1, 2}))
  presses = [press(i, vs_scans={x.print_id: SIMILAR} if i in {0, 1} else None) for i in range(PRESSES)]
  assert run(start(x), presses)[-1] == TooSimilar(other=x, chosen=(0, 1, 2, 3, 4), flagged=(), also_similar=())


def test_flagged_finger_still_judged_on_its_scans():
  x = other(failing=frozenset({0, 1, 2}))
  presses = [
    press(i, vs_prints={x.print_id: (0, 0, SIMILAR, 0, SIMILAR)} if i in {0, 1} else None, vs_scans={x.print_id: SIMILAR})
    for i in range(PRESSES)
  ]
  assert run(start(x), presses)[-1] == TooSimilar(other=x, chosen=(0, 1, 2, 3, 4), flagged=(x,), also_similar=())


def test_resembled_includes_scan_only_fingers():
  x, y = uuid4(), uuid4()
  session = start()
  run(session, [press(0, vs_scans={x: SIMILAR, y: SIMILAR - 1.0})])
  assert session.resembled == {x}


def test_too_similar_ranks_by_highest_counting_score():
  # y is resembled by scans scoring above x's print scores, so it ranks first.
  x, y = other(), other()
  presses = [
    press(i, vs_prints={x.print_id: (SIMILAR + 2,) + (0,) * 4}, vs_scans={y.print_id: SIMILAR + 10.0}) if i in {0, 1} else press(i)
    for i in range(PRESSES)
  ]
  assert run(start(x, y), presses)[-1] == TooSimilar(other=y, chosen=(0, 1, 2, 3, 4), flagged=(), also_similar=(x,))


def test_log_line_names_best_print_and_scan(caplog: pytest.LogCaptureFixture):
  x = other()
  with caplog.at_level(logging.INFO, logger="timeclock_schema.print_rules"):
    start(x).add(press(0, vs_prints={x.print_id: (12.34, 3.0)}, vs_scans={x.print_id: 30.0}))
  assert "best other print 12.3, best other scan 30.0" in caplog.records[0].getMessage()
  caplog.clear()
  with caplog.at_level(logging.INFO, logger="timeclock_schema.print_rules"):
    start(x).add(press(0))
  assert "best own None, best other print None, best other scan None" in caplog.records[0].getMessage()


def test_empty_press_is_too_few_even_with_no_minimum():
  none_needed = Bars.bozorth3(Settings(registration_min_detail_points=0))
  assert press_failure(0, math.nan, none_needed) == Failure.TOO_FEW
  empty = OtherPrint(
    uuid4(), 99, Finger.RIGHT_INDEX, ((0, math.nan), shape(), shape()), ((-1, GOOD, GOOD), (GOOD, -1, GOOD), (GOOD, GOOD, -1))
  )
  assert failing(empty, none_needed) == {0}
