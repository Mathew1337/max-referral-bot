import os
import hashlib
import hmac
from pathlib import Path
import psycopg
from psycopg.rows import dict_row


def connect():
    return psycopg.connect(os.environ["DATABASE_URL"], row_factory=dict_row)


def identity_hash(uid):
    return hmac.new(os.environ["SESSION_SECRET"].encode(),str(uid).encode(),hashlib.sha256).hexdigest()


def migrate():
    with connect() as db:
        db.execute("select pg_advisory_xact_lock(471821)")
        db.execute(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))


def limited(db, key, seconds, maximum):
    row = db.execute("""insert into rate_limits values(%s,floor(extract(epoch from clock_timestamp())/%s),1)
        on conflict(key) do update set bucket=excluded.bucket,hits=case
        when excluded.bucket=rate_limits.bucket then rate_limits.hits+1 else 1 end returning hits""",
        (key, seconds)).fetchone()
    return row["hits"] > maximum


def campaign(db):
    return db.execute("""select *,is_active and (starts_at is null or starts_at<=now())
        and (ends_at is null or ends_at>now()) as running from campaigns where id=1 for share""").fetchone()


def audit(db, action, uid, reason):
    db.execute("insert into admin_actions(action_type,target_user_id,reason) values(%s,%s,%s)", (action,uid,reason))

