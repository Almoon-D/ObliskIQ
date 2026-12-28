"""Second read-only reading of the bot's store: the rows behind what the first one raised.

    python3 read_store_2.py <path to obliskiq.db> > store-details.txt

Standard library only. It opens the file read-only, writes nothing, prints no account id,
balance, quantity held or key.
"""
import re, sqlite3, sys

SECRET = re.compile(r"(?i)((?:api_?key|token|key|secret|password)[\"']?\s*[=:]\s*)[^&\s\"',|]+|\b[DU]U?\d{6,8}\b")
c = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
c.execute("PRAGMA query_only = 1")


def rows(sql, *p):
    try:
        return c.execute(sql, p).fetchall()
    except sqlite3.Error as e:
        return [("ERR", str(e))]


def show(title, sql, *p, limit=40, width=400):
    print(f"\n## {title}")
    found = rows(sql, *p)
    for r in found[:limit]:
        print(SECRET.sub("***", "|".join("" if v is None else str(v)[:width] for v in r)))
    if len(found) > limit:
        print(f"... {len(found) - limit} more")


print("## moves over 15 % in one session, broad indices and funds: symbol date previous close, close, volume, move")
for conid, sym, exch, kind in rows("SELECT conid,symbol,listing_exchange,asset_class FROM instruments WHERE superseded_at IS NULL ORDER BY symbol"):
    if kind not in ("etf", "index", "etc", "ETF", "INDEX", "ETC"):
        continue
    b = rows("SELECT session_date,close,volume,open,high,low FROM bars WHERE conid=? ORDER BY session_date", conid)
    for x, y in zip(b, b[1:]):
        if x[1] and abs(y[1] / x[1] - 1) > 0.15:
            print(sym, exch, x[0], y[0], x[1], y[1], y[2], f"{y[1] / x[1] - 1:+.3f}", "ohl", y[3], y[4], y[5])

for sym in ("091170", "117680", "117700", "K200"):
    show(f"{sym}: bars from 2026-01-08 to 2026-02-06", "SELECT b.session_date,b.open,b.high,b.low,b.close,b.volume,b.source FROM bars b JOIN instruments i ON i.conid=b.conid AND i.superseded_at IS NULL WHERE i.symbol=? AND b.session_date BETWEEN '2026-01-08' AND '2026-02-06' ORDER BY 1", sym)
show("K200: bars from 2026-07-24 to 2026-08-07", "SELECT b.session_date,b.open,b.high,b.low,b.close,b.volume FROM bars b JOIN instruments i ON i.conid=b.conid AND i.superseded_at IS NULL WHERE i.symbol='K200' AND b.session_date BETWEEN '2026-07-24' AND '2026-08-07' ORDER BY 1")

show("Shanghai collections: every step", "SELECT r.session_date,r.status,s.collector,s.status,s.detail,r.detail FROM runs r LEFT JOIN run_steps s ON s.run_id=r.run_id WHERE r.command='collect:XSHG' ORDER BY r.started_at DESC, s.step_index", limit=30)
show("510300: bars held", "SELECT COUNT(*),MIN(b.session_date),MAX(b.session_date) FROM bars b JOIN instruments i ON i.conid=b.conid WHERE i.symbol='510300'")
show("prediction markets: errors", "SELECT s.collector,s.status,substr(s.started_at,1,16),s.detail FROM run_steps s WHERE s.collector IN ('kalshi','polymarket') AND s.status='error' ORDER BY s.started_at DESC", limit=8)
show("GDELT: every run", "SELECT s.status,substr(s.started_at,1,16),s.detail FROM run_steps s WHERE s.collector='gdelt' ORDER BY s.started_at DESC", limit=8, width=250)
show("census, surface, solve and the other compute steps of the newest session", "SELECT s.collector,s.status,s.rows_written,s.detail FROM run_steps s JOIN runs r ON r.run_id=s.run_id WHERE r.command='compute' AND r.status<>'skipped' AND r.session_date=(SELECT MAX(session_date) FROM runs WHERE command='compute' AND status<>'skipped') ORDER BY s.step_index", width=1500)
show("curves: errors", "SELECT substr(s.started_at,1,16),s.detail FROM run_steps s WHERE s.collector='curves' AND s.status='error' ORDER BY s.started_at DESC", limit=8)
show("snapshots, universe and backfill errors: distinct reasons", "SELECT s.collector,COUNT(*),MAX(substr(s.started_at,1,10)),substr(s.detail,1,300) FROM run_steps s WHERE s.collector IN ('snapshots','universe','backfill') AND s.status IN ('error','partial') GROUP BY s.collector,substr(s.detail,1,300) ORDER BY 1,3 DESC", limit=40)
show("ideas not closed: symbol, state, dates, newest bar held", "SELECT t.symbol,t.source,t.state,substr(t.created_at,1,10),t.enter_by,t.horizon,(SELECT MAX(session_date) FROM bars b WHERE b.conid=t.conid) FROM theses t WHERE t.state IN ('candidate','active','approved','open') ORDER BY t.created_at")
show("SYY: ideas", "SELECT state,exit_reason,substr(created_at,1,10),enter_by,substr(closed_at,1,10) FROM theses WHERE symbol='SYY'")
show("analyst: runs by session", "SELECT r.session_date,r.status,substr(r.started_at,1,16),substr(r.finished_at,1,16) FROM runs r WHERE r.command='analyst' ORDER BY 1 DESC")
show("analyst: failed calls", "SELECT as_of,segment,kind,status,attempts,substr(error,1,200),COUNT(*) FROM analyst_calls WHERE status<>'ok' GROUP BY 1,2,3,4,5,6 ORDER BY 1 DESC", limit=30)
show("extraction: failures", "SELECT substr(produced_at,1,10),model_id,substr(error,1,160),COUNT(*) FROM event_extractions WHERE status<>'ok' GROUP BY 1,2,3 ORDER BY 1 DESC", limit=20)
show("measurement cells of Korea, newest session", "SELECT * FROM measurements WHERE as_of=(SELECT MAX(as_of) FROM measurements) AND entity_id LIKE '%korea%' LIMIT 40", width=120)
