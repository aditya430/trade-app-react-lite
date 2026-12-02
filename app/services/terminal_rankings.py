"""Read full already-saved rankings without changing the paper shortlist."""
import json
from sqlalchemy import select
from app.models import AppRuntimeState


def cash_keys(members):
    if not {'cash','cashv2'}&set(members):return {}
    from .pnf_cash_store import ROOT,_state_key
    roots={'cash':ROOT,'cashv2':ROOT/'cash_v2'}
    return {member:_state_key(roots[member]) for member in members if member in roots}


def parameters(members):
    return json.dumps([{'strategy_id':member,'state_key':key} for member,key in cash_keys(members).items()])


def stamps(db,members):
    keys=cash_keys(members)
    return dict(db.execute(select(AppRuntimeState.key,AppRuntimeState.updated_at)
        .where(AppRuntimeState.key.in_(keys.values()))).all()) if keys else {}


# Projection stays in PostgreSQL: no complete ranking, portfolio or candle
# arrays are transferred to Python to build a page. Existing report precedence
# matches cash_payload. An explicit empty full ranking remains empty.
SOURCE_LISTS="""
    cash_keys AS (
        SELECT * FROM jsonb_to_recordset(CAST(:cash_keys AS jsonb)) AS k(strategy_id text,state_key text)
    ), cash_reports AS (
        SELECT k.strategy_id,CASE
            WHEN jsonb_typeof(r.payload::jsonb->'report')='object'
                AND COALESCE(r.payload::jsonb->'report'->>'date','')>=COALESCE(latest.value->>'date','')
            THEN r.payload::jsonb->'report' ELSE latest.value END AS report
        FROM cash_keys k JOIN app_runtime_state r ON r.key=k.state_key
        LEFT JOIN LATERAL (
            SELECT value FROM jsonb_each(
                CASE WHEN jsonb_typeof(r.payload::jsonb->'reports')='object' THEN r.payload::jsonb->'reports' ELSE '{}'::jsonb END ||
                CASE WHEN jsonb_typeof(r.payload::jsonb->'generated_reports')='object' THEN r.payload::jsonb->'generated_reports' ELSE '{}'::jsonb END
            ) ORDER BY key DESC LIMIT 1
        ) latest ON true
    ), source_lists AS (
        SELECT s.strategy_id,s.updated_at,
            COALESCE(c.report->>'date',s.source_at::text,s.updated_at::text) AS source_at,
            CASE WHEN jsonb_typeof(c.report->'stocks')='array' THEN c.report->'stocks'
                 WHEN s.strategy_id='futuresMomentum' AND jsonb_typeof(s.metadata_json::jsonb->'watchlist_all')='array'
                     THEN s.metadata_json::jsonb->'watchlist_all'
                 ELSE s.watchlist_rows::jsonb END AS items
        FROM strategy_read_models s LEFT JOIN cash_reports c ON c.strategy_id=s.strategy_id
        WHERE s.strategy_id=ANY(:ids)
    )
"""


def saved_rating(value='e.value'):
    # Bounded decimal parsing supports old CSV ratings as well as JSON numbers.
    return f"CASE WHEN {value}->>'rs_rating' ~ '^[0-9]{{1,2}}(\\.[0-9]{{1,4}})?$' THEN ({value}->>'rs_rating')::double precision END"
