"""Read-only reading of the bot's store for the data audit. Standard library only.

    python3 read_store.py <path to obliskiq.db> > store-reading.txt

It opens the file read-only, writes nothing, prints no account id, balance, position or key.
"""
import datetime as dt, os, re, sqlite3, sys

SECRET = re.compile(r"(?i)((?:api_?key|token|key|secret|password)[\"']?\s*[=:]\s*)[^&\s\"',|]+|\b[DU]U?\d{6,8}\b")

path = sys.argv[1]
c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
c.execute("PRAGMA query_only = 1")
today = dt.date.today()

def rows(sql, *p):
    try:
        return c.execute(sql, p).fetchall()
    except sqlite3.Error as e:
        return [("ERR", str(e))]

def show(title, sql, *p, limit=60):
    print(f"\n## {title}")
    found = rows(sql, *p)
    for r in found[:limit]:
        print(SECRET.sub("***", "|".join("" if v is None else str(v)[:160] for v in r)))
    if len(found) > limit:
        print(f"... {len(found) - limit} more")

print("# store", os.path.getsize(path), "bytes; read", dt.datetime.now(dt.UTC).isoformat(timespec="seconds"))
show("journal, page size, pages, free pages", "SELECT (SELECT * FROM pragma_journal_mode), (SELECT * FROM pragma_page_size), (SELECT * FROM pragma_page_count), (SELECT * FROM pragma_freelist_count)")
print("\n## rows per table")
for (t,) in rows("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"):
    print(t, rows(f'SELECT COUNT(*) FROM "{t}"')[0][0])
show("size per table (MB)", "SELECT name, ROUND(SUM(pgsize)/1e6,1) m FROM dbstat GROUP BY name ORDER BY m DESC LIMIT 25")

show("source health", "SELECT source,last_attempt_at,last_success_at,last_status,last_rows,consecutive_failures,detail FROM source_health ORDER BY source")
show("runs since 25 Nov by command and status", "SELECT command,status,COUNT(*),MIN(session_date),MAX(session_date) FROM runs WHERE session_date>='2026-11-25' GROUP BY command,status ORDER BY command,status", limit=200)
show("missed jobs by session", "SELECT session_date,COUNT(*) FROM runs WHERE detail LIKE '%minutes late%' GROUP BY session_date")
show("days with any run", "SELECT substr(started_at,1,10) d,COUNT(*),MIN(substr(started_at,12,5)),MAX(substr(started_at,12,5)) FROM runs GROUP BY d ORDER BY d DESC", limit=40)
show("failed collection steps", "SELECT s.collector,s.status,COUNT(*),MAX(s.started_at),MAX(substr(s.detail,1,150)) FROM run_steps s JOIN runs r ON r.run_id=s.run_id WHERE s.status<>'ok' AND (r.command LIKE 'collect%' OR r.command LIKE 'source:%' OR r.command IN ('compute','analyst','extract')) GROUP BY s.collector,s.status ORDER BY s.collector", limit=90)

print("\n## bars per instrument: symbol exchange conid n first last max|move| on, breaks over 35 %, bars without volume")
for conid, sym, exch in rows("SELECT conid,symbol,listing_exchange FROM instruments WHERE superseded_at IS NULL ORDER BY symbol"):
    b = rows("SELECT session_date,close,volume FROM bars WHERE conid=? ORDER BY session_date", conid)
    if not b:
        print(sym, exch, conid, 0); continue
    moves = [(abs(y[1] / x[1] - 1), y[0]) for x, y in zip(b, b[1:]) if x[1]]
    top = max(moves) if moves else (0, "")
    gaps = sum(1 for x, y in zip(b, b[1:]) if (dt.date.fromisoformat(y[0]) - dt.date.fromisoformat(x[0])).days > 6)
    weekend = sum(1 for x in b if dt.date.fromisoformat(x[0]).weekday() > 4)
    print(sym, exch, conid, len(b), b[0][0], b[-1][0], f"{top[0]:.3f}", top[1], sum(m > .35 for m, _ in moves), sum(v[2] is None for v in b), f"gaps>6d={gaps}", f"weekend={weekend}")

show("snapshots by day and quote status", "SELECT snapshot_date,market_data_status,COUNT(*),SUM(bid IS NOT NULL AND ask IS NOT NULL),SUM(implied_vol IS NOT NULL),SUM(implied_vol_solved IS NOT NULL) FROM snapshots GROUP BY 1,2 ORDER BY 1 DESC", limit=40)
show("chains by day", "SELECT snapshot_date,COUNT(DISTINCT underlying_conid),COUNT(*),SUM(bid IS NOT NULL),SUM(iv IS NOT NULL),SUM(delta IS NOT NULL),SUM(open_interest IS NOT NULL),GROUP_CONCAT(DISTINCT market_data_status),MIN(collected_at),MAX(collected_at) FROM chain_snapshots GROUP BY 1 ORDER BY 1 DESC", limit=30)
show("curves by day", "SELECT snapshot_date,COUNT(DISTINCT root),COUNT(*),SUM(price IS NOT NULL) FROM curves GROUP BY 1 ORDER BY 1 DESC", limit=20)
show("macro per series", "SELECT series_id,source,COUNT(*),MAX(reference_date),MAX(release_date),SUM(release_date IS NULL),MAX(collected_at) FROM macro GROUP BY 1,2 ORDER BY 2,1", limit=120)
show("CFTC", "SELECT market_name,COUNT(*),MAX(report_date),MAX(release_date) FROM cot_reports GROUP BY contract_code")

show("stock snapshots", "SELECT COUNT(*),MIN(known_at),MAX(known_at),MIN(listed),MAX(listed) FROM stock_snapshots")
show("names that left", "SELECT COUNT(*) FROM stock_left")
show("companies without SIC in the newest snapshot", "SELECT COUNT(DISTINCT m.cik) FROM stock_members m LEFT JOIN stock_companies s ON s.cik=m.cik WHERE m.snapshot_id=(SELECT MAX(snapshot_id) FROM stock_snapshots) AND s.cik IS NULL")
show("newest bar per listed name, how many names", "SELECT last,COUNT(*) FROM (SELECT MAX(b.session) last FROM stock_members m LEFT JOIN stock_bars b ON b.symbol=m.ticker WHERE m.snapshot_id=(SELECT MAX(snapshot_id) FROM stock_snapshots) GROUP BY m.ticker) GROUP BY last ORDER BY last DESC", limit=40)
show("stock_bars reads per day", "SELECT substr(known_at,1,10),COUNT(DISTINCT symbol),COUNT(*) FROM stock_bars GROUP BY 1 ORDER BY 1 DESC", limit=40)
show("stock facts", "SELECT input,period,COUNT(*),COUNT(DISTINCT cik),MIN(known_at),MAX(known_at) FROM stock_facts GROUP BY 1,2")
show("splits seen across two reads (close moved, the total return did not)", """SELECT symbol,session,prev,close,change FROM (SELECT symbol,session,close,change,known_at,
 LAG(close) OVER (PARTITION BY symbol ORDER BY session) prev, LAG(known_at) OVER (PARTITION BY symbol ORDER BY session) kprev FROM stock_bars)
 WHERE prev IS NOT NULL AND change IS NOT NULL AND kprev<>known_at AND ABS(close/(prev*(1+change))-1)>0.15""", limit=80)

show("filings by day filed", "SELECT filed,COUNT(*),SUM(items IS NOT NULL) FROM sec_filings GROUP BY 1 ORDER BY 1 DESC", limit=40)
show("index days read", "SELECT source,target,last_ok,last_rows,last_attempt_at,substr(detail,1,80) FROM source_targets WHERE target LIKE 'index:%' ORDER BY source,target DESC", limit=80)
show("ipo terms", "SELECT status,COUNT(*) FROM ipo_terms GROUP BY 1")
show("insider filings", "SELECT COUNT(*),COUNT(DISTINCT issuer_cik),MIN(filed_on),MAX(filed_on) FROM insider_filings")
show("prediction markets", "SELECT venue,curated,COUNT(*),SUM(closes_at<strftime('%Y-%m-%dT%H:%M:%SZ','now')),MIN(first_seen_at),MAX(last_seen_at) FROM event_markets GROUP BY 1,2")
show("curated markets already closed", "SELECT venue,substr(question,1,80),closes_at,last_seen_at FROM event_markets WHERE curated=1 AND closes_at<strftime('%Y-%m-%dT%H:%M:%SZ','now') ORDER BY closes_at", limit=40)
show("GDELT", "SELECT query_id,COUNT(*),MIN(day),MAX(day) FROM gdelt_days GROUP BY 1")
show("news per feed", "SELECT feed,COUNT(*),MAX(collected_at) FROM news_items GROUP BY 1")
show("extractions", "SELECT status,COUNT(*),MAX(produced_at) FROM event_extractions GROUP BY 1")
show("earnings", "SELECT COUNT(*),COUNT(DISTINCT symbol),MAX(collected_on) FROM earnings_dates")

show("measurements by session, kind and status", "SELECT as_of,entity_kind,status,COUNT(*) FROM measurements WHERE as_of>=(SELECT date(MAX(as_of),'-3 day') FROM measurements) GROUP BY 1,2,3 ORDER BY 1 DESC,2,3", limit=80)
show("sessions measured", "SELECT entity_kind,COUNT(DISTINCT as_of),MIN(as_of),MAX(as_of),COUNT(*) FROM measurements GROUP BY 1")
show("analyst calls", "SELECT segment,kind,status,COUNT(*),MIN(as_of),MAX(as_of) FROM analyst_calls GROUP BY 1,2,3")
show("ideas", "SELECT source,state,COUNT(*) FROM theses GROUP BY 1,2")
show("idea calls", "SELECT source,segment,COUNT(*),MIN(known_at),MAX(known_at) FROM idea_calls GROUP BY 1,2")
show("fx rates", "SELECT * FROM (SELECT currency,COUNT(*),MIN(on_date),MAX(on_date) FROM fx_rates GROUP BY 1)")
