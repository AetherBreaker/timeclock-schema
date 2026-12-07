-- timeclock-schema 0032: the two fingerprint_changes actions the SourceAFIS switchover adds (design 2026-12-07): `rebuild`
-- (the backend replaced a print's SourceAFIS version) and `undo` (the owner reverted one). Alone in its file because a new
-- enum value can't be used in the transaction that adds it, and 0033's CHECK uses both.
ALTER TYPE fingerprint_change_action ADD VALUE 'rebuild';
ALTER TYPE fingerprint_change_action ADD VALUE 'undo';
