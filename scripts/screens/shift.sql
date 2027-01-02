-- `make screens`: move the copied usage forward so its last point is now, so Today has live
-- figures. Runs only in the throwaway stack's database (scripts/screens/run.sh); rows cross
-- chunk boundaries, so they are taken out and put back rather than updated in place.
-- The database lies in memory, so each step commits by itself and frees what it is done with: at
-- most two copies of the rows stand at once.
-- The gap runs from the newest copied row of either table (an event can be newer than the last
-- metric point, or the only row), and is zero when nothing was copied.
SELECT coalesce(now() - greatest(
  (SELECT max(time) FROM claude_metric WHERE time > now() - make_interval(days => :days + 1)),
  (SELECT max(time) FROM claude_event WHERE time > now() - make_interval(days => :days + 1))
), interval '0') AS gap \gset
CREATE TEMP TABLE m AS SELECT * FROM claude_metric WHERE time > now() - make_interval(days => :days + 1);
TRUNCATE claude_metric;
UPDATE m SET time = time + :'gap'::interval;
INSERT INTO claude_metric OVERRIDING SYSTEM VALUE SELECT * FROM m;
DROP TABLE m;
CREATE TEMP TABLE e AS SELECT * FROM claude_event WHERE time > now() - make_interval(days => :days + 1);
TRUNCATE claude_event;
UPDATE e SET time = time + :'gap'::interval;
INSERT INTO claude_event OVERRIDING SYSTEM VALUE SELECT * FROM e;
DROP TABLE e;
CALL refresh_continuous_aggregate('claude_event_daily', now() - make_interval(days => :days + 2), now() + interval '1 day');
